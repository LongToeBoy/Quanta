"""quanta.visualization: bounded histories, downsampling and declarative display specs, and the
engine's rate-limited displays (ctx.show(..., rate=...))."""
import asyncio
import base64
import json
import time

import numpy as np
import pytest

from conftest import wf
from nodekit import Harness

V = "quanta.visualization."
CLOCK = "quanta.timing.virtual_clock"
ALL = ["number", "text", "indicator", "gauge", "line", "multi", "scope", "xy", "scatter", "spectrum",
       "histogram", "heatmap", "image", "table", "candles"]


def spec(h):
    return h.node.build()


def test_all_nodes_registered_described_and_json_safe(app):
    for n in ALL:
        cls = app.nodes.get(V + n)
        assert cls is not None, n
        d = cls.describe()
        assert d["description"] and d["category"] == "Visualization"
        assert any(p["name"] == "refresh_hz" for p in d["parameters"])
        h = Harness(app, V + n)
        s = spec(h)  # an empty display is valid too
        json.dumps(s, allow_nan=False)


def test_headless_run_keeps_latest_display_and_counts_coalescing(app):
    w = wf([("c", CLOCK, {"count": 3000, "interval": 0.001}),
            ("l", V + "line", {"history": 500, "max_points": 100}), ("n", V + "number", {})],
           [("c.index", "l.value"), ("c.index", "n.value")])
    res = app.run_sync(w)
    assert res.status == "completed"
    line = res.displays["l"]
    assert line["kind"] == "plot"
    s = line["data"]["series"][0]
    assert len(s["y"]) <= 100 and max(s["y"]) == 2999 and min(s["y"]) == 2500
    assert line["data"]["stats"]["received"] == 3000 and line["data"]["stats"]["decimated"] == 400
    c = res.nodes["l"].counters
    assert c["history_evicted"] == 2500 and c["display_coalesced"] == 2999 and c["display_decimated"] == 400
    assert res.displays["n"]["data"]["value"] == 2999.0


def test_observed_displays_are_rate_limited_and_end_with_the_latest(app):
    seen = []
    app.engine.listeners.append(lambda e: seen.append(e) if e["type"] == "node_display" else None)
    w = wf([("c", CLOCK, {"count": 200, "interval": 0.01}), ("n", V + "number", {"refresh_hz": 20})],
           [("c.index", "n.value")], settings={"timing": {"mode": "realtime"}})
    t0 = time.monotonic()
    res = app.run_sync(w)
    elapsed = time.monotonic() - t0
    assert res.status == "completed"
    shown = [e for e in seen if e["node"] == "n"]
    assert shown[-1]["data"]["value"] == 199.0
    assert len(shown) <= elapsed * 20 + 3 and len(shown) < 200


def test_unrated_show_is_immediate_and_callable_data_is_evaluated(app):
    from quanta.sdk import Input, Node

    class Shower(Node):
        identifier = "tests.shower"
        display_name = "Shower"
        category = "Test"
        run_in_thread = True  # from a worker thread
        inputs = {"value": Input("core.any")}

        def process(self, inputs, ctx):
            ctx.show("text", {"text": str(inputs["value"])})
            ctx.show("lazy", lambda: {"v": inputs["value"]}, rate=5)

    app.nodes.register(Shower, owner="tests")
    seen = []
    app.engine.listeners.append(lambda e: seen.append(e) if e["type"] == "node_display" else None)
    res = app.run_sync(wf([("c", CLOCK, {"count": 5}), ("s", "tests.shower", {})], [("c.index", "s.value")]))
    assert res.status == "completed"
    assert [e["data"]["text"] for e in seen if e["kind"] == "text"] == ["0", "1", "2", "3", "4"]
    assert [e for e in seen if e["kind"] == "lazy"][-1]["data"] == {"v": 4}


def test_decimation_keeps_peaks():
    from importlib import import_module
    import sys
    c = sys.modules[[m for m in sys.modules if m.endswith("quanta-visualization.nodes.common")
                     or m.endswith("visualization.nodes.common")][0]]
    x = np.arange(10000.0)
    y = np.zeros(10000)
    y[1234], y[8765] = 50.0, -40.0
    xs, ys, removed = c.decimate(x, y, 200)
    assert len(ys) == 200 and removed == 9800 and ys.max() == 50.0 and ys.min() == -40.0
    r = c.Ring(5)
    assert r.append(np.arange(3.0)) == 0 and r.append(np.arange(3.0, 7.0)) == 2
    assert r.values()[:, 0].tolist() == [2, 3, 4, 5, 6] and r.total == 7
    assert c.compact([1.0, float("nan"), float("inf"), 1 / 3]) == [1.0, None, None, 0.333333]


