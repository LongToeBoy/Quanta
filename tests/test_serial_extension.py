"""quanta.serial with simulated devices: open, configure, read, lines, streaming, disconnect."""
import asyncio
import struct

import pytest

from conftest import wf
from nodekit import Harness, call
from quanta.sdk import NodeError, ResourceClosed


def _open(app, port="sim://echo", **params):
    h = Harness(app, "quanta.serial.open", port=port, **params)
    return h, h()["connection"]


def test_list_ports_includes_simulated(app):
    out = call(app, "quanta.serial.list_ports", include_simulated=True)
    assert {"sim://echo", "sim://telemetry", "sim://lines"} <= set(out["devices"])


def test_echo_write_read_line_and_status(app):
    h, c = _open(app, timeout=0.5, baudrate=9600, parity="even")
    try:
        w = call(app, "quanta.serial.write", {"connection": c, "data": "hello"}, line_ending="\\r\\n")
        assert w["bytes_written"] == 7
        line = call(app, "quanta.serial.read_line", {"connection": c}, delimiter="\\r\\n")
        assert line["text"] == "hello" and not line["timed_out"]
        call(app, "quanta.serial.write", {"connection": c, "data": [1, 2, 3]})
        r = call(app, "quanta.serial.read", {"connection": c}, size=5, timeout=0.1)
        assert r["data"] == b"\x01\x02\x03" and r["timed_out"]
        st = call(app, "quanta.serial.status", {"connection": c})
        assert st["open"] and st["settings"]["baudrate"] == 9600 and st["settings"]["parity"] == "E"
        cfg = call(app, "quanta.serial.configure", {"connection": c, "settings": {"baudrate": 57600}})
        assert cfg["settings"]["baudrate"] == 57600
        with pytest.raises(NodeError, match="unknown serial settings"):
            call(app, "quanta.serial.configure", {"connection": c, "settings": {"speed": 1}})
        call(app, "quanta.serial.write", {"connection": c, "data": b"zz"})
        call(app, "quanta.serial.flush", {"connection": c}, action="discard_input")
        assert call(app, "quanta.serial.status", {"connection": c})["in_waiting"] == 0
        assert call(app, "quanta.serial.close", {"connection": c})["closed"] is True
        with pytest.raises(ResourceClosed):
            call(app, "quanta.serial.read", {"connection": c})
    finally:
        h.close()


def test_disconnect_invalidates_handle(app):
    h, c = _open(app)
    try:
        c.port.unplug()
        with pytest.raises(NodeError, match="disconnected"):
            call(app, "quanta.serial.read", {"connection": c}, timeout=0.1)
        assert c.closed and "device error" in c.reason
    finally:
        h.close()


def test_unknown_port_fails_cleanly(app):
    with pytest.raises(NodeError, match="cannot open"):
        call(app, "quanta.serial.open", port="sim://nope")


def _run_for(app, w, seconds):
    async def scenario():
        r = app.prepare(w, retain_all=True)
        task = asyncio.create_task(r.execute())
        await asyncio.sleep(seconds)
        r.cancel()
        res = await asyncio.wait_for(task, 10)
        await r.close()
        return res
    return asyncio.run(scenario())


def test_receive_stream_telemetry_frames(app):
    w = wf([("sp", "quanta.serial.open", {"port": "sim://telemetry?interval=0.02"}),
            ("rx", "quanta.serial.receive", {"mode": "frames", "frame_size": 14, "header": "aa55"}),
            ("buf", "quanta.state.rolling_buffer", {"capacity": 100})],
           [("sp.connection", "rx.connection"), ("rx.data", "buf.value")])
    rep = app.validate(w)
    assert rep.ok, rep.issues
    res = _run_for(app, w, 0.6)
    assert res.mode == "realtime"
    frames = list(res.output("buf", "window"))
    assert len(frames) >= 5 and all(len(f) == 14 and f[:2] == b"\xaa\x55" for f in frames)
    seqs = [struct.unpack("<Iff", f[2:])[0] for f in frames]
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    assert res.output("sp", "connection").closed  # released when the run stopped


def test_receive_stream_lines(app):
    w = wf([("sp", "quanta.serial.open", {"port": "sim://lines?interval=0.02"}),
            ("rx", "quanta.serial.receive", {"mode": "delimiter", "encoding": "ascii"}),
            ("buf", "quanta.state.rolling_buffer", {"capacity": 100})],
           [("sp.connection", "rx.connection"), ("rx.text", "buf.value")])
    res = _run_for(app, w, 0.5)
    lines = list(res.output("buf", "window"))
    assert len(lines) >= 5 and lines[0].startswith("0,") and all(len(x.split(",")) == 3 for x in lines)
