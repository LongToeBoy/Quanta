"""quanta.recording: Recorder, Replay, Recording Info, Recording Seek and Recording Export, and
the on-disk format (chunks, gzip, manifest recovery, refusal of unsafe data)."""
import asyncio
import csv
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from conftest import wf
from nodekit import Harness

R = "quanta.recording."
CLOCK = "quanta.timing.virtual_clock"


def ports(direction, **types):
    return [{"id": f"{direction}{i}", "name": n, "kind": "data", "direction": direction, "type": t}
            for i, (n, t) in enumerate(types.items())]


def _sink(app, seen: list):
    from quanta.sdk import Input, Node, Output

    class RecSink(Node):
        identifier = "tests.rec_sink"
        display_name = "Rec sink"
        category = "Test"
        run_in_thread = False
        inputs = {"value": Input("core.any")}
        outputs = {"n": Output("core.int")}

        def process(self, inputs, ctx):
            seen.append((inputs["value"], ctx.time))
            return {"n": len(seen)}

    app.nodes.register(RecSink, owner="tests")


def record_clock(app, path, count=5, interval=0.5, **params):
    w = wf([("c", CLOCK, {"count": count, "interval": interval}),
            ("r", R + "recorder", {"path": str(path), **params}, {"interface": ports("in", index="core.int",
                                                                                       time="core.float")})],
           [("c.index", "r.index"), ("c.time", "r.time"), ("c.@done", "r.stop")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    return res


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for f in sorted(path.glob("chunk-*.jsonl")) for x in f.read_text().splitlines()]


def test_record_then_replay_reproduces_values_and_virtual_timing(app, tmp_path):
    res = record_clock(app, tmp_path / "rec")
    info = res.output("r", "info")
    assert res.output("r", "path") == str(tmp_path / "rec")
    assert info["status"] == "complete" and info["records"] == 10 and info["dropped"] == 0
    assert info["channels"] == {"index": {"type": "core.int", "records": 5},
                                "time": {"type": "core.float", "records": 5}}
    assert info["duration"] == 2.0 and info["bytes"] > 0
    seen = []
    _sink(app, seen)
    w = wf([("p", R + "replay", {"path": str(tmp_path / "rec"), "speed": 0, "channels": "index",
                                 "start_time": 100.0}, {"interface": ports("out", index="core.int")}),
            ("s", "tests.rec_sink", {})], [("p.index", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed" and res.mode == "deterministic"
    assert seen == [(0, 100.0), (1, 100.5), (2, 101.0), (3, 101.5), (4, 102.0)]


def test_arrays_audio_and_unserializable_values(app, tmp_path):
    from quanta.sdk import Resource
    h = Harness(app, R + "recorder", path=str(tmp_path / "rec"))
    a = np.arange(300, dtype=np.float32).reshape(100, 3)
    block = app.types.get("quanta.audio.block").deserialize({"samples": a[:, :2], "sample_rate": 8000})
    h({"value": a}, time=1.0)
    h({"value": block}, time=2.0)
    h({"value": {"k": [1, float("nan")]}}, time=3.0)
    h({"value": object()}, time=4.0)

    class Handle(Resource):
        def close(self):
            pass
    h({"value": Handle()}, time=5.0)
    out = h(event="stop")
    info = out["info"]
    assert info["records"] == 3 and info["unserializable"] == 2 and h.counters["unserializable"] == 2
    assert info["channels"]["value"]["records"] == 3
    from quanta_ext_quanta_recording.nodes.store import open_recording
    from quanta.sdk import ValueCodec
    got = open_recording(Path(out["path"])).cursor().read(10, ValueCodec(app.types))
    assert np.array_equal(got[0].value, a) and got[0].value.dtype == np.float32
    assert got[1].value.sample_rate == 8000 and np.array_equal(got[1].value.samples, a[:, :2])
    assert got[2].value["k"][0] == 1 and np.isnan(got[2].value["k"][1])
    assert [r.position for r in got] == [0.0, 1.0, 2.0]


def test_chunks_rotate_compress_and_info(app, tmp_path):
    res = record_clock(app, tmp_path / "rec", count=10, chunk_records=3, compress=True)
    d = tmp_path / "rec"
    assert sorted(p.name for p in d.glob("chunk-*")) == [f"chunk-{i:05d}.jsonl.gz" for i in range(7)]
    res = app.run_sync(wf([("i", R + "info", {"path": str(d)})], []), retain_all=True)
    info = res.output("i", "info")
    assert info["chunks"] == 7 and info["compressed"] and res.output("i", "records") == 20
    assert res.output("i", "channels") == ["index", "time"] and res.output("i", "duration") == 4.5
    assert 0 < info["disk_bytes"]


def test_existing_directory_policies_and_restart(app, tmp_path):
    record_clock(app, tmp_path / "rec")
    res = record_clock(app, tmp_path / "rec")
    assert res.output("r", "path") == str(tmp_path / "rec-2")
    res = record_clock(app, tmp_path / "rec", existing="overwrite", count=2)
    assert res.output("r", "info")["records"] == 4 and len(lines(tmp_path / "rec")) == 4
    h = Harness(app, R + "recorder", path=str(tmp_path / "rec"), existing="error")
    with pytest.raises(Exception, match="already exists"):
        h({"value": 1})
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "notes.txt").write_text("keep")
    h = Harness(app, R + "recorder", path=str(tmp_path / "other"), existing="overwrite")
    with pytest.raises(Exception, match="not a recording"):
        h({"value": 1})
    assert (tmp_path / "other" / "notes.txt").read_text() == "keep"
    # stop, then start again: a second recording; values between stop and start are ignored
    h = Harness(app, R + "recorder", path=str(tmp_path / "multi"))
    h({"value": 1}, time=0.0)
    first = h(event="stop")["path"]
    h({"value": 2}, time=1.0)
    h(event="start")
    h({"value": 3}, time=2.0)
    second = h(event="stop")["path"]
    assert first != second and [r["v"] for r in lines(Path(second))] == [3] and h.counters["ignored"] == 1


def test_autostart_off_waits_for_start(app, tmp_path):
    h = Harness(app, R + "recorder", path=str(tmp_path / "rec"), autostart=False)
    h({"value": 1}, time=0.0)
    assert not (tmp_path / "rec").exists()
    assert h(event="start")["info"]["status"] == "recording"
    h({"value": 2}, time=1.0)
    flushed = h(event="flush")["info"]
    assert flushed["records"] == 1 and json.loads((tmp_path / "rec" / "manifest.json").read_text())["records"] == 1
    assert [p for p, _ in h.fired] == ["started"]
    assert h(event="stop")["info"]["status"] == "complete"


def test_loop_and_seek_keep_virtual_time_moving_forward(app, tmp_path):
    record_clock(app, tmp_path / "rec", count=3)
    seen = []
    _sink(app, seen)
    w = wf([("p", R + "replay", {"path": str(tmp_path / "rec"), "speed": 0, "channels": "index",
                                 "loop": True, "loops": 2, "start": 0.5}),
            ("s", "tests.rec_sink", {})], [("p.value", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed" and res.nodes["p"].counters == {"records": 4, "loops": 1}
    assert seen == [(1, 0.0), (2, 0.5), (1, 0.5), (2, 1.0)]


def test_step_mode_is_completion_driven(app, tmp_path):
    record_clock(app, tmp_path / "rec", count=4)
    seen = []
    _sink(app, seen)
    w = wf([("p", R + "replay", {"path": str(tmp_path / "rec"), "mode": "step", "channels": "index"}),
            ("s", "tests.rec_sink", {})], [("p.value", "s.value"), ("s.@done", "p.step")])
    res = app.run_sync(w)
    assert res.status == "completed" and [v for v, _ in seen] == [0, 1, 2, 3]


def test_external_clock_drives_playback(app, tmp_path):
    record_clock(app, tmp_path / "rec", count=5)  # positions 0, 0.5 ... 2.0
    seen = []
    _sink(app, seen)
    w = wf([("c", CLOCK, {"count": 2, "interval": 1.0, "start": 1.0}),
            ("p", R + "replay", {"path": str(tmp_path / "rec"), "mode": "step", "autostart": False,
                                 "channels": "index", "tick_seconds": 1.0}),
            ("s", "tests.rec_sink", {})], [("c.tick", "p.tick"), ("p.value", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed", res
    # tick 1 plays positions 0 to 1, tick 2 plays up to 2
    assert [v for v, _ in seen] == [0, 1, 2, 3, 4]


def test_pause_resume_seek_and_speed_events(app, tmp_path):
    record_clock(app, tmp_path / "rec", count=5)
    seen = []
    _sink(app, seen)
    w = wf([("p", R + "replay", {"path": str(tmp_path / "rec"), "mode": "step", "autostart": False,
                                 "channels": "index", "speed": 0}),
            ("s", "tests.rec_sink", {})], [("p.value", "s.value")])

    async def until(n):
        end = time.monotonic() + 5
        while len(seen) < n:
            assert time.monotonic() < end, seen
            await asyncio.sleep(0.005)

    async def scenario():
        run = app.prepare(w, until="cancelled")
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.05)
        assert seen == []
        run.send_event("p", "step", 2)
        await until(2)
        run.send_event("p", "seek", 1.5)
        run.send_event("p", "step", None)
        await until(3)
        run.send_event("p", "set_speed", 0)
        run.send_event("p", "resume", None)
        await until(4)
        run.cancel()
        await task
        await run.close()
    asyncio.run(scenario())
    assert [v for v, _ in seen] == [0, 1, 3, 4]


def test_original_and_accelerated_timing(app, tmp_path):
    record_clock(app, tmp_path / "rec", count=5)  # 2 seconds of recording
    seen = []
    _sink(app, seen)

    def play(speed):
        w = wf([("p", R + "replay", {"path": str(tmp_path / "rec"), "speed": speed, "channels": "index"}),
                ("s", "tests.rec_sink", {})], [("p.value", "s.value")])
        t0 = time.monotonic()
        assert app.run_sync(w).status == "completed"
        return time.monotonic() - t0
    fast = play(20.0)   # 0.1 s of pacing
    slow = play(4.0)    # 0.5 s of pacing
    assert 0.08 <= fast < slow and slow >= 0.45
    assert [v for v, _ in seen] == [0, 1, 2, 3, 4] * 2


def test_recording_seek_and_export(app, tmp_path):
    record_clock(app, tmp_path / "rec", count=5)
    res = app.run_sync(wf([("x", "constant", {"value": 1.2}),
                           ("k", R + "seek", {"path": str(tmp_path / "rec")},
                            {"interface": ports("out", values="core.dict", index="core.int")})],
                          [("x.value", "k.position")]), retain_all=True)
    assert res.output("k", "values") == {"index": 2, "time": 1.0} and res.output("k", "index") == 2
    h = Harness(app, R + "seek", path=str(tmp_path / "rec"), match="nearest", channels="index")
    assert h({"position": 1.3})["values"] == {"index": 3}
    assert h({"position": -1})["values"] == {"index": 0}
    h = Harness(app, R + "seek", path=str(tmp_path / "rec"))
    assert h({"position": -1})["found"] == 0

    h = Harness(app, R + "recorder", path=str(tmp_path / "arr"))
    h({"value": np.arange(4)}, time=0.0)
    h({"value": "text"}, time=0.5)
    h(event="stop")
    out = Harness(app, R + "export", path=str(tmp_path / "arr"))({})
    rows = list(csv.reader(open(out["file"].path, encoding="utf-8")))
    assert out["rows"] == 2 and rows[0] == ["time", "position", "channel", "sequence", "value"]
    assert rows[1][2:] == ["value", "0", "[0, 1, 2, 3]"] and rows[2][4] == "text"
    out = Harness(app, R + "export", path=str(tmp_path / "rec"), format="json", channels="time",
                  start=0.5, end=1.0, output=str(tmp_path / "x.json"))({})
    data = json.loads(Path(out["file"].path).read_text())
    assert [d["value"] for d in data] == [0.5, 1.0] and out["file"].media_type == "application/json"
    out = Harness(app, R + "export", path=str(tmp_path / "arr"), format="jsonl", max_elements=2)({})
    first = json.loads(Path(out["file"].path).read_text().splitlines()[0])
    assert first["value"] == {"shape": [4], "dtype": "int64", "elements": 4}


def test_unclosed_recording_is_recovered_and_bad_data_refused(app, tmp_path):
    from quanta.sdk import ValueCodec
    from quanta_ext_quanta_recording.nodes.store import Recording, RecordingError, RecordingWriter, open_recording
    d = tmp_path / "rec"
    d.mkdir()
    w = RecordingWriter(d, chunk_records=2)
    for i in range(5):
        w.record(float(i), "x", i)
    w.flush()
    m = json.loads((d / "manifest.json").read_text())
    m["chunks"] = m["chunks"][:1]  # as if the process died before the manifest caught up
    (d / "manifest.json").write_text(json.dumps(m))
    with open(d / "chunk-00002.jsonl", "a") as f:
        f.write('{"t": 9, "p": 9, "c": "x", "s"')  # truncated last line
    rec = open_recording(d)
    assert rec.info()["recovered_chunks"] == 2 and rec.info()["status"] == "recording"
    cur = rec.cursor()
    assert [r.value for r in cur.read(10)] == [0, 1, 2, 3, 4] and cur.bad_lines == 1
    w.close()

    m = json.loads((d / "manifest.json").read_text())
    m["chunks"] = [{"file": "../outside.jsonl"}]
    (d / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(RecordingError, match="invalid chunk"):
        Recording(d)
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "manifest.json").write_text(json.dumps({"format": "quanta.recording", "version": 1}))
    (tmp_path / "evil" / "chunk-00000.jsonl").write_text(
        json.dumps({"t": 0, "p": 0, "c": "x", "s": 0, "v": {"$type": "builtins.eval", "value": "1"}}) + "\n")
    rec = open_recording(tmp_path / "evil")
    with pytest.raises(Exception, match="unknown type"):
        rec.cursor().read(1, ValueCodec(app.types))
    with pytest.raises(RecordingError, match="not a recording"):
        open_recording(tmp_path / "nothing")


def test_queue_overflow_is_counted_as_dropped(tmp_path):
    from quanta_ext_quanta_recording.nodes.store import RecordingWriter
    gate = threading.Event()

    class Slow(RecordingWriter):
        def _write(self, *a):
            gate.wait(5)
            super()._write(*a)
    w = Slow(tmp_path, max_queue=2)
    results = [w.record(float(i), "x", i) for i in range(10)]
    gate.set()
    info = w.close()
    assert results.count(False) == info["dropped"] >= 7 and info["records"] + info["dropped"] == 10
    assert json.loads((tmp_path / "manifest.json").read_text())["dropped"] == info["dropped"]


def test_live_and_recorded_sources_are_interchangeable(app, tmp_path):
    """The README pattern: record a source, then swap it for a Replay with the same output names."""
    record_clock(app, tmp_path / "rec", count=4)
    seen = []
    _sink(app, seen)
    app.run_sync(wf([("src", CLOCK, {"count": 4, "interval": 0.5}), ("s", "tests.rec_sink", {})],
                    [("src.index", "s.value")]))
    live, seen[:] = list(seen), []
    app.run_sync(wf([("src", R + "replay", {"path": str(tmp_path / "rec"), "speed": 0},
                      {"interface": ports("out", index="core.int", time="core.float")}),
                     ("s", "tests.rec_sink", {})], [("src.index", "s.value")]))
    assert live == seen == [(0, 0.0), (1, 0.5), (2, 1.0), (3, 1.5)]


def test_run_end_finishes_an_open_recording(app, tmp_path):
    w = wf([("c", CLOCK, {"count": 3}),
            ("r", R + "recorder", {"path": str(tmp_path / "rec")})], [("c.index", "r.value")])
    assert app.run_sync(w).status == "completed"
    m = json.loads((tmp_path / "rec" / "manifest.json").read_text())
    assert m["status"] == "complete" and m["records"] == 3 and m["closed"]
