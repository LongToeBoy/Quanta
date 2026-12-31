"""The visualization nodes. Each is a sink: it stores new values in a bounded history
(``take``), and builds a declarative display spec (``build``) only when the engine sends a
display, at most ``refresh_hz`` times per second, however fast data arrives."""
from __future__ import annotations

import base64
import math
import os
import time as _time
from collections import deque
from typing import Any

import numpy as np

from quanta.sdk import EventInput, EventOutput, Input, Parameter

from .common import (VizNode, Ring, axis, colormap_lut, colors, common_params, compact, decimate, encode_image,
                     finite, names, plot_params, png_data_url, sample_rate, samples, scalar, shrink)

ANY_IN = Input("core.any")


def _axes(p: dict) -> tuple[dict, dict]:
    auto = p.get("auto_scale", True)
    mode = p.get("x")
    label, unit = p.get("x_label", ""), p.get("x_unit")
    if mode in ("seconds", "time"):
        label = "time" if label == "sample" else label
        unit = unit or "s"
    x = axis(label, unit, p.get("x_log", False), p.get("x_min"), p.get("x_max"), auto)
    if mode == "time":
        x["time"] = True  # timestamps: the UI shows wall-clock values (>= 1e8 s) as time of day
    return x, axis(p.get("y_label", ""), p.get("unit"), p.get("y_log", False), p.get("y_min"), p.get("y_max"), auto)


def _when(ctx, port: str) -> float:
    m = ctx.meta(port)
    if m is not None and m.time is not None:
        return float(m.time)
    return float(ctx.time) if ctx.time is not None else _time.time()


def _fmt(v: Any, spec: str = "") -> str:
    if spec:
        try:
            return format(v, spec)
        except (TypeError, ValueError):
            pass
    return v if isinstance(v, str) else repr(v)


