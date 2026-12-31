"""quanta.audio with simulated devices: capture blocks with continuous frame indices and
timestamps, bounded queue overflow policies, driver overflows, playback with backpressure and
drop policies, a non-blocking callback, file round trips, the sliding buffer and stream info."""
import time

import numpy as np
import pytest

from conftest import wf
from nodekit import Harness, call

A = "quanta.audio."


def _install_slow_sink(app):
    from quanta.sdk import Input, Node, Output

    class SlowSink(Node):
        identifier = "tests.slow_audio_sink"
        display_name = "Slow sink"
        category = "Test"
        run_in_thread = False
        inputs = {"block": Input("quanta.audio.block")}
        outputs = {"seen": Output("core.int")}

        def setup(self, ctx=None):
            self.n = 0

        async def process(self, inputs, ctx):
            import asyncio
            await asyncio.sleep(0.05)
            self.n += 1
            return {"seen": self.n}

    app.nodes.register(SlowSink, owner="tests")


def test_device_list_has_simulated_devices(app):
    out = call(app, A + "devices")
    names = [d["name"] for d in out["devices"]]
    assert "sim://sine" in names and "sim://null" in names
    assert "sim://sine" in out["inputs"] and "sim://null" in out["outputs"]
    assert isinstance(out["error"], str)


def test_microphone_blocks_are_continuous_and_timed(app):
    w = wf([("mic", A + "microphone", {"device": "sim://sine?frequency=500", "sample_rate": 8000,
                                       "block_size": 256, "max_blocks": 8}),
            ("buf", A + "buffer", {"frames": 1024, "hop": 512}),
            ("info", A + "info", {})],
           [("mic.block", "buf.block"), ("mic.stream", "info.stream"), ("mic.block", "info.block")])
    assert app.validate(w).ok, app.validate(w).issues
    t0 = time.time()
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    assert time.time() - t0 >= 8 * 256 / 8000 * 0.8  # paced like a real device
    blk = res.output("mic", "block")
    assert blk.sequence == 7 and blk.frame == 7 * 256 and blk.dropped == 0
    assert blk.samples.shape == (256, 1) and blk.samples.dtype == np.float32 and not blk.samples.flags.writeable
    assert abs(blk.time - time.time()) < 5
    expected = 0.5 * np.sin(2 * np.pi * 500 * (blk.frame + np.arange(256)) / 8000)
    assert np.allclose(blk.samples[:, 0], expected, atol=1e-6)
    assert res.nodes["mic"].counters.get("dropped_blocks", 0) == 0
    win = res.output("buf", "window")
    assert win.shape == (1024, 1) and res.output("buf", "block").frame == 8 * 256 - 1024
    assert np.allclose(win[:, 0], 0.5 * np.sin(2 * np.pi * 500 * (1024 + np.arange(1024)) / 8000), atol=1e-6)
    info = res.output("info", "info")
    assert info["sample_rate"] == 8000 and info["block_size"] == 256 and info["input_latency"] > 0
    assert info["device"] == "sim://sine?frequency=500" and res.output("info", "sequence") >= 0
    assert res.output("mic", "stream").closed  # max_blocks stops the device


