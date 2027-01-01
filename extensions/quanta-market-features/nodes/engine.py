"""Feature engine: candle frames, instrument segments and the causal features themselves.

Every feature is defined once and runs in two ways that are equivalent by construction:
* windowed features (finite lookback) implement ``compute`` on one segment of rows; streaming applies the same
  ``compute`` to the last ``lookback`` rows of an instrument;
* recursive features (EMA, EW volatility) implement ``init`` and ``step``; the batch run is a loop over ``step``.
A *segment* is a run of consecutive candles of one instrument; features never read across segments, so state and
warm-up restart at every instrument change and, by policy, after a gap or at a session boundary.
All arithmetic is float64; results are stored as float32 by the feature series."""
from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
from numpy.lib.stride_tricks import sliding_window_view

from quanta.sdk import NodeError

NS = {"ns": 1, "us": 1000, "ms": 10**6, "s": 10**9, "m": 60 * 10**9, "h": 3600 * 10**9, "d": 86400 * 10**9}
FIELDS = ("open", "high", "low", "close", "volume", "log_return", "simple_return")
NAN = float("nan")


def parse_interval(text) -> int | None:
    t = str(text or "").strip()
    if not t:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(ns|us|ms|s|m|min|h|d)", t.lower())
    if not m:
        raise NodeError(f"'{text}' is not a duration like 30s, 1m, 5m, 1h or 1d")
    unit = "m" if m.group(2) == "min" else m.group(2)
    v = int(round(float(m.group(1)) * NS[unit]))
    if v <= 0:
        raise NodeError("a duration must be positive")
    return v


@dataclass
class Frame:
    """The columns of a candle batch as float64 / int64 arrays (zero-copy where the Arrow layout allows)."""
    ts: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    inst: np.ndarray
    keys: list[str]
    interval_ns: int | None

    @property
    def n(self) -> int:
        return len(self.ts)

    def cols(self, idx=None) -> dict:
        g = (lambda a: a) if idx is None else (lambda a: a[idx])
        return {"ts": g(self.ts), "open": g(self.open), "high": g(self.high), "low": g(self.low), "close": g(self.close),
                "volume": g(self.volume)}


def _f64(col: pa.ChunkedArray) -> np.ndarray:
    a = col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col
    if a.type != pa.float64():
        a = a.cast(pa.float64())
    if a.null_count:
        a = a.fill_null(float("nan"))
    return a.to_numpy(zero_copy_only=False)


def read_frame(t: pa.Table, interval: str = "") -> Frame:
    if not isinstance(t, pa.Table) or any(c not in t.schema.names for c in ("timestamp", "symbol", "open", "high", "low", "close", "volume")):
        raise NodeError("expected a candle batch (timestamp, symbol, open, high, low, close, volume)")
    ts = t.column("timestamp").cast(pa.timestamp("ns", "UTC")).cast(pa.int64()) if t.column("timestamp").type.unit != "ns" \
        else t.column("timestamp").cast(pa.int64())
    ts = ts.combine_chunks()
    if ts.null_count:
        raise NodeError("the batch has null timestamps; run Candle Validator and remove them explicitly")
    names = t.schema.names
    key = t.column("symbol")
    if "instrument_id" in names:
        key = pc.coalesce(t.column("instrument_id").cast(pa.string()), key)
    enc = key.combine_chunks().dictionary_encode() if isinstance(key, pa.ChunkedArray) else key.dictionary_encode()
    # codes by first appearance (dictionary_encode already assigns them in that order)
    inst = enc.indices.fill_null(-1).to_numpy(zero_copy_only=False).astype(np.int32, copy=False)
    keys = [str(k) for k in enc.dictionary.to_pylist()]
    iv = parse_interval(interval)
    if iv is None and "interval" in names:
        vals = {v for v in pc.unique(t.column("interval")).to_pylist() if v}
        if len(vals) == 1:
            iv = parse_interval(next(iter(vals)))
    return Frame(ts.to_numpy(zero_copy_only=False), _f64(t.column("open")), _f64(t.column("high")), _f64(t.column("low")),
                 _f64(t.column("close")), _f64(t.column("volume")), inst, keys, iv)