def _cell(v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v[:500]
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = finite(v)
        return None if f is None else float(f"{f:.6g}")
    return repr(v)[:500]


# ---------------------------------------------------------------- values and text
class NumericDisplay(VizNode):
    """Shows the latest number large, with its unit, the minimum and maximum seen and a trend
    line of the recent history. Arrays and audio blocks show their last value."""
    identifier = "quanta.visualization.number"
    display_name = "Numerical Display"
    kind = "value"
    inputs = {"value": Input("core.any", "a number (or the last element of an array)")}
    parameters = {**common_params(200),
                  "unit": Parameter("string", default=""),
                  "decimals": Parameter("int", default=3, minimum=0, maximum=15, runtime_mutable=True),
                  "notation": Parameter("choice", default="auto", choices=("auto", "fixed", "scientific")),
                  "trend": Parameter("bool", default=True, description="show the history as a small line")}

    def clear(self) -> None:
        self.ring = Ring(self.parameters["history"])
        self.value = None
        self.lo = self.hi = None

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        v = scalar(inputs.get("value"))
        self.received += 1
        if v is None:
            return
        self.value = v
        self.lo = v if self.lo is None else min(self.lo, v)
        self.hi = v if self.hi is None else max(self.hi, v)
        self.evicted += self.ring.append(np.array([v]))

    def build(self) -> dict:
        p = self.parameters
        v, d = self.value, p["decimals"]
        if v is None:
            text = "-"
        elif p["notation"] == "scientific" or (p["notation"] == "auto" and v != 0 and not 1e-3 <= abs(v) < 1e7):
            text = f"{v:.{d}e}"
        else:
            text = f"{v:.{d}f}"
        trend = compact(self.ring.values()[:, 0], 5) if p["trend"] else []
        return {"value": v, "text": text, "unit": p["unit"], "min": self.lo, "max": self.hi, "trend": trend}


class TextDisplay(VizNode):
    """Shows values as text: the latest one and a scrolling list of the last ``history`` lines.
    Strings show as they are, other values as their Python representation, or with ``format``
    (a format spec such as ``.3f`` or ``>10``)."""
    identifier = "quanta.visualization.text"
    display_name = "Text Display"
    kind = "text"
    inputs = {"value": ANY_IN}
    parameters = {**common_params(20),
                  "label": Parameter("string", default="", description="prefix of every line"),
                  "format": Parameter("string", default="", description="Python format spec for the value"),
                  "max_chars": Parameter("int", default=2000, minimum=10, description="per line")}

    def clear(self) -> None:
        self.lines: deque[str] = deque(maxlen=self.parameters["history"])

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        p = self.parameters
        text = _fmt(inputs.get("value"), p["format"])[:p["max_chars"]]
        if p["label"]:
            text = f"{p['label']}: {text}"
        self.received += 1
        if len(self.lines) == self.lines.maxlen:
            self.evicted += 1
        self.lines.append(text)

    def build(self) -> dict:
        return {"text": self.lines[-1] if self.lines else "", "lines": list(self.lines)}


class BooleanIndicator(VizNode):
    """A lamp: on for true values (or numbers above ``threshold``), off otherwise."""
    identifier = "quanta.visualization.indicator"
    display_name = "Boolean Indicator"
    kind = "indicator"
    inputs = {"value": ANY_IN}
    parameters = {**common_params(1),
                  "on_label": Parameter("string", default="ON"), "off_label": Parameter("string", default="OFF"),
                  "on_color": Parameter("string", default="#3fb950"),
                  "off_color": Parameter("string", default="#6e7681"),
                  "threshold": Parameter("float", default=None,
                                         description="numbers above it are on (empty: any non-zero)")}
    parameters.pop("history")

    def clear(self) -> None:
        self.state: bool | None = None
        self.changes = 0

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        v, t = inputs.get("value"), self.parameters["threshold"]
        if t is not None and (num := scalar(v)) is not None and not isinstance(v, str):
            state = num > t
        elif isinstance(v, np.ndarray):
            state = bool(v.size and v.reshape(-1)[-1])
        else:
            state = bool(v)
        self.received += 1
        if self.state is not None and state != self.state:
            self.changes += 1
        self.state = bool(state)

    def build(self) -> dict:
        p, on = self.parameters, bool(self.state)
        return {"state": self.state, "label": p["on_label"] if on else p["off_label"],
                "color": p["on_color"] if on else p["off_color"], "changes": self.changes}


class Gauge(VizNode):
    """A dial (or bar) between ``minimum`` and ``maximum`` with optional warning and alarm zones."""
    identifier = "quanta.visualization.gauge"
    display_name = "Gauge"
    kind = "gauge"
    inputs = {"value": ANY_IN}
    parameters = {**common_params(1),
                  "minimum": Parameter("float", default=0.0, runtime_mutable=True),
                  "maximum": Parameter("float", default=100.0, runtime_mutable=True),
                  "unit": Parameter("string", default=""),
                  "decimals": Parameter("int", default=1, minimum=0, maximum=15),
                  "warning": Parameter("float", default=None, description="start of the warning zone"),
                  "alarm": Parameter("float", default=None, description="start of the alarm zone"),
                  "log": Parameter("bool", default=False, description="logarithmic scale (positive range)"),
                  "style": Parameter("choice", default="arc", choices=("arc", "bar")),
                  "color": Parameter("string", default="#4ea1ff")}
    parameters.pop("history")

    def clear(self) -> None:
        self.value = None

    def take(self, inputs, ctx) -> None:
        if self.fresh(ctx, "value"):
            self.received += 1
            v = scalar(inputs.get("value"))
            if v is not None:
                self.value = v

    def build(self) -> dict:
        p = self.parameters
        v = self.value
        return {"value": v, "text": "-" if v is None else f"{v:.{p['decimals']}f}", "min": p["minimum"],
                "max": p["maximum"], "unit": p["unit"], "warning": p["warning"], "alarm": p["alarm"],
                "log": p["log"], "style": p["style"], "color": p["color"]}


# ---------------------------------------------------------------- time series
class _Series:
    """x and y history of one input (Ring of rows [x, ch0, ch1...])."""

    def __init__(self, capacity: int) -> None:
        self.ring = Ring(capacity, 2)
        self.count = 0

    def add(self, v: Any, ctx, port: str, x_mode: str, rate_param: float) -> int:
        a = samples(v)
        if a is None or a.size == 0:
            return 0
        a = a.reshape(len(a), -1)
        n = len(a)
        if x_mode == "time":
            rate = sample_rate(v, rate_param)
            t0 = getattr(v, "time", None)
            t0 = float(t0) if isinstance(t0, (int, float)) and not isinstance(t0, bool) else _when(ctx, port)
            x = t0 + np.arange(n) / rate
        elif x_mode == "seconds":
            x = (self.count + np.arange(n)) / sample_rate(v, rate_param)
        else:
            x = self.count + np.arange(n, dtype=float)
        self.count += n
        if self.ring.channels != a.shape[1] + 1 and self.ring.n:
            self.ring = Ring(self.ring.capacity, a.shape[1] + 1)  # the channel count changed: restart
        return self.ring.append(np.column_stack([x, a]))


def _x_param(default: str = "index") -> dict[str, Parameter]:
    return {"x": Parameter("choice", default=default, choices=("index", "seconds", "time"),
                           description="index = sample number; seconds = index / sample rate; "
                                       "time = the values' timestamps (virtual time in simulations)"),
            "sample_rate": Parameter("float", default=0.0, minimum=0.0, unit="Hz",
                                     description="for x = seconds and arrays (0: from audio blocks, else 1)")}


def _series_specs(node: VizNode, groups: list[tuple[str, np.ndarray, int]], p: dict, mode: str) -> list[dict]:
    """groups: (base name, rows of [x, ch...], channel count)."""
    labels: list[str] = []
    for base, _, k in groups:
        labels += [base] if k == 1 else [f"{base}[{i}]" for i in range(k)]
    labels = names(p, labels)
    cols = colors(p, len(labels))
    out, j = [], 0
    for _, rows, k in groups:
        for c in range(k):
            x, y, removed = decimate(rows[:, 0], rows[:, c + 1], p["max_points"])
            node.note_decimated(removed)
            out.append({"name": labels[j], "color": cols[j], "mode": mode, "x": compact(x, 10), "y": compact(y)})
            j += 1
    return out


class LinePlot(VizNode):
    """A scrolling line plot of a number stream. Arrays and audio blocks add all their samples
    (one line per channel). Long histories are min/max downsampled to ``max_points``."""
    identifier = "quanta.visualization.line"
    display_name = "Line Plot"
    kind = "plot"
    inputs = {"value": Input("core.any", "numbers, arrays of shape (n,) or (n, channels), audio blocks")}
    parameters = {**plot_params(1000, x_label="sample"), **_x_param(),
                  "channel_names": Parameter("string", default="", description="comma separated"),
                  "style": Parameter("choice", default="line", choices=("line", "step", "scatter"))}

    def clear(self) -> None:
        self.series = _Series(self.parameters["history"])

    def take(self, inputs, ctx) -> None:
        if self.fresh(ctx, "value"):
            self.received += 1
            p = self.parameters
            self.evicted += self.series.add(inputs.get("value"), ctx, "value", p["x"], p["sample_rate"])

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        rows = self.series.ring.values()
        groups = [("value", rows, rows.shape[1] - 1)] if len(rows) else []
        return {"x": x, "y": y, "series": _series_specs(self, groups, p, p["style"])}


class MultiChannelPlot(VizNode):
    """Several signals in one plot, overlaid or stacked: one channel per input (add inputs for
    more), and one per column of 2-D arrays and multichannel audio blocks."""
    identifier = "quanta.visualization.multi"
    display_name = "Multi-channel Plot"
    kind = "plot"
    dynamic_interface = {"inputs": True}
    inputs = {"a": Input("core.any", optional=True), "b": Input("core.any", optional=True)}
    parameters = {**plot_params(1000, x_label="sample"), **_x_param(),
                  "channel_names": Parameter("string", default="", description="comma separated, in input order"),
                  "layout": Parameter("choice", default="overlay", choices=("overlay", "stacked"),
                                      runtime_mutable=True),
                  "style": Parameter("choice", default="line", choices=("line", "step", "scatter"))}

    def clear(self) -> None:
        self.series: dict[str, _Series] = {}

    def take(self, inputs, ctx) -> None:
        p = self.parameters
        for port in type(self).inputs:
            if self.fresh(ctx, port) and inputs.get(port) is not None:
                s = self.series.setdefault(port, _Series(p["history"]))
                self.received += 1
                self.evicted += s.add(inputs[port], ctx, port, p["x"], p["sample_rate"])

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        groups = []
        for port in type(self).inputs:
            s = self.series.get(port)
            if s is not None and s.ring.n:
                rows = s.ring.values()
                groups.append((port, rows, rows.shape[1] - 1))
        return {"x": x, "y": y, "series": _series_specs(self, groups, p, p["style"]),
                "stacked": p["layout"] == "stacked"}


class Oscilloscope(VizNode):
    """A triggered view of a sample stream: a window of ``window`` samples aligned on the moment
    the signal crosses ``level`` (rising or falling edge). auto shows the latest samples when no
    trigger comes; normal holds the last triggered frame; single captures one frame per ``arm``;
    free runs without a trigger."""
    identifier = "quanta.visualization.scope"
    display_name = "Oscilloscope"
    kind = "plot"
    inputs = {"value": Input("core.any", "samples: numbers, arrays, audio blocks")}
    event_inputs = {"clear": EventInput("forget the history"),
                    "arm": EventInput("capture the next trigger (single mode)")}
    event_outputs = {"triggered": EventOutput("payload: sample index of the trigger")}
    parameters = {**plot_params(1000, x_label="time"),
                  "window": Parameter("int", default=500, minimum=8, maximum=1_000_000),
                  "sample_rate": Parameter("float", default=0.0, minimum=0.0, unit="Hz",
                                           description="0: from audio blocks, else 1 (x in samples)"),
                  "channel": Parameter("int", default=0, minimum=0),
                  "trigger": Parameter("choice", default="auto", choices=("auto", "normal", "single", "free"),
                                       runtime_mutable=True),
                  "level": Parameter("float", default=0.0, runtime_mutable=True),
                  "edge": Parameter("choice", default="rising", choices=("rising", "falling"), runtime_mutable=True),
                  "pre_trigger": Parameter("float", default=0.1, minimum=0.0, maximum=0.9,
                                           description="fraction of the window before the trigger"),
                  "color": Parameter("string", default="")}
    parameters.pop("history")

    def clear(self) -> None:
        w = self.parameters["window"]
        self.ring = Ring(4 * w)  # the trigger search buffer
        self.frame: np.ndarray | None = None
        self.triggered = False
        self.scan = 0
        self.last_frame_at = 0
        self.armed = True
        self.rate = 1.0
        self.triggers = 0

    def process(self, inputs, ctx):
        if ctx.event is not None and ctx.event.port == "arm":
            self.armed = True
            self.scan = self.ring.total
            self.show(ctx)
            return {}
        return super().process(inputs, ctx)

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        p = self.parameters
        v = inputs.get("value")
        a = samples(v)
        if a is None or a.size == 0:
            return
        a = a.reshape(len(a), -1)
        self.received += 1
        self.rate = sample_rate(v, p["sample_rate"])
        self.ring.append(a[:, min(p["channel"], a.shape[1] - 1)])
        w = p["window"]
        pre = int(w * p["pre_trigger"])
        post = w - pre
        total, n = self.ring.total, self.ring.n
        base = total - n
        if p["trigger"] == "free":
            if n >= w:
                self.frame, self.triggered = self.ring.values(w)[:, 0], False
            return
        if p["trigger"] == "single" and not self.armed:
            return
        vals = self.ring.values()[:, 0]
        start = max(self.scan, base + 1, base + pre)
        end = total - post + 1
        if end > start:
            prev, cur = vals[start - 1 - base:end - 1 - base], vals[start - base:end - base]
            lvl = p["level"]
            hit = (prev < lvl) & (cur >= lvl) if p["edge"] == "rising" else (prev > lvl) & (cur <= lvl)
            idx = np.flatnonzero(hit)
            if len(idx):
                i = start + int(idx[-1])
                self.frame = vals[i - pre - base:i - pre - base + w].copy()
                self.triggered, self.scan, self.last_frame_at = True, i + post, total
                self.triggers += 1
                ctx.fire("triggered", i)
                if p["trigger"] == "single":
                    self.armed = False
                return
            self.scan = end
        if p["trigger"] == "auto" and n >= w and total - self.last_frame_at >= 2 * w:
            self.frame, self.triggered, self.last_frame_at = self.ring.values(w)[:, 0], False, total

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        if not x["unit"] and self.rate != 1.0:
            x["unit"] = "s"
        series = []
        lines = [{"axis": "y", "value": p["level"], "color": "#f2c94c", "label": "trigger"}]
        if self.frame is not None:
            pre = int(p["window"] * p["pre_trigger"])
            xs = (np.arange(len(self.frame)) - pre) / self.rate
            xd, yd, removed = decimate(xs, self.frame, p["max_points"])
            self.note_decimated(removed)
            series.append({"name": "signal", "color": p["color"] or colors(p, 1)[0], "mode": "line",
                           "x": compact(xd, 10), "y": compact(yd)})
            lines.append({"axis": "x", "value": 0.0, "color": "#888888", "label": ""})
        if p["trigger"] == "single":
            state = "armed" if self.armed else "stopped"
        else:
            state = "triggered" if self.triggered else ("free" if p["trigger"] == "free" else "waiting")
        return {"x": x, "y": y, "series": series, "lines": lines, "status": state, "triggers": self.triggers}


class XYPlot(VizNode):
    """y against x: pairs of numbers (or equal-length arrays) arriving on ``x`` and ``y``, kept
    for ``history`` points and joined by a line (a trajectory)."""
    identifier = "quanta.visualization.xy"
    display_name = "XY Plot"
    kind = "plot"
    mode = "line"
    auto = "all_new"
    inputs = {"x": Input("core.any", "numbers or an array"), "y": Input("core.any", "numbers or an array")}
    parameters = {**plot_params(500, x_label="x", y_label="y"),
                  "color": Parameter("string", default=""), "name": Parameter("string", default="y")}

    def clear(self) -> None:
        self.ring = Ring(self.parameters["history"], 2)

    def take(self, inputs, ctx) -> None:
        if ctx.cause == "event":
            return
        xs, ys = samples(inputs.get("x")), samples(inputs.get("y"))
        if xs is None or ys is None or not xs.size or not ys.size:
            return
        xs, ys = xs.reshape(len(xs), -1)[:, 0], ys.reshape(len(ys), -1)[:, 0]
        if len(xs) == 1 and len(ys) > 1:
            xs = np.repeat(xs, len(ys))
        if len(ys) == 1 and len(xs) > 1:
            ys = np.repeat(ys, len(xs))
        k = min(len(xs), len(ys))
        self.received += 1
        self.evicted += self.ring.append(np.column_stack([xs[:k], ys[:k]]))

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        rows = self.ring.values()
        step = max(1, math.ceil(len(rows) / p["max_points"]))
        if step > 1:  # stride, keeping the newest point; min/max buckets would scramble a trajectory
            keep = rows[::-1][::step][::-1]
            self.note_decimated(len(rows) - len(keep))
            rows = keep
        s = {"name": p["name"], "color": p["color"] or colors(p, 1)[0], "mode": self.mode,
             "x": compact(rows[:, 0]), "y": compact(rows[:, 1])}
        if "point_size" in p:
            s["size"] = p["point_size"]
        return {"x": x, "y": y, "series": [s] if len(rows) else []}


class ScatterPlot(XYPlot):
    """Points (x, y) without connecting lines, kept for ``history`` points."""
    identifier = "quanta.visualization.scatter"
    display_name = "Scatter Plot"
    mode = "scatter"
    parameters = {**XYPlot.parameters, "point_size": Parameter("float", default=3.0, minimum=0.5, maximum=30.0)}


# ---------------------------------------------------------------- distributions
WINDOWS = {"hann": np.hanning, "hamming": np.hamming, "blackman": np.blackman, "rectangular": np.ones}


class SpectrumPlot(VizNode):
    """The amplitude spectrum (FFT) of the latest ``size`` samples, computed only when the display
    refreshes. Optional averaging across refreshes smooths noise. With ``input = spectrum`` the
    value is an already computed one-sided spectrum (for example from NumPy FFT and Magnitude),
    shown as it is over 0 to ``sample_rate / 2``."""
    identifier = "quanta.visualization.spectrum"
    display_name = "Spectrum Plot"
    kind = "plot"
    inputs = {"value": Input("core.any", "samples: arrays or audio blocks (or a spectrum, see input)")}
    parameters = {**plot_params(1, x_label="frequency", y_label="magnitude"),
                  "input": Parameter("choice", default="samples", choices=("samples", "spectrum"),
                                     description="samples: compute the FFT; spectrum: value is a magnitude array"),
                  "size": Parameter("int", default=1024, minimum=8, maximum=1 << 20, description="FFT length"),
                  "sample_rate": Parameter("float", default=0.0, minimum=0.0, unit="Hz",
                                           description="0: from audio blocks, else 1 (x in cycles/sample)"),
                  "channel": Parameter("int", default=0, minimum=0),
                  "window": Parameter("choice", default="hann", choices=("hann", "hamming", "blackman", "rectangular")),
                  "scale": Parameter("choice", default="db", choices=("db", "linear", "power"), runtime_mutable=True),
                  "average": Parameter("float", default=0.0, minimum=0.0, maximum=0.99,
                                       description="weight of the previous spectrum (0: none)"),
                  "color": Parameter("string", default="")}
    parameters.pop("history")
    parameters["x_unit"] = Parameter("string", default="Hz")

    def clear(self) -> None:
        self.ring = Ring(self.parameters["size"])
        self.rate = 1.0
        self.avg: np.ndarray | None = None
        self.given: np.ndarray | None = None

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        v = inputs.get("value")
        a = samples(v)
        if a is None or a.size == 0:
            return
        a = a.reshape(len(a), -1)
        self.received += 1
        self.rate = sample_rate(v, self.parameters["sample_rate"])
        column = a[:, min(self.parameters["channel"], a.shape[1] - 1)]
        if self.parameters["input"] == "spectrum":
            self.given = column.copy()
        else:
            self.ring.append(column)

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        if p["input"] == "spectrum":
            return self._given(p, x, y)
        if not y["unit"]:
            y["unit"] = "dB" if p["scale"] == "db" else ""
        seg = self.ring.values()[:, 0]
        seg = seg[np.isfinite(seg)]
        if len(seg) < 8:
            return {"x": x, "y": y, "series": []}
        w = WINDOWS[p["window"]](len(seg))
        mag = np.abs(np.fft.rfft((seg - seg.mean()) * w)) * 2.0 / max(float(w.sum()), 1e-12)
        if self.avg is not None and len(self.avg) == len(mag) and p["average"] > 0:
            mag = p["average"] * self.avg + (1 - p["average"]) * mag
        self.avg = mag
        freq = np.fft.rfftfreq(len(seg), 1.0 / self.rate)
        peak = int(np.argmax(mag[1:]) + 1) if len(mag) > 1 else 0
        if p["scale"] == "db":
            out = 20 * np.log10(np.maximum(mag, 1e-12))
        else:
            out = mag ** 2 if p["scale"] == "power" else mag
        fx = freq
        if p["x_log"]:
            fx, out = freq[1:], out[1:]
        xd, yd, removed = decimate(fx, out, p["max_points"])
        self.note_decimated(removed)
        return {"x": x, "y": y, "series": [{"name": "spectrum", "color": p["color"] or colors(p, 1)[0],
                                            "mode": "line", "x": compact(xd), "y": compact(yd)}],
                "peak": {"x": finite(freq[peak]), "y": finite(mag[peak])}}

    def _given(self, p, x, y) -> dict:
        mag = self.given
        if mag is None or len(mag) < 2:
            return {"x": x, "y": y, "series": []}
        freq = np.linspace(0.0, self.rate / 2.0, len(mag))
        ok = np.isfinite(mag)
        peak = int(np.argmax(np.where(ok[1:], mag[1:], -np.inf)) + 1)
        fx, out = (freq[1:], mag[1:]) if p["x_log"] else (freq, mag)
        xd, yd, removed = decimate(fx, out, p["max_points"])
        self.note_decimated(removed)
        return {"x": x, "y": y, "series": [{"name": "spectrum", "color": p["color"] or colors(p, 1)[0],
                                            "mode": "line", "x": compact(xd), "y": compact(yd)}],
                "peak": {"x": finite(freq[peak]), "y": finite(mag[peak])}}


class Histogram(VizNode):
    """The distribution of the last ``history`` values in ``bins`` bins."""
    identifier = "quanta.visualization.histogram"
    display_name = "Histogram"
    kind = "bars"
    inputs = {"value": Input("core.any", "numbers or arrays")}
    parameters = {**plot_params(10000, x_label="value", y_label="count"),
                  "bins": Parameter("int", default=40, minimum=1, maximum=10000, runtime_mutable=True),
                  "range_min": Parameter("float", default=None, description="empty: data minimum"),
                  "range_max": Parameter("float", default=None, description="empty: data maximum"),
                  "density": Parameter("bool", default=False, description="normalize to a probability density"),
                  "cumulative": Parameter("bool", default=False),
                  "color": Parameter("string", default="")}
    parameters.pop("max_points")

    def clear(self) -> None:
        self.ring = Ring(self.parameters["history"])

    def take(self, inputs, ctx) -> None:
        if self.fresh(ctx, "value"):
            a = samples(inputs.get("value"))
            if a is not None and a.size:
                self.received += 1
                self.evicted += self.ring.append(a.ravel())

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        color = p["color"] or colors(p, 1)[0]
        v = self.ring.values()[:, 0]
        v = v[np.isfinite(v)]
        if not len(v):
            return {"x": x, "y": y, "edges": [], "counts": [], "color": color, "n": 0}
        lo = p["range_min"] if p["range_min"] is not None else float(v.min())
        hi = p["range_max"] if p["range_max"] is not None else float(v.max())
        if hi <= lo:
            hi = lo + 1.0
        counts, edges = np.histogram(v, bins=p["bins"], range=(lo, hi), density=p["density"])
        if p["cumulative"]:
            counts = np.cumsum(counts)
        return {"x": x, "y": y, "edges": compact(edges), "counts": compact(counts), "color": color,
                "n": int(len(v)), "mean": finite(v.mean()), "std": finite(v.std())}


# ---------------------------------------------------------------- images
class Heatmap(VizNode):
    """A matrix as colors. matrix mode shows the latest 2-D array; waterfall mode stacks each new
    1-D array (a spectrum, a sensor row) as a row, newest at the bottom, for ``history`` rows.
    Sent as a compressed PNG of at most ``max_size`` pixels per side."""
    identifier = "quanta.visualization.heatmap"
    display_name = "Heatmap"
    kind = "heatmap"
    inputs = {"value": Input("core.any", "a 2-D array, or 1-D arrays (rows) in waterfall mode")}
    parameters = {**common_params(200),
                  "mode": Parameter("choice", default="auto", choices=("auto", "matrix", "waterfall")),
                  "colormap": Parameter("choice", default="viridis", choices=("viridis", "magma", "gray", "coolwarm"),
                                        runtime_mutable=True),
                  "auto_scale": Parameter("bool", default=True, runtime_mutable=True),
                  "minimum": Parameter("float", default=None, runtime_mutable=True),
                  "maximum": Parameter("float", default=None, runtime_mutable=True),
                  "log": Parameter("bool", default=False, description="color by log10 of the value"),
                  "max_size": Parameter("int", default=256, minimum=8, maximum=2048),
                  "x_label": Parameter("string", default=""), "y_label": Parameter("string", default=""),
                  "unit": Parameter("string", default="")}

    def clear(self) -> None:
        self.matrix: np.ndarray | None = None
        self.rows: Ring | None = None

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        a = samples(inputs.get("value"))
        if a is None or a.size == 0:
            return
        self.received += 1
        mode = self.parameters["mode"]
        if mode == "matrix" or (mode == "auto" and a.ndim == 2 and min(a.shape) > 1):
            self.matrix = a.reshape(len(a), -1)
            return
        row = a.ravel()
        if self.rows is None or self.rows.channels != len(row):
            self.rows = Ring(self.parameters["history"], len(row))
        self.evicted += self.rows.append(row[None, :])

    def build(self) -> dict:
        p = self.parameters
        lut = colormap_lut(p["colormap"])
        base = {"x": axis(p["x_label"], None), "y": axis(p["y_label"], None), "unit": p["unit"],
                "colormap": [f"#{r:02x}{g:02x}{b:02x}" for r, g, b in lut[::17].tolist()], "log": p["log"],
                "waterfall": self.matrix is None}
        m = self.matrix
        if m is None and self.rows is not None and self.rows.n:
            m = self.rows.values()
        if m is None:
            return {**base, "image": None, "rows": 0, "cols": 0, "min": None, "max": None}
        rows, cols = m.shape
        small = shrink(m, p["max_size"], p["max_size"])
        self.note_decimated(int(m.size - small.size))
        with np.errstate(divide="ignore", invalid="ignore"):
            full = np.log10(np.where(m > 0, m, np.nan)) if p["log"] else m.astype(float)
            v = np.log10(np.where(small > 0, small, np.nan)) if p["log"] else small.astype(float)
        ok, fok = np.isfinite(v), np.isfinite(full)
        lo = float(full[fok].min()) if fok.any() else 0.0  # the range of the data, not of the preview
        hi = float(full[fok].max()) if fok.any() else 1.0
        if not p["auto_scale"]:
            fix = (lambda x: math.log10(x) if x and x > 0 else None) if p["log"] else (lambda x: x)
            lo = fix(p["minimum"]) if p["minimum"] is not None and fix(p["minimum"]) is not None else lo
            hi = fix(p["maximum"]) if p["maximum"] is not None and fix(p["maximum"]) is not None else hi
        span = hi - lo if hi > lo else 1.0
        idx = np.clip(np.nan_to_num((v - lo) / span * 255, nan=0.0), 0, 255).astype(np.uint8)
        alpha = np.where(ok, 255, 0).astype(np.uint8)[..., None]
        rgba = np.concatenate([lut[idx], alpha], axis=2)
        return {**base, "image": png_data_url(rgba), "rows": rows, "cols": cols,
                "min": finite(10 ** lo if p["log"] else lo), "max": finite(10 ** hi if p["log"] else hi)}


IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".bmp": "image/bmp", ".webp": "image/webp"}