@pytest.mark.parametrize("policy", ["drop_oldest", "drop_newest"])
def test_queue_overflow_is_counted_and_visible(app, policy):
    _install_slow_sink(app)
    w = wf([("mic", A + "microphone", {"device": "sim://noise", "sample_rate": 16000, "block_size": 64,
                                       "queue_blocks": 2, "overflow": policy, "max_blocks": 6}),
            ("slow", "tests.slow_audio_sink", {}, {"timing": {"busy": "queue", "queue_size": 1}})],
           [("mic.block", "slow.block")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    dropped = res.nodes["mic"].counters.get("dropped_blocks", 0)
    assert dropped > 0
    blk = res.output("mic", "block")
    assert blk.frame > blk.sequence * 64  # frame indices reveal the gap
    assert res.output("slow", "seen") == 6


def test_driver_overflow_reported(app):
    w = wf([("mic", A + "microphone", {"device": "sim://silence?overflow_every=2", "sample_rate": 16000,
                                       "block_size": 128, "max_blocks": 6})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.nodes["mic"].counters.get("overflows", 0) >= 2


def test_bad_device_fails_cleanly(app):
    w = wf([("mic", A + "microphone", {"device": "sim://nope"})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.nodes["mic"].error and "unknown simulated device" in str(res.nodes["mic"].error)


def test_speaker_plays_and_drains(app):
    w = wf([("mic", A + "microphone", {"device": "sim://sine?frequency=250&amplitude=0.25", "sample_rate": 8000,
                                       "block_size": 200, "max_blocks": 10}),
            ("spk", A + "speaker", {"device": "sim://null", "block_size": 160, "channels": 2})],
           [("mic.block", "spk.block")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    s = res.output("spk", "stream")
    rec = s.native.recording()
    assert rec.shape[1] == 2 and s.frames == 2000  # drained before closing
    nz = rec[np.abs(rec[:, 0]) > 0]
    assert len(nz) > 1000 and np.allclose(nz[:, 0], nz[:, 1])  # mono copied to both channels
    assert abs(float(np.abs(rec).max()) - 0.25) < 0.01


def test_speaker_buffer_policies_and_nonblocking_callback(app):
    tone = np.full((300, 1), 0.5, dtype=np.float32)
    h = Harness(app, A + "speaker", device="sim://null", sample_rate=8000, buffer_seconds=0.05,
                block_size=1024, when_full="drop_newest")
    try:
        h({"samples": tone})
        out = h({"samples": tone})
        assert h.counters["dropped_frames"] == 300 and ("dropped", 300) in h.fired
        assert out["queued"] == pytest.approx(300 / 8000)
        h.node.parameters["when_full"] = "wait"
        h.node.parameters["timeout"] = 0.02
        with pytest.raises(Exception, match="stayed full"):
            h({"samples": tone})
        a = h.node._audio
        import threading
        from types import SimpleNamespace
        buf = np.ones((64, 1), dtype=np.float32)
        took = []

        def callback():  # the audio thread, while the writer holds the lock
            t = time.perf_counter()
            a._on_output(buf, 64, None, SimpleNamespace(output_underflow=False))
            took.append(time.perf_counter() - t)

        with a._out_cv:
            th = threading.Thread(target=callback)
            th.start()
            th.join(1)
        assert took and took[0] < 0.05 and not buf.any()  # silence instead of waiting
        with pytest.raises(Exception, match="sample rate"):
            h({"block": _block(np.zeros((10, 1), np.float32), 44100)})
    finally:
        h.close()


def _block(samples, rate):
    from importlib import import_module
    return import_module("quanta_ext_quanta_audio.nodes.common").make_block(samples, rate) \
        if False else _make_block(samples, rate)


def _make_block(samples, rate):
    import sys
    mod = next(m for n, m in sys.modules.items() if n.endswith("audio.nodes.common") and hasattr(m, "make_block"))
    return mod.make_block(samples, rate)


@pytest.mark.parametrize("subtype,tol", [("PCM_16", 1 / 32768 * 1.01), ("FLOAT", 0.0)])
def test_file_write_read_round_trip(app, tmp_path, subtype, tol):
    t = np.arange(4000) / 8000
    x = (0.5 * np.stack([np.sin(2 * np.pi * 300 * t), np.cos(2 * np.pi * 300 * t)], axis=1)).astype(np.float32)
    path = tmp_path / f"out_{subtype}.wav"
    h = Harness(app, A + "file_write", path=str(path), sample_rate=8000, subtype=subtype)
    h({"samples": x[:2500]})
    out = h({"block": _make_block(x[2500:], 8000)})
    assert out["frames"] == 4000
    h.close()
    r = call(app, A + "file_read", path=str(path))
    assert r["sample_rate"] == 8000 and r["channels"] == 2 and r["frames"] == 4000 and r["format"] == "WAV"
    assert np.max(np.abs(r["samples"] - x)) <= tol
    part = call(app, A + "file_read", path=str(path), start=1000, frames=10, dtype="int16")
    assert part["samples"].shape == (10, 2) and part["samples"].dtype == np.int16 and part["block"].frame == 1000
    with pytest.raises(Exception, match="exists"):
        call(app, A + "file_write", {"samples": x}, path=str(path))
    with pytest.raises(Exception, match="cannot read"):
        call(app, A + "file_read", path=str(tmp_path / "missing.wav"))


def test_buffer_window_order_and_hops(app):
    h = Harness(app, A + "buffer", frames=250, hop=100, sample_rate=1000)
    outs = [h({"samples": np.arange(i * 100, (i + 1) * 100, dtype=np.float64)}) for i in range(4)]
    assert "window" not in outs[0] and "window" not in outs[1]  # not full yet
    w = outs[3]["window"][:, 0]
    assert w.tolist() == list(range(150, 400)) and not outs[3]["window"].flags.writeable
    big = h({"samples": np.arange(1000, 1450, dtype=np.float64)})  # 450 new frames: 4 hops due, 1 output
    assert big["window"][:, 0].tolist() == list(range(1200, 1450)) and h.counters["skipped_windows"] == 3
    g = Harness(app, A + "buffer", frames=4, wait_full=False, sample_rate=10)
    assert g({"samples": np.array([1.0, 2.0])})["window"][:, 0].tolist() == [1.0, 2.0]


def test_sample_conversions(app):
    import sys
    c = next(m for n, m in sys.modules.items() if n.endswith("audio.nodes.common") and hasattr(m, "to_float32"))
    x = np.array([-1.0, -0.5, 0.0, 0.5, 0.999], dtype=np.float32)
    for fmt in ("int16", "int32", "int8", "uint8"):
        back = c.to_float32(c.from_float(x, fmt))
        assert np.allclose(back, x, atol=2 / 2 ** (8 * np.dtype(fmt).itemsize - 1)), fmt