def infer_interval(ts_sorted: np.ndarray, inst: np.ndarray) -> int | None:
    """The most common positive step between consecutive candles of the same instrument."""
    if len(ts_sorted) < 2:
        return None
    same = inst[1:] == inst[:-1]
    d = np.diff(ts_sorted)[same]
    d = d[d > 0]
    if not len(d):
        return None
    u, c = np.unique(d, return_counts=True)
    return int(u[np.argmax(c)])


@lru_cache(maxsize=16)
def _zone(name: str):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        raise NodeError(f"unknown time zone '{name}'") from None


def local_parts(ts: np.ndarray, tz: str) -> dict[str, np.ndarray]:
    """Local calendar parts of UTC nanosecond timestamps: day (ordinal), minute (of day, fractional), weekday (Mon=0),
    dom, doy, month. The UTC offset is evaluated once per 15-minute bucket, where zone changes happen."""
    if tz.upper() in ("UTC", "Z", ""):
        off = np.zeros(len(ts), np.int64)
    else:
        z = _zone(tz)
        bucket = ts // (900 * 10**9)
        ub, inv = np.unique(bucket, return_inverse=True)
        offs = np.array([int(datetime.fromtimestamp(int(b) * 900, z).utcoffset().total_seconds()) for b in ub], np.int64)
        off = offs[inv] * 10**9
    loc = ts + off
    days = loc // (86400 * 10**9)
    dt = days.astype("datetime64[D]")
    month = dt.astype("datetime64[M]")
    return {"day": days, "minute": (loc - days * 86400 * 10**9) / 6e10, "weekday": (days + 3) % 7,
            "dom": (dt - month.astype("datetime64[D]")).astype(np.int64) + 1,
            "doy": (dt - dt.astype("datetime64[Y]").astype("datetime64[D]")).astype(np.int64) + 1,
            "month": month.astype(np.int64) % 12 + 1}


def segments(fr: Frame, *, gap_ns: int | None, session_tz: str | None = None) -> list[np.ndarray]:
    """Row-index arrays (time ordered) of the runs of consecutive candles of one instrument. A run ends at an
    instrument change, after a gap longer than ``gap_ns`` (None: never), and (``session_tz`` set) at a local date change."""
    n = fr.n
    if n == 0:
        return []
    order = np.lexsort((fr.ts, fr.inst))
    ts, inst = fr.ts[order], fr.inst[order]
    same = inst[1:] == inst[:-1]
    dd = np.diff(ts)
    bad = same & (dd <= 0)
    if bad.any():
        i = int(np.nonzero(bad)[0][0])
        raise NodeError(f"instrument '{fr.keys[int(inst[i])]}' has duplicate or out-of-order timestamps (first at "
                        f"{datetime.fromtimestamp(ts[i + 1] / 1e9, timezone.utc).isoformat()}); run Duplicate Detector / Candle Sort first")
    brk = ~same
    if gap_ns is not None:
        brk |= dd > gap_ns
    if session_tz:
        day = local_parts(ts, session_tz)["day"]
        brk |= day[1:] != day[:-1]
    cuts = np.nonzero(brk)[0] + 1
    return np.split(order, cuts)


# ---------------------------------------------------------------- series helpers
def field_array(c: dict, field: str) -> np.ndarray:
    if field in ("open", "high", "low", "close", "volume"):
        return c[field]
    x = c["close"]
    out = np.full(len(x), np.nan)
    if len(x) > 1:
        with np.errstate(all="ignore"):
            ok = (x[1:] > 0) & (x[:-1] > 0)
            r = np.log(x[1:] / x[:-1]) if field == "log_return" else x[1:] / x[:-1] - 1.0
        out[1:] = np.where(ok, r, np.nan)
    return out


def field_step(field: str, row: dict, prev_close: float | None) -> float:
    if field in ("open", "high", "low", "close", "volume"):
        return row[field]
    c = row["close"]
    if prev_close is None or not (c > 0 and prev_close > 0):
        return NAN
    return math.log(c / prev_close) if field == "log_return" else c / prev_close - 1.0


def _win(x: np.ndarray, w: int) -> np.ndarray | None:
    return sliding_window_view(x, w) if len(x) >= w else None