class ImagePreview(VizNode):
    """The latest image: video frames, NumPy arrays (gray (h, w), RGB(A) (h, w, 3|4), uint8 or
    floats) or image files. Scaled down to ``max_width`` x ``max_height`` and sent as JPEG (with
    OpenCV) or PNG, only at the refresh rate, so a 60 fps camera costs ``refresh_hz`` encodes."""
    identifier = "quanta.visualization.image"
    display_name = "Image Preview"
    kind = "image"
    inputs = {"value": Input("core.any", "a video frame, an image array or an image file")}
    parameters = {**common_params(1),
                  "max_width": Parameter("int", default=480, minimum=16, maximum=4096),
                  "max_height": Parameter("int", default=360, minimum=16, maximum=4096),
                  "format": Parameter("choice", default="jpeg", choices=("jpeg", "png")),
                  "quality": Parameter("int", default=80, minimum=10, maximum=100),
                  "max_file_mb": Parameter("float", default=8.0, minimum=0.1, unit="MB")}
    parameters.pop("history")

    def clear(self) -> None:
        self.value: Any = None
        self.seq = 0

    def take(self, inputs, ctx) -> None:
        if self.fresh(ctx, "value"):
            self.value = inputs.get("value")
            self.received += 1
            self.seq += 1

    def _file(self, path: str, media: str | None) -> dict:
        p = self.parameters
        mime = media or IMAGE_TYPES.get(os.path.splitext(path)[1].lower(), "")
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            return {"src": None, "info": f"cannot read {os.path.basename(path)}: {exc.strerror}"}
        if not mime.startswith("image/") or mime == "image/svg+xml":
            return {"src": None, "info": f"{os.path.basename(path)} is not a supported image"}
        if size > p["max_file_mb"] * 1024 * 1024:
            return {"src": None, "info": f"{os.path.basename(path)} is larger than {p['max_file_mb']} MB"}
        with open(path, "rb") as f:
            data = f.read()
        return {"src": f"data:{mime};base64," + base64.b64encode(data).decode(), "info": os.path.basename(path),
                "frame": self.seq}

    def build(self) -> dict:
        p, v = self.parameters, self.value
        if v is None:
            return {"src": None, "info": "no image"}
        if isinstance(getattr(v, "path", None), str):
            return self._file(v.path, getattr(v, "media_type", None))
        img, color = getattr(v, "image", None), "array"
        if isinstance(img, np.ndarray):
            color = getattr(v, "color", "rgb")
            a = img[:, :, ::-1] if color == "bgr" and img.ndim == 3 else img
        elif isinstance(v, np.ndarray):
            a = v
        else:
            return {"src": None, "info": f"not an image: {type(v).__name__}"}
        if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] not in (1, 3, 4)) or not a.size:
            return {"src": None, "info": f"not an image: shape {a.shape}"}
        h, w = a.shape[:2]
        if a.dtype != np.uint8:
            f = a.astype(float)
            ok = np.isfinite(f)
            lo = float(f[ok].min()) if ok.any() else 0.0
            hi = float(f[ok].max()) if ok.any() else 1.0
            if 0.0 <= lo and hi <= 1.0:
                lo, hi = 0.0, 1.0
            a = np.clip(np.nan_to_num((f - lo) / ((hi - lo) or 1.0) * 255), 0, 255).astype(np.uint8)
        small = np.clip(shrink(a, p["max_width"], p["max_height"]), 0, 255).astype(np.uint8)
        if small.ndim == 3 and small.shape[2] == 1:
            small = small[:, :, 0]
        if small.size < a.size:
            self.note_decimated(int(a.size - small.size))
        fmt = p["format"] if small.ndim == 2 or small.shape[2] == 3 else "png"
        return {"src": encode_image(small, fmt, p["quality"]), "width": int(small.shape[1]),
                "height": int(small.shape[0]), "source_width": int(w), "source_height": int(h),
                "info": f"{w}x{h} {color}", "frame": self.seq}


