"""quanta.video with simulated cameras: continuous timestamped capture, Camera Open with
size and color, queue overflow counting, snapshots, read failures, file write and read round
trips, conversions, encode and decode, frame info and clean failures."""
import sys
import time

import numpy as np
import pytest

from conftest import wf
from nodekit import Harness, call

V = "quanta.video."


def _sim():
    return next(m for n, m in sys.modules.items() if n.endswith("video.nodes.simulated") and hasattr(m, "stamp_of"))


def _install_slow_sink(app):
    from quanta.sdk import Input, Node, Output

    class SlowFrameSink(Node):
        identifier = "tests.slow_frame_sink"
        display_name = "Slow frame sink"
        category = "Test"
        run_in_thread = False
        inputs = {"frame": Input("quanta.video.frame")}
        outputs = {"seen": Output("core.int")}

        def setup(self, ctx):
            self.n = 0

        async def process(self, inputs, ctx):
            import asyncio
            await asyncio.sleep(0.05)
            self.n += 1
            return {"seen": self.n}

    app.nodes.register(SlowFrameSink, owner="tests")


def test_camera_list_without_probing(app):
    out = call(app, V + "cameras", probe=0)
    assert "sim://moving" in out["devices"] and all(c["simulated"] for c in out["cameras"])


def test_capture_is_continuous_and_timed(app):
    w = wf([("cap", V + "capture", {"device": "sim://counter?fps=100&width=40&height=30", "max_frames": 10}),
            ("info", V + "frame_info", {})],
           [("cap.frame", "info.frame")])
    assert app.validate(w).ok, app.validate(w).issues
    t0 = time.time()
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    assert time.time() - t0 >= 9 / 100 * 0.8  # paced like a camera
    f = res.output("cap", "frame")
    assert f.sequence == 9 and f.index == 9 and f.dropped == 0 and _sim().stamp_of(f.image) == 9
    assert f.image.shape == (30, 40, 3) and f.image.dtype == np.uint8 and not f.image.flags.writeable
    assert abs(f.time - time.time()) < 5 and f.fps == 100
    assert res.output("info", "width") == 40 and res.output("info", "info")["color"] == "bgr"
    assert res.output("cap", "camera").closed  # opened here, closed at max_frames