def _safe_log(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(all="ignore"):
        return np.where((a > 0) & (b > 0), np.log(a / b), np.nan)


# ---------------------------------------------------------------- features
class Feature:
    """Base class. Subclasses set ``names``, ``lookback`` (int: windowed, None: recursive) and implement compute or init/step."""
    names: tuple[str, ...] = ()
    lookback: int | None = 1
    warmup = 0           # rows of a segment before the first valid output (documented; the masks are authoritative)
    fields_used: tuple[str, ...] = ()

    def __init__(self, **cfg):
        self.cfg = cfg

    @property
    def k(self) -> int:
        return len(self.names)

    # windowed
    def compute(self, c: dict) -> tuple[np.ndarray, np.ndarray]:
        if self.lookback is not None:
            raise NotImplementedError
        st = self.init()
        n = len(c["ts"])
        vals, ok = np.full((n, self.k), np.nan), np.zeros((n, self.k), bool)
        keys = ("ts", "open", "high", "low", "close", "volume")
        for i in range(n):
            v, o = self.step(st, {k: float(c[k][i]) for k in keys})
            vals[i], ok[i] = v, o
        return vals, ok

    # recursive
    def init(self):
        return None

    def step(self, st, row):
        raise NotImplementedError


def _finish(vals: np.ndarray, ok: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ok = ok & np.isfinite(vals)
    return np.where(ok, vals, np.nan), ok


class Return(Feature):
    def __init__(self, kind="log", lag=1, field="close", name=""):
        super().__init__(kind=kind, lag=lag, field=field)
        self.kind, self.lag, self.field = kind, lag, field
        self.names = (name or f"{kind}_return" + (f"_{lag}" if lag != 1 else ""),)
        self.lookback, self.warmup = lag + 1, lag

    def compute(self, c):
        x = c[self.field]
        n = len(x)
        out = np.full((n, 1), np.nan)
        if n > self.lag:
            a, b = x[self.lag:], x[:-self.lag]
            with np.errstate(all="ignore"):
                r = np.where((a > 0) & (b > 0), np.log(a / b) if self.kind == "log" else a / b - 1.0, np.nan)
            out[self.lag:, 0] = r
        return _finish(out, np.ones_like(out, bool))


class OhlcLogReturns(Feature):
    def __init__(self, prefix=""):
        super().__init__(prefix=prefix)
        p = prefix
        self.names = (f"{p}open_logret", f"{p}high_logret", f"{p}low_logret", f"{p}close_logret")
        self.lookback, self.warmup = 2, 1

    def compute(self, c):
        n = len(c["close"])
        out = np.full((n, 4), np.nan)
        if n > 1:
            prev = c["close"][:-1]
            for j, f in enumerate(("open", "high", "low", "close")):
                out[1:, j] = _safe_log(c[f][1:], prev)
        return _finish(out, np.ones_like(out, bool))


def _ew_alpha(alpha, halflife, span) -> float:
    if not (alpha or halflife or span):
        raise NodeError("set one of alpha, halflife or span (precedence when several are set: alpha, then halflife, then span)")
    if alpha:
        a = float(alpha)
    elif halflife:
        a = 1.0 - math.exp(math.log(0.5) / float(halflife))
    else:
        a = 2.0 / (float(span) + 1.0)
    if not 0 < a <= 1:
        raise NodeError(f"the smoothing factor {a:g} is not in (0, 1]")
    return a


class EwVolatility(Feature):
    """sigma^2_t = (1 - a) sigma^2_{t-1} + a r_t^2, r_t the log return of the close; seeded with r_1^2."""
    lookback = None

    def __init__(self, alpha=0.0, halflife=0.0, span=30.0, min_periods=20, name=""):
        super().__init__(alpha=alpha, halflife=halflife, span=span, min_periods=min_periods)
        self.a, self.minp = _ew_alpha(alpha, halflife, span), max(1, int(min_periods))
        self.names = (name or "ew_volatility",)
        self.warmup = self.minp

    def init(self):
        return {"prev": None, "var": 0.0, "n": 0}

    def step(self, st, row):
        c = row["close"]
        if not (c > 0 and math.isfinite(c)):
            st["prev"] = None  # a bad price breaks the chain: the next return has no valid base
            return np.array([NAN]), np.array([False])
        r = None if st["prev"] is None else math.log(c / st["prev"])
        st["prev"] = c
        if r is None:
            return np.array([NAN]), np.array([False])
        st["var"] = r * r if st["n"] == 0 else (1 - self.a) * st["var"] + self.a * r * r
        st["n"] += 1
        ok = st["n"] >= self.minp
        return np.array([math.sqrt(st["var"]) if ok else NAN]), np.array([ok])


class VolNormalization(EwVolatility):
    """z_t = r_t / max(sigma_{t-1}, eps): sigma_{t-1} is the volatility BEFORE r_t is observed."""

    def __init__(self, alpha=0.0, halflife=0.0, span=30.0, min_periods=20, epsilon=1e-8, name=""):
        super().__init__(alpha, halflife, span, min_periods)
        self.cfg["epsilon"] = epsilon
        self.eps = float(epsilon)
        self.names = (name or "vol_normalized_return",)
        self.warmup = self.minp + 1

    def step(self, st, row):
        c = row["close"]
        if not (c > 0 and math.isfinite(c)):
            st["prev"] = None
            return np.array([NAN]), np.array([False])
        r = None if st["prev"] is None else math.log(c / st["prev"])
        st["prev"] = c
        if r is None:
            return np.array([NAN]), np.array([False])
        sigma_before = math.sqrt(st["var"]) if st["n"] >= self.minp else None
        st["var"] = r * r if st["n"] == 0 else (1 - self.a) * st["var"] + self.a * r * r
        st["n"] += 1
        if sigma_before is None:
            return np.array([NAN]), np.array([False])
        return np.array([r / max(sigma_before, self.eps)]), np.array([True])


class RelativeVolume(Feature):
    """V_t / mean(V_{t-w}..V_{t-1}) (the current candle is not in its own denominator). Log form:
    ln((V_t + s) / (mean + s)) with a smoothing s, so zero volume stays finite."""

    def __init__(self, window=20, log=False, smoothing=1.0, epsilon=1e-12, name=""):
        super().__init__(window=window, log=log, smoothing=smoothing, epsilon=epsilon)
        self.w, self.log, self.s, self.eps = int(window), log, float(smoothing), float(epsilon)
        self.names = (name or (f"log_relative_volume_{self.w}" if log else f"relative_volume_{self.w}"),)
        self.lookback, self.warmup = self.w + 1, self.w

    def compute(self, c):
        v = c["volume"]
        n = len(v)
        out = np.full((n, 1), np.nan)
        win = _win(v, self.w + 1)
        if win is not None:
            m = win[:, :-1].mean(axis=1)
            cur = win[:, -1]
            with np.errstate(all="ignore"):
                r = np.log((cur + self.s) / (m + self.s)) if self.log else cur / np.maximum(m, self.eps)
            out[self.w:, 0] = np.where((cur >= 0) & (m >= 0), r, np.nan)
        return _finish(out, np.ones_like(out, bool))


class Sma(Feature):
    def __init__(self, window=20, field="close", name=""):
        super().__init__(window=window, field=field)
        self.w, self.field = int(window), field
        self.names = (name or f"sma_{self.w}" + ("" if field == "close" else f"_{field}"),)
        self.lookback = self.w + (0 if field in ("open", "high", "low", "close", "volume") else 1)
        self.warmup = self.lookback - 1

    def compute(self, c):
        x = field_array(c, self.field)
        out = np.full((len(x), 1), np.nan)
        win = _win(x, self.w)
        if win is not None:
            out[self.w - 1:, 0] = win.mean(axis=1)
        return _finish(out, np.ones_like(out, bool))


class RollingVariance(Feature):
    def __init__(self, window=20, field="log_return", ddof=1, std=False, name=""):
        super().__init__(window=window, field=field, ddof=ddof, std=std)
        self.w, self.field, self.ddof, self.std = int(window), field, int(ddof), std
        if self.w <= self.ddof:
            raise NodeError("window must be larger than ddof")
        self.names = (name or f"rolling_{'std' if std else 'var'}_{self.w}_{field}",)
        self.lookback = self.w + (0 if field in ("open", "high", "low", "close", "volume") else 1)
        self.warmup = self.lookback - 1

    def compute(self, c):
        x = field_array(c, self.field)
        out = np.full((len(x), 1), np.nan)
        win = _win(x, self.w)
        if win is not None:
            v = win.var(axis=1, ddof=self.ddof)
            out[self.w - 1:, 0] = np.sqrt(v) if self.std else v
        return _finish(out, np.ones_like(out, bool))


class Ema(Feature):
    """EMA_t = a x_t + (1 - a) EMA_{t-1}, seeded with x_1; valid from ``min_periods`` observations."""
    lookback = None

    def __init__(self, span=20.0, alpha=0.0, halflife=0.0, field="close", min_periods=0, name=""):
        super().__init__(span=span, alpha=alpha, halflife=halflife, field=field, min_periods=min_periods)
        if alpha or halflife:
            span = 0
        self.a = _ew_alpha(alpha, halflife, span)
        self.field = field
        self.minp = int(min_periods) or (int(span) if span else 1)
        self.names = (name or (f"ema_{int(span)}" if span else "ema") + ("" if field == "close" else f"_{field}"),)
        self.warmup = self.minp - 1 + (0 if field in ("open", "high", "low", "close", "volume") else 1)

    def init(self):
        return {"prev": None, "ema": None, "n": 0}

    def step(self, st, row):
        x = field_step(self.field, row, st["prev"])
        st["prev"] = row["close"] if row["close"] > 0 else None
        if not math.isfinite(x):
            return np.array([NAN]), np.array([False])
        st["ema"] = x if st["ema"] is None else self.a * x + (1 - self.a) * st["ema"]
        st["n"] += 1
        ok = st["n"] >= self.minp
        return np.array([st["ema"] if ok else NAN]), np.array([ok])


class MaDistance(Feature):
    """ln(C_t / MA_t): the close relative to its moving average (SMA includes the current candle)."""

    def __init__(self, window=20, ma="sma", name=""):
        super().__init__(window=window, ma=ma)
        self.ma, self.w = ma, int(window)
        self.names = (name or f"{ma}_distance_{self.w}",)
        self._inner = Sma(self.w) if ma == "sma" else Ema(span=self.w)
        self.lookback = self._inner.lookback
        self.warmup = self._inner.warmup

    def compute(self, c):
        if self.lookback is None:
            return super().compute(c)
        m, ok = self._inner.compute(c)
        d = _safe_log(c["close"], m[:, 0])[:, None]
        return _finish(d, ok)

    def init(self):
        return self._inner.init()

    def step(self, st, row):
        m, ok = self._inner.step(st, row)
        if not ok[0] or not (row["close"] > 0 and m[0] > 0):
            return np.array([NAN]), np.array([False])
        return np.array([math.log(row["close"] / m[0])]), np.array([True])


class CandleShape(Feature):
    """body, range, upper_wick, lower_wick. ``log``: ln(C/O), ln(H/L), ln(H/max(O,C)), ln(min(O,C)/L). ``fraction``:
    (C-O)/(H-L) in [-1, 1], and the other three as fractions of H-L (range stays ln(H/L))."""

    def __init__(self, part="body", mode="log", name=""):
        super().__init__(part=part, mode=mode)
        self.part, self.mode = part, mode
        self.names = (name or f"candle_{part}" + ("" if mode == "log" else "_fraction"),)
        self.lookback, self.warmup = 1, 0

    def compute(self, c):
        o, h, l, cl = c["open"], c["high"], c["low"], c["close"]
        valid = (o > 0) & (h > 0) & (l > 0) & (cl > 0) & (h >= l) & (np.maximum(o, cl) <= h) & (np.minimum(o, cl) >= l)
        with np.errstate(all="ignore"):
            if self.part == "range":
                v = np.log(h / l)
            elif self.mode == "log":
                v = {"body": np.log(cl / o), "upper_wick": np.log(h / np.maximum(o, cl)),
                     "lower_wick": np.log(np.minimum(o, cl) / l)}[self.part]
            else:
                rng = h - l
                v = {"body": (cl - o) / rng, "upper_wick": (h - np.maximum(o, cl)) / rng,
                     "lower_wick": (np.minimum(o, cl) - l) / rng}[self.part]
                valid &= rng > 0
        return _finish(v[:, None], valid[:, None])


CYCLES = {"minute_of_day": ("minute", 1440.0), "hour_of_day": ("minute", 1440.0), "day_of_week": ("weekday", 7.0),
          "day_of_month": ("dom", 31.0), "day_of_year": ("doy", 366.0), "month": ("month", 12.0)}


class CyclicTime(Feature):
    """sin and cos of a calendar cycle of the candle's start time (local time in ``timezone``)."""

    def __init__(self, cycles=("minute_of_day", "day_of_week"), timezone="UTC", name=""):
        super().__init__(cycles=list(cycles), timezone=timezone)
        bad = [c for c in cycles if c not in CYCLES]
        if bad or not cycles:
            raise NodeError(f"cycles must be chosen from {list(CYCLES)}; got {bad or 'none'}")
        self.cycles, self.tz = list(cycles), timezone
        _zone(timezone) if timezone.upper() != "UTC" else None
        self.names = tuple(f"{name + '_' if name else ''}{c}_{f}" for c in self.cycles for f in ("sin", "cos"))
        self.lookback, self.warmup = 1, 0

    def compute(self, c):
        parts = local_parts(c["ts"], self.tz)
        cols = []
        for cy in self.cycles:
            key, period = CYCLES[cy]
            x = parts[key].astype(np.float64)
            if key in ("weekday", "month", "dom", "doy"):
                x = x - (0 if key == "weekday" else 1)
            if cy == "hour_of_day":
                x = np.floor(x / 60.0) * 60.0
            ang = 2 * np.pi * x / (24 * 60.0 if cy == "hour_of_day" else period)
            cols += [np.sin(ang), np.cos(ang)]
        v = np.stack(cols, axis=1)
        return v, np.ones(v.shape, bool)


# ---------------------------------------------------------------- running features
def run_batch(feat: Feature, fr: Frame, segs: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    vals = np.full((fr.n, feat.k), np.nan)
    ok = np.zeros((fr.n, feat.k), bool)
    for idx in segs:
        v, o = feat.compute(fr.cols(idx))
        vals[idx], ok[idx] = v, o
    return vals, ok


class Runner:
    """Streaming: one candle at a time, independent state per instrument key, reset by the same gap / session policy."""

    def __init__(self, feat: Feature, gap_ns: int | None, session_tz: str | None = None):
        self.feat, self.gap, self.tz, self.s = feat, gap_ns, session_tz, {}

    def push(self, key: str, ts_ns: int, row: dict) -> tuple[np.ndarray, np.ndarray, bool]:
        st = self.s.get(key)
        reset = st is None
        if st is not None:
            if ts_ns <= st["ts"]:
                raise NodeError(f"instrument '{key}': timestamp {ts_ns} is not after the previous one; candles must arrive in order")
            reset = (self.gap is not None and ts_ns - st["ts"] > self.gap) or \
                    (self.tz is not None and int(local_parts(np.array([ts_ns]), self.tz)["day"][0]) != st["day"])
        if st is None or reset:
            st = {"ts": ts_ns, "day": 0, "buf": deque(maxlen=self.feat.lookback or 1), "state": self.feat.init()}
            self.s[key] = st
        st["ts"] = ts_ns
        if self.tz is not None:
            st["day"] = int(local_parts(np.array([ts_ns]), self.tz)["day"][0])
        row = {**row, "ts": float(ts_ns)}
        if self.feat.lookback is None:
            v, o = self.feat.step(st["state"], row)
        else:
            st["buf"].append(row)
            cols = {k: np.array([r[k] for r in st["buf"]]) for k in ("ts", "open", "high", "low", "close", "volume")}
            cols["ts"] = cols["ts"].astype(np.int64)
            v, o = self.feat.compute(cols)
            v, o = v[-1], o[-1]
        return np.asarray(v, np.float64), np.asarray(o, bool), reset
