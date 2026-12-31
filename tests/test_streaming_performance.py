"""Streaming performance checks with simulated devices: a microphone at a small block size
keeps up without drops, camera frames fan out to several consumers by reference (no copies),
and a large array goes through a chain of view nodes without being copied."""
import time

import numpy as np

from conftest import wf

SEEN: dict[str, list] = {}


def _install_recorder(app):
    from quanta.sdk import Input, Node, Output

    class Recorder(Node):
        identifier = "tests.perf_recorder"
        display_name = "Recorder"
        category = "Test"
        run_in_thread = False
        inputs = {"value": Input("core.any")}
        outputs = {"n": Output("core.int")}
        parameters = {}

        def setup(self, ctx):
            self.key = str(id(self))
            SEEN[self.key] = []

        def process(self, inputs, ctx):
            v = inputs["value"]
            SEEN[self.key].append(getattr(v, "image", getattr(v, "samples", v)))
            return {"n": len(SEEN[self.key])}

    app.nodes.register(Recorder, owner="tests")


def test_microphone_small_blocks_keep_up(app):
    _install_recorder(app)
    w = wf([("mic", "quanta.audio.microphone", {"device": "sim://sine", "sample_rate": 48000, "block_size": 128,
                                                "max_blocks": 200}),
            ("rec", "tests.perf_recorder", {})],
           [("mic.block", "rec.value")])
    t0 = time.perf_counter()
    res = app.run_sync(w, retain_all=True)
    took = time.perf_counter() - t0
    assert res.status == "completed", res
    assert res.nodes["mic"].counters.get("dropped_blocks", 0) == 0  # 375 blocks/s without loss
    assert res.output("rec", "n") == 200 and res.output("mic", "block").frame == 199 * 128
    assert took < 200 * 128 / 48000 + 2.0


def test_camera_frames_fan_out_by_reference(app):
    _install_recorder(app)
    SEEN.clear()
    w = wf([("cap", "quanta.video.capture", {"device": "sim://moving?width=640&height=480&fps=120",
                                             "max_frames": 40, "queue_frames": 64}),
            ("a", "tests.perf_recorder", {}), ("b", "tests.perf_recorder", {})],
           [("cap.frame", "a.value"), ("cap.image", "b.value")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    assert res.nodes["cap"].counters.get("dropped_frames", 0) == 0
    lists = [v for v in SEEN.values() if v]
    assert len(lists) == 2 and len(lists[0]) == len(lists[1]) == 40
    assert all(x is y for x, y in zip(*lists))  # the same array object reached both consumers
    assert not lists[0][0].flags.writeable


def test_large_array_view_chain_does_not_copy(app):
    _install_recorder(app)
    SEEN.clear()
    big = np.arange(4_000_000, dtype=np.float64)  # 32 MB
    from quanta.sdk import Node, Output

    class Big(Node):
        identifier = "tests.big_array"
        display_name = "Big array"
        category = "Test"
        outputs = {"array": Output("quanta.numpy.ndarray")}

        def process(self, inputs, ctx):
            return {"array": big}

    app.nodes.register(Big, owner="tests")
    w = wf([("src", "tests.big_array", {}),
            ("r", "quanta.numpy.reshape", {"shape": [2000, 2000]}),
            ("t", "quanta.numpy.transpose", {}),
            ("s", "quanta.numpy.slice", {"index": "::2, :"}),
            ("rec", "tests.perf_recorder", {})],
           [("src.array", "r.array"), ("r.array", "t.array"), ("t.array", "s.array"), ("s.result", "rec.value")])
    assert app.validate(w).ok, app.validate(w).issues
    t0 = time.perf_counter()
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    out = res.output("s", "result")
    assert out.shape == (1000, 2000) and np.shares_memory(out, big)
    assert time.perf_counter() - t0 < 2.0