def test_camera_open_size_color_and_close(app):
    w = wf([("cam", V + "camera_open", {"device": "sim://moving", "width": 64, "height": 48, "color": "rgb"}),
            ("cap", V + "capture", {"max_frames": 3})],
           [("cam.camera", "cap.camera")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    f = res.output("cap", "frame")
    assert f.image.shape == (48, 64, 3) and f.color == "rgb"
    assert res.output("cam", "info")["width"] == 64 and res.output("cam", "camera").closed  # owned by the run
    w = wf([("cam", V + "camera_open", {"device": "sim://bars"}), ("close", V + "camera_close", {})],
           [("cam.camera", "close.camera")])
    res = app.run_sync(w, retain_all=True)
    assert res.output("close", "closed") is True and res.output("close", "info")["state"] == "closed"


@pytest.mark.parametrize("policy", ["drop_oldest", "drop_newest"])
def test_queue_overflow_is_counted(app, policy):
    _install_slow_sink(app)
    w = wf([("cap", V + "capture", {"device": "sim://counter?fps=400&width=16&height=8", "queue_frames": 2,
                                    "overflow": policy, "max_frames": 6}),
            ("slow", "tests.slow_frame_sink", {}, {"timing": {"busy": "queue", "queue_size": 1}})],
           [("cap.frame", "slow.frame")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    assert res.nodes["cap"].counters.get("dropped_frames", 0) > 0
    f = res.output("cap", "frame")
    assert f.index > f.sequence and _sim().stamp_of(f.image) == f.index  # gaps are visible
    assert res.output("slow", "seen") == 6


def test_two_captures_on_one_camera_each_get_every_frame(app):
    from quanta.sdk import Input, Node

    seen: dict = {}

    class IndexSink(Node):
        identifier = "tests.frame_index_sink"
        display_name = "Frame index sink"
        category = "Test"
        run_in_thread = False
        inputs = {"frame": Input("quanta.video.frame")}

        def process(self, inputs, ctx):
            seen.setdefault(ctx.node_id, []).append(inputs["frame"].index)
            return {}

    app.nodes.register(IndexSink, owner="tests")
    w = wf([("cam", V + "camera_open", {"device": "sim://counter?fps=200&width=16&height=8", "queue_frames": 32}),
            ("a", V + "capture", {"max_frames": 12}), ("b", V + "capture", {"max_frames": 12}),
            ("sa", "tests.frame_index_sink", {}), ("sb", "tests.frame_index_sink", {})],
           [("cam.camera", "a.camera"), ("cam.camera", "b.camera"), ("a.frame", "sa.frame"), ("b.frame", "sb.frame")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    for sink in ("sa", "sb"):
        idx = seen[sink]
        assert len(idx) == 12 and idx == list(range(idx[0], idx[0] + 12)), (sink, idx)  # no frame shared away
    assert res.output("cam", "camera").info()["consumers"] == 0  # both readers detached


def test_read_failures_and_every(app):
    w = wf([("cap", V + "capture", {"device": "sim://counter?fps=200&fail_every=4&width=8&height=8",
                                    "max_frames": 4, "every": 2})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    c = res.nodes["cap"].counters
    assert c.get("read_failures", 0) >= 1 and c.get("skipped_frames", 0) >= 3


def test_snapshot_fresh_frames(app):
    h = Harness(app, V + "snapshot", device="sim://counter?fps=100&width=8&height=8", timeout=2.0)
    try:
        a = h({})["frame"]
        b = h({})["frame"]
        assert b.index > a.index and b.sequence == a.sequence + 1
        assert _sim().stamp_of(b.image) == b.index
    finally:
        h.close()


def test_file_write_read_round_trip(app, tmp_path):
    path = tmp_path / "clip.avi"
    h = Harness(app, V + "file_write", path=str(path), codec="MJPG", fps=25.0)
    for n in range(20):
        out = h({"image": np.full((48, 64, 3), n * 10, dtype=np.uint8)})
    assert out["frames"] == 20
    with pytest.raises(Exception, match="resize"):
        h({"image": np.zeros((10, 10, 3), np.uint8)})
    h.close()
    w = wf([("rd", V + "file_read", {"path": str(path), "start": 5, "max_frames": 3, "color": "gray"})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    info = res.output("rd", "info")
    assert info["frame_count"] == 20 and info["width"] == 64 and abs(info["fps"] - 25) < 0.01
    f = res.output("rd", "frame")
    assert f.index == 7 and f.sequence == 2 and f.image.shape == (48, 64) and f.color == "gray"
    assert abs(float(f.image.mean()) - 70) < 4 and abs(f.position - 7 / 25) < 1e-6
    full = app.run_sync(wf([("rd", V + "file_read", {"path": str(path)})], []), retain_all=True)
    assert full.output("rd", "frame").index == 19  # lossless to the end
    with pytest.raises(Exception, match="exists"):
        call(app, V + "file_write", {"image": np.zeros((8, 8, 3), np.uint8)}, path=str(path), codec="MJPG")


def test_bad_sources_fail_cleanly(app, tmp_path):
    res = app.run_sync(wf([("cap", V + "capture", {"device": "sim://nope"})], []), retain_all=True)
    assert "unknown simulated camera" in str(res.nodes["cap"].error)
    res = app.run_sync(wf([("rd", V + "file_read", {"path": str(tmp_path / "none.mp4")})], []), retain_all=True)
    assert "no such file" in str(res.nodes["rd"].error)


def test_convert_encode_decode(app):
    img = np.zeros((40, 60, 3), np.uint8)
    img[:, :30] = (255, 0, 0)  # blue in BGR on the left
    out = call(app, V + "convert", {"image": img}, color="rgb", width=30, flip="horizontal")
    r = out["image"]
    assert r.shape == (20, 30, 3) and tuple(r[0, -1]) == (0, 0, 255) and tuple(r[0, 0]) == (0, 0, 0)
    assert not r.flags.writeable
    g = call(app, V + "convert", {"image": img}, color="gray", crop="0,0,10,5")["frame"]
    assert g.image.shape == (5, 10) and g.color == "gray"
    with pytest.raises(Exception, match="outside"):
        call(app, V + "convert", {"image": img}, crop="50,0,20,5")
    enc = call(app, V + "encode", {"image": img}, format="png")
    assert enc["mime"] == "image/png" and enc["data"][:4] == b"\x89PNG"
    dec = call(app, V + "decode", {"data": enc["data"]})
    assert np.array_equal(dec["image"], img)
    jpg = call(app, V + "encode", {"image": img}, quality=50)
    assert jpg["data"][:2] == b"\xff\xd8"