def test_line_multichannel_audio_like_blocks_and_time_axis(app):
    class Block:
        def __init__(self, a, t):
            self.samples, self.sample_rate, self.time = a, 100, t
    h = Harness(app, V + "line", x="time")
    h({"value": Block(np.column_stack([np.zeros(10), np.ones(10)]), 5.0)}, metas={"value": 5.0})
    s = spec(h)
    assert [x["name"] for x in s["series"]] == ["value[0]", "value[1]"]
    assert s["series"][0]["x"][0] == 5.0 and s["series"][0]["x"][-1] == pytest.approx(5.09)
    assert s["x"]["label"] == "time" and s["x"]["unit"] == "s" and s["x"]["time"] is True
    assert "time" not in spec(Harness(app, V + "line"))["x"]
    m = Harness(app, V + "multi", channel_names="left,right", layout="stacked")
    m({"a": 1.0, "b": 2.0}, metas={"a": 0.0, "b": 0.0})
    m({"a": 3.0}, metas={"a": 1.0})
    s = spec(m)
    assert s["stacked"] and [x["name"] for x in s["series"]] == ["left", "right"]
    assert s["series"][0]["y"] == [1.0, 3.0] and s["series"][1]["y"] == [2.0]
    assert s["y"]["min"] is None
    h2 = Harness(app, V + "line", auto_scale=False, y_min=-1, y_max=1, y_log=True, unit="V", colors="red")
    s2 = spec(h2)
    assert s2["y"] == {"label": "", "unit": "V", "log": True, "min": -1.0, "max": 1.0}


def test_oscilloscope_trigger_modes(app):
    sig = np.sin(np.arange(2000) * 2 * np.pi / 100)  # period 100 samples
    h = Harness(app, V + "scope", window=100, level=0.5, pre_trigger=0.2)
    h({"value": sig}, metas={"value": 0.0})
    s = spec(h)
    assert s["status"] == "triggered" and h.fired and h.fired[-1][0] == "triggered"
    y = s["series"][0]["y"]
    assert y[19] < 0.5 <= y[20]  # the crossing sits at the pre-trigger offset
    single = Harness(app, V + "scope", window=100, level=0.5, trigger="single")
    single({"value": sig}, metas={"value": 0.0})
    assert spec(single)["status"] == "stopped" and len(single.fired) == 1
    single({"value": sig}, metas={"value": 0.0})
    assert len(single.fired) == 1
    single(event="arm")
    single({"value": sig}, metas={"value": 0.0})
    assert len(single.fired) == 2
    auto = Harness(app, V + "scope", window=100, level=5.0)  # never crosses
    auto({"value": sig}, metas={"value": 0.0})
    assert spec(auto)["status"] == "waiting" and len(spec(auto)["series"][0]["y"]) == 100
    normal = Harness(app, V + "scope", window=100, level=5.0, trigger="normal")
    normal({"value": sig}, metas={"value": 0.0})
    assert spec(normal)["series"] == []


def test_spectrum_finds_the_peak_and_histogram_counts(app):
    t = np.arange(4096) / 1000.0
    h = Harness(app, V + "spectrum", size=1024)

    class Block:
        samples, sample_rate = np.sin(2 * np.pi * 125 * t)[:, None], 1000
    h({"value": Block()}, metas={"value": 0.0})
    s = spec(h)
    assert s["peak"]["x"] == pytest.approx(125, abs=1.0) and s["peak"]["y"] == pytest.approx(1.0, abs=0.05)
    assert s["y"]["unit"] == "dB" and s["x"]["unit"] == "Hz"
    # input = spectrum: an already computed magnitude array is shown as it is, over 0 .. rate / 2
    given = Harness(app, V + "spectrum", input="spectrum", sample_rate=1000.0)
    mag = np.zeros(501)
    mag[125] = 3.0
    given({"value": mag}, metas={"value": 0.0})
    s = spec(given)
    assert s["peak"] == {"x": pytest.approx(125.0), "y": 3.0} and s["series"][0]["x"][-1] == pytest.approx(500.0)
    given({"value": np.fft.rfft(np.ones(8))}, metas={"value": 1.0})  # complex: shown as magnitude
    assert spec(given)["series"][0]["y"][0] == pytest.approx(8.0)
    hist = Harness(app, V + "histogram", bins=4, range_min=0, range_max=4)
    hist({"value": [0.5, 1.5, 1.5, 3.5, 9]}, metas={"value": 0.0})
    s = spec(hist)
    assert s["counts"] == [1, 2, 0, 1] and s["edges"] == [0, 1, 2, 3, 4] and s["n"] == 5


