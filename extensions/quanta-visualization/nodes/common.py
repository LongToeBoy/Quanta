"""Shared helpers of the visualization nodes: value coercion, bounded history, downsampling,
JSON-safe numbers, image encoding and the parameters every plot shares.

A display spec is a plain dict sent through ``ctx.show(kind, spec, rate=refresh_hz)``; the
frontend picks a renderer by ``kind`` (see docs/VISUALIZATION.md for every kind and field)."""
from __future__ import annotations

import base64
import math
import struct
import zlib
from collections import deque
from typing import Any

import numpy as np

from quanta.sdk import EventInput, Node, Parameter

PALETTE = ("#4ea1ff", "#f2994a", "#27ae60", "#eb5757", "#bb6bd9", "#56ccf2", "#f2c94c", "#9b9b9b")

# Colormaps as a few anchor colors, interpolated to 256 entries.
COLORMAPS = {
    "viridis": ("#440154", "#3b528b", "#21918c", "#5ec962", "#fde725"),
    "magma": ("#000004", "#51127c", "#b73779", "#fc8961", "#fcfdbf"),
    "gray": ("#000000", "#ffffff"),
    "coolwarm": ("#3b4cc0", "#dddddd", "#b40426"),
}


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def colormap_lut(name: str) -> np.ndarray:
    anchors = np.array([_hex(c) for c in COLORMAPS.get(name, COLORMAPS["viridis"])], dtype=float)
    pos = np.linspace(0, 1, len(anchors))
    t = np.linspace(0, 1, 256)
    return np.stack([np.interp(t, pos, anchors[:, i]) for i in range(3)], axis=1).astype(np.uint8)