# ---------------------------------------------------------------- table and candles
class Table(VizNode):
    """Rows of values: dicts (one row, keys are columns), lists of dicts (several rows), lists
    (one row) or single values. append keeps the last ``history`` rows; replace shows only the
    latest value's rows."""
    identifier = "quanta.visualization.table"
    display_name = "Table"
    kind = "table"
    inputs = {"value": ANY_IN}
    parameters = {**common_params(50),
                  "mode": Parameter("choice", default="append", choices=("append", "replace")),
                  "columns": Parameter("string", default="", description="comma separated (empty: all keys)"),
                  "order": Parameter("choice", default="newest_first", choices=("newest_first", "oldest_first"))}

    def clear(self) -> None:
        self.rows: deque[dict] = deque(maxlen=self.parameters["history"])

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        v = inputs.get("value")
        if isinstance(v, dict):
            new = [v]
        elif isinstance(v, (list, tuple)) and v and all(isinstance(r, dict) for r in v):
            new = list(v)
        elif isinstance(v, (list, tuple)) and v and all(isinstance(r, (list, tuple)) for r in v):
            new = [{str(i): c for i, c in enumerate(r)} for r in v]
        elif isinstance(v, (list, tuple)):
            new = [{str(i): c for i, c in enumerate(v)}]
        else:
            new = [{"value": v}]
        self.received += 1
        if self.parameters["mode"] == "replace":
            self.rows.clear()
        self.evicted += max(0, len(self.rows) + len(new) - (self.rows.maxlen or 0))
        self.rows.extend({str(k): x for k, x in r.items()} for r in new)

    def build(self) -> dict:
        p = self.parameters
        cols = [c.strip() for c in p["columns"].split(",") if c.strip()]
        if not cols:
            seen: dict[str, None] = {}
            for r in self.rows:
                for k in r:
                    seen.setdefault(k, None)
            cols = list(seen)
        rows = list(self.rows)
        if p["order"] == "newest_first":
            rows.reverse()
        return {"columns": cols, "rows": [[_cell(r.get(c)) for c in cols] for r in rows], "total": self.received}