def test_heatmap_and_image_are_sent_as_compressed_images(app):
    h = Harness(app, V + "heatmap", max_size=16)
    h({"value": np.arange(64 * 32, dtype=float).reshape(64, 32)}, metas={"value": 0.0})
    s = spec(h)
    assert s["image"].startswith("data:image/png;base64,") and (s["rows"], s["cols"]) == (64, 32)
    assert s["min"] == 0 and s["max"] > 0 and len(s["colormap"]) == 16 and not s["waterfall"]
    png = base64.b64decode(s["image"].split(",", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    w = Harness(app, V + "heatmap", history=3)
    for i in range(5):
        w({"value": np.full(8, float(i))}, metas={"value": float(i)})
    assert spec(w)["waterfall"] and spec(w)["rows"] == 3 and w.node.evicted == 2

    class Frame:
        image, color = np.zeros((480, 640, 3), dtype=np.uint8), "bgr"
    im = Harness(app, V + "image", max_width=160, max_height=120, format="png")
    im({"value": Frame()}, metas={"value": 0.0})
    s = spec(im)
    assert (s["width"], s["height"], s["source_width"]) == (160, 120, 640) and s["src"].startswith("data:image/png")
    im({"value": np.random.rand(10, 10)}, metas={"value": 0.0})
    assert spec(im)["width"] == 10
    im({"value": "nope"}, metas={"value": 0.0})
    assert spec(im)["src"] is None


def test_table_candles_text_indicator_gauge(app):
    t = Harness(app, V + "table", history=2)
    t({"value": {"a": 1, "b": float("nan")}}, metas={"value": 0.0})
    t({"value": [{"a": 2}, {"c": "x"}]}, metas={"value": 0.0})
    s = spec(t)
    assert s["columns"] == ["a", "c"] and s["rows"] == [[None, "x"], [2, None]] and t.node.evicted == 1
    k = Harness(app, V + "candles", period=3)
    for v in [1, 5, 2, 3, 3, 0, 7]:
        k({"value": v}, metas={"value": 0.0})
    s = spec(k)
    assert [c[1:5] for c in s["candles"]] == [[1, 5, 1, 2], [3, 3, 0, 0], [7, 7, 7, 7]] and s["open"]
    k({"value": {"open": 1, "high": 2, "low": 0, "close": 1.5, "time": 9}}, metas={"value": 0.0})
    assert spec(k)["candles"][-1] == [9, 1, 2, 0, 1.5, 0]
    x = Harness(app, V + "text", label="v", format=".2f", history=2)
    for v in (1, 2, 3):
        x({"value": v}, metas={"value": 0.0})
    assert spec(x) == {"text": "v: 3.00", "lines": ["v: 2.00", "v: 3.00"]}
    i = Harness(app, V + "indicator", threshold=0.5)
    i({"value": 0.7}, metas={"value": 0.0})
    i({"value": 0.2}, metas={"value": 0.0})
    assert spec(i)["state"] is False and spec(i)["changes"] == 1 and spec(i)["label"] == "OFF"
    g = Harness(app, V + "gauge", maximum=10, warning=7, unit="bar")
    g({"value": 8.25}, metas={"value": 0.0})
    assert spec(g)["text"] == "8.2" or spec(g)["text"] == "8.3"
    assert spec(g)["warning"] == 7 and spec(g)["unit"] == "bar"


def test_clear_event_and_xy_scatter(app):
    xy = Harness(app, V + "xy", max_points=10)
    xy({"x": np.arange(100.0), "y": np.arange(100.0) * 2}, metas={"x": 0.0, "y": 0.0})
    s = spec(xy)
    assert len(s["series"][0]["x"]) <= 10 and s["series"][0]["x"][-1] == 99 and s["series"][0]["mode"] == "line"
    xy(event="clear")
    assert spec(xy)["series"] == []
    sc = Harness(app, V + "scatter", point_size=5)
    sc({"x": 1, "y": 2}, metas={"x": 0.0, "y": 0.0})
    assert spec(sc)["series"][0] | {} == {"name": "y", "color": "#4ea1ff", "mode": "scatter", "x": [1.0],
                                          "y": [2.0], "size": 5.0}