def finite(v: Any) -> float | None:
    """A JSON-safe float: NaN and infinities become None (JSON has no NaN)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def compact(a: Any, digits: int = 6) -> list:
    """Numbers as a JSON-safe list with ``digits`` significant digits (smaller messages)."""
    out = []
    for v in np.asarray(a, dtype=float).ravel().tolist():
        out.append(float(f"{v:.{digits}g}") if math.isfinite(v) else None)
    return out


def scalar(v: Any) -> float | None:
    """The last number in ``v`` (a number, a bool, an array, an audio block...)."""
    a = samples(v)
    if a is None or a.size == 0:
        return None
    return finite(a.reshape(len(a), -1)[-1, 0])


def samples(v: Any) -> np.ndarray | None:
    """``v`` as a float array of shape (n,) or (n, channels). Audio blocks give their samples;
    numbers give one sample; complex values give their magnitude. None when ``v`` holds no
    numbers."""
    if v is None:
        return None
    s = getattr(v, "samples", None)  # an audio block, without importing quanta-audio
    if isinstance(s, np.ndarray):
        v = s
    if isinstance(v, (bool, int, float, np.number, np.bool_)):
        return np.array([float(v)])
    try:
        a = np.asarray(v)
        a = np.abs(a).astype(float) if np.iscomplexobj(a) else a.astype(float)
    except (TypeError, ValueError):
        return None
    if a.ndim == 0:
        a = a.reshape(1)
    if a.ndim > 2:
        a = a.reshape(a.shape[0], -1)
    return a


def sample_rate(v: Any, configured: float) -> float:
    if configured and configured > 0:
        return float(configured)
    r = getattr(v, "sample_rate", None)
    return float(r) if r else 1.0


def decimate(x: np.ndarray, y: np.ndarray, max_points: int) -> tuple[np.ndarray, np.ndarray, int]:
    """Min/max downsampling to at most ``max_points`` points: each bucket keeps its smallest
    and largest value, so peaks stay visible. Returns (x, y, points removed)."""
    n = len(y)
    if n <= max_points or max_points < 4:
        return x, y, 0
    buckets = max_points // 2
    edges = np.linspace(0, n, buckets + 1).astype(int)
    starts = edges[:-1]
    clean = np.where(np.isfinite(y), y, np.nan)
    with np.errstate(invalid="ignore"):
        lo = np.fmin.reduceat(clean, starts)
        hi = np.fmax.reduceat(clean, starts)
    xs = np.empty(buckets * 2)
    ys = np.empty(buckets * 2)
    xs[0::2], xs[1::2] = x[starts], x[edges[1:] - 1]
    ys[0::2], ys[1::2] = lo, hi
    return xs, ys, n - len(ys)


class Ring:
    """Bounded numeric history: appends are O(len(new)); the oldest values are evicted."""

    def __init__(self, capacity: int, channels: int = 1) -> None:
        self.capacity = max(1, int(capacity))
        self.buf = np.full((self.capacity, channels), np.nan)
        self.n = 0  # values stored
        self.total = 0  # values ever appended
        self.end = 0

    @property
    def channels(self) -> int:
        return self.buf.shape[1]

    def append(self, a: np.ndarray) -> int:
        """Append rows of ``a`` ((n,) or (n, channels)); returns how many old values were evicted."""
        a = a.reshape(len(a), -1)
        if a.shape[1] != self.channels:
            if self.n == 0:
                self.buf = np.full((self.capacity, a.shape[1]), np.nan)
            else:
                fixed = np.full((len(a), self.channels), np.nan)
                k = min(a.shape[1], self.channels)
                fixed[:, :k] = a[:, :k]
                a = fixed
        m = len(a)
        self.total += m
        if m >= self.capacity:
            evicted = self.n + m - self.capacity
            self.buf[:] = a[-self.capacity:]
            self.end, self.n = 0, self.capacity
            return evicted
        first = min(m, self.capacity - self.end)
        self.buf[self.end:self.end + first] = a[:first]
        self.buf[:m - first] = a[first:]
        self.end = (self.end + m) % self.capacity
        evicted = max(0, self.n + m - self.capacity)
        self.n = min(self.capacity, self.n + m)
        return evicted

    def values(self, last: int | None = None) -> np.ndarray:
        """The stored rows, oldest first (the last ``last`` of them)."""
        k = self.n if last is None else min(self.n, last)
        idx = (np.arange(self.end - k, self.end)) % self.capacity
        return self.buf[idx]

    def clear(self) -> None:
        self.buf[:] = np.nan
        self.n = self.end = self.total = 0


def png_data_url(img: np.ndarray) -> str:
    """Encode a uint8 (h, w), (h, w, 3) or (h, w, 4) array as a PNG data URL (stdlib only)."""
    a = np.ascontiguousarray(img, dtype=np.uint8)
    if a.ndim == 2:
        color, a = 0, a[:, :, None]
    else:
        color = {1: 0, 3: 2, 4: 6}[a.shape[2]]
    h, w, _ = a.shape
    raw = b"".join(b"\x00" + a[r].tobytes() for r in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, color, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def encode_image(img: np.ndarray, fmt: str = "jpeg", quality: int = 80) -> str:
    """JPEG through OpenCV when it is installed (RGB input), otherwise PNG."""
    if fmt == "jpeg":
        try:
            import cv2  # optional
            bgr = img[:, :, ::-1] if img.ndim == 3 and img.shape[2] == 3 else img
            ok, buf = cv2.imencode(".jpg", np.ascontiguousarray(bgr), [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
            if ok:
                return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()
        except ImportError:
            pass
    return png_data_url(img)


def shrink(a: np.ndarray, max_w: int, max_h: int) -> np.ndarray:
    """Downscale by an integer factor (block mean for numbers) to fit max_w x max_h."""
    h, w = a.shape[:2]
    f = max(1, math.ceil(w / max(1, max_w)), math.ceil(h / max(1, max_h)))
    if f == 1:
        return a
    h2, w2 = h // f, w // f
    if h2 == 0 or w2 == 0:
        return a[::f, ::f]
    cut = a[:h2 * f, :w2 * f].astype(float)
    shape = (h2, f, w2, f) + cut.shape[2:]
    with np.errstate(invalid="ignore"):
        return np.nanmean(cut.reshape(shape), axis=(1, 3))


def axis(label: str, unit: str | None, log: bool = False, lo: float | None = None, hi: float | None = None,
         auto: bool = True) -> dict:
    return {"label": label or "", "unit": unit or "", "log": bool(log),
            "min": None if auto else finite(lo), "max": None if auto else finite(hi)}


def colors(p: dict, n: int) -> list[str]:
    given = [c.strip() for c in str(p.get("colors") or "").split(",") if c.strip()]
    return [given[i] if i < len(given) else PALETTE[i % len(PALETTE)] for i in range(n)]


def names(p: dict, default: list[str]) -> list[str]:
    given = [c.strip() for c in str(p.get("channel_names") or "").split(",") if c.strip()]
    return [given[i] if i < len(given) else d for i, d in enumerate(default)]


def common_params(history: int = 1000) -> dict[str, Parameter]:
    return {
        "title": Parameter("string", default="", description="shown above the display (default: node title)"),
        "refresh_hz": Parameter("float", default=10.0, minimum=0.1, maximum=60.0, unit="Hz", runtime_mutable=True,
                                description="display updates per second, independent of the data rate"),
        "history": Parameter("int", default=history, minimum=1, maximum=10_000_000,
                             description="values kept for the display (older ones are evicted)"),
    }


def plot_params(history: int = 1000, *, x_label: str = "", y_label: str = "") -> dict[str, Parameter]:
    p = common_params(history)
    p.update({
        "max_points": Parameter("int", default=1000, minimum=10, maximum=100_000,
                                description="points sent per series; more are min/max downsampled"),
        "x_label": Parameter("string", default=x_label), "y_label": Parameter("string", default=y_label),
        "x_unit": Parameter("string", default=""), "unit": Parameter("string", default="", description="y unit"),
        "auto_scale": Parameter("bool", default=True, runtime_mutable=True,
                                description="fit the axes to the data (off: use the ranges below)"),
        "x_min": Parameter("float", default=None, runtime_mutable=True),
        "x_max": Parameter("float", default=None, runtime_mutable=True),
        "y_min": Parameter("float", default=None, runtime_mutable=True),
        "y_max": Parameter("float", default=None, runtime_mutable=True),
        "x_log": Parameter("bool", default=False, runtime_mutable=True),
        "y_log": Parameter("bool", default=False, runtime_mutable=True),
        "colors": Parameter("string", default="", description="comma separated CSS colors, one per series"),
    })
    return p


class VizNode(Node):
    """Base of the display sinks. ``process`` only stores data (O(new values), no rendering);
    ``build`` makes the spec and runs only when a display is actually sent, at ``refresh_hz``."""
    category = "Visualization"
    kind = "text"
    stateful = True
    run_in_thread = False
    auto = "any_new"
    event_inputs = {"clear": EventInput("forget the history")}

    def reset(self) -> None:
        self.received = 0
        self.evicted = 0
        self.decimated = 0
        self.clear()

    def clear(self) -> None:  # override: drop the stored history
        pass

    def take(self, inputs: dict, ctx) -> None:  # override: store new values
        raise NotImplementedError

    def build(self) -> dict:  # override: the display spec
        raise NotImplementedError

    def note_decimated(self, n: int) -> None:
        self.decimated += n
        self.frame_decimated += n

    def fresh(self, ctx, port: str) -> bool:
        return ctx.cause != "event" and ctx.meta(port) is not None

    def process(self, inputs, ctx):
        if ctx.event is not None and ctx.event.port == "clear":
            self.clear()
        else:
            before = self.evicted
            self.take(inputs, ctx)
            if self.evicted > before:
                ctx.count("history_evicted", self.evicted - before)
        self.show(ctx)
        return {}

    def show(self, ctx) -> None:
        def spec() -> dict:
            d0 = self.decimated
            self.frame_decimated = 0
            s = self.build()
            if self.decimated > d0:
                ctx.count("display_decimated", self.decimated - d0)
            s.setdefault("title", self.parameters.get("title") or "")
            s["stats"] = {"received": self.received, "evicted": self.evicted, "decimated": self.frame_decimated}
            return s
        ctx.show(self.kind, spec, rate=self.parameters.get("refresh_hz") or 10.0)