class CandlestickPlot(VizNode):
    """Open, high, low and close per period: numbers are aggregated into candles of ``period``
    values (by count) or ``period`` seconds of value time (by time); dicts with open, high, low
    and close (optional time, volume) are candles already. A generic plot of ranges over time."""
    identifier = "quanta.visualization.candles"
    display_name = "Candlestick Plot"
    kind = "candles"
    inputs = {"value": Input("core.any", "numbers, or dicts with open, high, low, close")}
    parameters = {**plot_params(100, x_label="time"),
                  "period": Parameter("float", default=10.0, minimum=1e-9,
                                      description="values (by count) or seconds (by time) per candle"),
                  "by": Parameter("choice", default="count", choices=("count", "time")),
                  "up_color": Parameter("string", default="#27ae60"),
                  "down_color": Parameter("string", default="#eb5757")}
    parameters.pop("max_points")

    def clear(self) -> None:
        self.candles: deque[list] = deque(maxlen=self.parameters["history"])
        self.current: list | None = None  # [start, open, high, low, close, volume, key]
        self.n = 0

    def _push(self, row: list) -> None:
        if len(self.candles) == self.candles.maxlen:
            self.evicted += 1
        self.candles.append(row)

    def take(self, inputs, ctx) -> None:
        if not self.fresh(ctx, "value"):
            return
        v = inputs.get("value")
        self.received += 1
        if isinstance(v, dict) and all(k in v for k in ("open", "high", "low", "close")):
            if self.current is not None:
                self._push(self.current[:6])
                self.current = None
            t = finite(v.get("time"))
            self._push([t if t is not None else _when(ctx, "value")]
                       + [finite(v[k]) for k in ("open", "high", "low", "close")] + [finite(v.get("volume")) or 0.0])
            return
        a = samples(v)
        if a is None:
            return
        p = self.parameters
        t = _when(ctx, "value")
        for x in a.ravel().tolist():
            if not math.isfinite(x):
                continue
            key = math.floor(t / p["period"]) if p["by"] == "time" else self.n // max(1, int(p["period"]))
            self.n += 1
            if self.current is not None and self.current[6] != key:
                self._push(self.current[:6])
                self.current = None
            if self.current is None:
                start = key * p["period"] if p["by"] == "time" else float(key)
                self.current = [start, x, x, x, x, 0.0, key]
            c = self.current
            c[2], c[3], c[4], c[5] = max(c[2], x), min(c[3], x), x, c[5] + 1

    def build(self) -> dict:
        p = self.parameters
        x, y = _axes(p)
        if p["by"] == "time":
            x["time"], x["unit"] = True, x["unit"] or "s"
        rows = list(self.candles) + ([self.current[:6]] if self.current is not None else [])
        return {"x": x, "y": y, "candles": [[_cell(c) for c in r] for r in rows],
                "up_color": p["up_color"], "down_color": p["down_color"], "open": self.current is not None}


VISUALIZATION_NODES = (NumericDisplay, TextDisplay, BooleanIndicator, Gauge, LinePlot, MultiChannelPlot,
                       Oscilloscope, XYPlot, ScatterPlot, SpectrumPlot, Histogram, Heatmap, ImagePreview, Table,
                       CandlestickPlot)
