"""Feature nodes. Each works on a candle batch (vectorized per instrument segment) or on one Candle at a time (streaming,
with independent state per instrument); both paths run the same feature definition and give the same values."""
from __future__ import annotations

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import engine as E
from .model import CAT, FEATURES, FeatureSeries

CANDLES, CANDLE = "quanta.marketdata.candles", "quanta.marketdata.candle"


def common_params() -> dict:
    return {
        "name": Parameter("string", default="", description="feature name; empty = a deterministic name built from the settings"),
        "gap_policy": Parameter("choice", default="continue", choices=("continue", "reset"),
                                description="continue: state runs across gaps (a gap is not hidden, but the window spans it); "
                                            "reset: state and warm-up restart after a gap longer than max_gap"),
        "max_gap": Parameter("string", default="", description="longest step that is not a gap (for example 1m); empty = one interval"),
        "reset_at_session": Parameter("bool", default=False, description="also restart at every local date change"),
        "session_timezone": Parameter("string", default="UTC", description="time zone of the session boundary"),
        "interval": Parameter("string", default="", description="candle interval if the data does not carry it; empty = interval column or the most common step"),
    }


class FeatureNode(Node):
    """Shared behavior: batch or stream input, segmenting, the feature series output."""
    category = CAT
    stateful = True
    inputs = {"candles": Input(CANDLES, "a candle batch (batch mode)", optional=True),
              "candle": Input(CANDLE, "one candle (streaming mode)", optional=True)}
    outputs = {"features": Output(FEATURES), "names": Output("core.list"), "warmup": Output("core.int", "candles before the first valid value")}
    parameters: dict = {}

    def make(self) -> E.Feature:
        raise NotImplementedError

    def setup(self, ctx):
        self._feat, self._run = None, None

    def reset(self):
        self._feat, self._run = None, None

    def _gap(self, fr_interval: int | None) -> int | None:
        p = self.parameters
        if p["gap_policy"] != "reset":
            return None
        g = E.parse_interval(p["max_gap"]) or fr_interval
        if g is None:
            raise NodeError("gap_policy = reset needs max_gap or a known interval (interval parameter, interval column, or at least two candles)")
        return g

    def process(self, inputs, ctx):
        p = self.parameters
        if self._feat is None:
            self._feat = self.make()
            if p["name"] and self._feat.k == 1:
                self._feat.names = (p["name"],)
        feat = self._feat
        tb, one = inputs.get("candles"), inputs.get("candle")
        if (tb is None) == (one is None):
            raise NodeError("connect exactly one of candles (batch) or candle (stream)")
        tz = p["session_timezone"] if p["reset_at_session"] else None
        if tb is not None:
            fr = E.read_frame(tb, p["interval"])
            iv = fr.interval_ns
            if iv is None and p["gap_policy"] == "reset" and not p["max_gap"].strip() and fr.n > 1:
                o = np.lexsort((fr.ts, fr.inst))
                iv = E.infer_interval(fr.ts[o], fr.inst[o])
            gap = self._gap(iv)
            segs = E.segments(fr, gap_ns=gap, session_tz=tz)
            vals, ok = E.run_batch(feat, fr, segs)
            ctx.count("rows", fr.n)
            ctx.count("segments", len(segs))
            ts, inst, keys = fr.ts, fr.inst, fr.keys
            interval_ns = iv or (fr.interval_ns)
        else:
            c = one
            iv = E.parse_interval(p["interval"] or c.interval)
            if self._run is None:
                self._run = E.Runner(feat, self._gap(iv), tz)
            ts_ns = int(round(c.timestamp.timestamp() * 1e6)) * 1000
            v, o, _ = self._run.push(c.key, ts_ns, {"open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume})
            vals, ok = v[None, :], o[None, :]
            ts, inst, keys, gap, interval_ns = np.array([ts_ns], np.int64), np.zeros(1, np.int32), [c.key], self._run.gap, iv
            ctx.count("rows")
        vals, ok = np.where(ok, vals, np.nan), ok
        conf = {n: {"feature": type(feat).__name__, **{k: v for k, v in feat.cfg.items()}, "column": n, "warmup": feat.warmup,
                    "gap_policy": p["gap_policy"], "max_gap_ns": gap, "reset_at_session": bool(tz)} for n in feat.names}
        fs = FeatureSeries(vals.astype(np.float32), ok, feat.names, ts, inst, keys, conf, interval_ns, gap, tz)
        return {"features": fs, "names": list(feat.names), "warmup": feat.warmup}


def _param(kind, default, desc="", **kw):
    return Parameter(kind, default=default, description=desc, **kw)


def node(identifier: str, display: str, doc: str, params: dict, factory) -> type:
    """A feature node class: ``factory(parameters) -> Feature``."""
    def make(self):
        return factory(self.parameters)
    return type(identifier.rsplit(".", 1)[1].title().replace("_", ""), (FeatureNode,), {
        "__doc__": doc, "identifier": identifier, "display_name": display, "make": make, "__module__": __name__,
        "parameters": {**params, **common_params()}})


FIELD = _param("choice", "close", "the series", choices=E.FIELDS)
PRICE = _param("choice", "close", "price field", choices=("open", "high", "low", "close"))
EW = {"alpha": _param("float", 0.0, "smoothing factor; when set it takes precedence over halflife and span", minimum=0.0, maximum=1.0),
      "halflife": _param("float", 0.0, "candles for the weight to halve; when set (and alpha is 0) it takes precedence over span", minimum=0.0),
      "span": _param("float", 30.0, "alpha = 2/(span+1); used only when alpha and halflife are 0", minimum=0.0),
      "min_periods": _param("int", 20, "returns needed before the first valid value", minimum=1)}
SHAPE = _param("choice", "log", "log ratios, or fractions of the high-low range", choices=("log", "fraction"))
NODES = [
    node("quanta.features.simple_return", "Simple Return", "r_t = C_t / C_{t-lag} - 1 within an instrument segment. Invalid for the "
         "first lag candles of a segment and where a price is not positive.", {"lag": _param("int", 1, minimum=1), "field": PRICE},
         lambda p: E.Return("simple", p["lag"], p["field"], p["name"])),
    node("quanta.features.log_return", "Log Return", "r_t = ln(C_t / C_{t-lag}) within an instrument segment.",
         {"lag": _param("int", 1, minimum=1), "field": PRICE}, lambda p: E.Return("log", p["lag"], p["field"], p["name"])),
    node("quanta.features.ohlc_log_returns", "OHLC Log Returns", "ln(O_t/C_{t-1}), ln(H_t/C_{t-1}), ln(L_t/C_{t-1}) and ln(C_t/C_{t-1}): "
         "every price relative to the PREVIOUS close, so the open's overnight jump is kept. Four columns.",
         {"prefix": _param("string", "")}, lambda p: E.OhlcLogReturns(p["prefix"])),
    node("quanta.features.ew_volatility", "Exponentially Weighted Volatility", "sigma_t from sigma^2_t = (1-a) sigma^2_{t-1} + a r_t^2, "
         "r_t the log return of the close, seeded with the first return's square; valid after min_periods returns. Output is sigma_t "
         "(standard deviation per candle), which includes r_t.", EW,
         lambda p: E.EwVolatility(p["alpha"], p["halflife"], p["span"], p["min_periods"], p["name"])),
    node("quanta.features.vol_normalization", "Volatility Normalization", "z_t = r_t / max(sigma_{t-1}, epsilon) with sigma_{t-1} the "
         "volatility BEFORE r_t is observed, so the scale never contains the return it divides.", {**EW, "epsilon": _param("float", 1e-8, minimum=0.0)},
         lambda p: E.VolNormalization(p["alpha"], p["halflife"], p["span"], p["min_periods"], p["epsilon"], p["name"])),
    node("quanta.features.relative_volume", "Relative Volume", "V_t / mean(V_{t-w..t-1}): the current volume over the average of the "
         "previous window (the current candle is not in its own average). Invalid for the first w candles of a segment.",
         {"window": _param("int", 20, minimum=1), "epsilon": _param("float", 1e-12, "floor of the denominator", minimum=0.0)},
         lambda p: E.RelativeVolume(p["window"], False, 1.0, p["epsilon"], p["name"])),
    node("quanta.features.log_relative_volume", "Log Relative Volume", "ln((V_t + s) / (mean(V_{t-w..t-1}) + s)) with smoothing s, so a "
         "zero volume stays finite.", {"window": _param("int", 20, minimum=1), "smoothing": _param("float", 1.0, minimum=0.0)},
         lambda p: E.RelativeVolume(p["window"], True, p["smoothing"], 1e-12, p["name"])),
    node("quanta.features.sma", "Simple Moving Average", "Mean of the last w values including the current one (trailing, never centered).",
         {"window": _param("int", 20, minimum=1), "field": FIELD}, lambda p: E.Sma(p["window"], p["field"], p["name"])),
    node("quanta.features.ema", "Exponential Moving Average", "EMA_t = a x_t + (1-a) EMA_{t-1}, seeded with the first value; valid "
         "from min_periods values (0 = span).", {"span": _param("float", 20.0, minimum=0.0), "alpha": _param("float", 0.0, minimum=0.0, maximum=1.0),
                                                "halflife": _param("float", 0.0, minimum=0.0), "field": FIELD,
                                                "min_periods": _param("int", 0, minimum=0)},
         lambda p: E.Ema(p["span"], p["alpha"], p["halflife"], p["field"], p["min_periods"], p["name"])),
    node("quanta.features.rolling_variance", "Rolling Variance", "Variance of the last w values (ddof 1 by default), trailing window.",
         {"window": _param("int", 20, minimum=2), "field": _param("choice", "log_return", choices=E.FIELDS), "ddof": _param("int", 1, minimum=0, maximum=1)},
         lambda p: E.RollingVariance(p["window"], p["field"], p["ddof"], False, p["name"])),
    node("quanta.features.rolling_std", "Rolling Standard Deviation", "Square root of the Rolling Variance.",
         {"window": _param("int", 20, minimum=2), "field": _param("choice", "log_return", choices=E.FIELDS), "ddof": _param("int", 1, minimum=0, maximum=1)},
         lambda p: E.RollingVariance(p["window"], p["field"], p["ddof"], True, p["name"])),
    node("quanta.features.ma_distance", "Moving Average Distance", "ln(C_t / MA_t), MA an SMA (including the current close) or an EMA.",
         {"window": _param("int", 20, minimum=1), "ma": _param("choice", "sma", choices=("sma", "ema"))},
         lambda p: E.MaDistance(p["window"], p["ma"], p["name"])),
    *[node(f"quanta.features.{'candle_' + part if part in ('body', 'range') else part}", disp, f"{desc} Invalid when prices are not positive or high < low.", {"mode": SHAPE},
           (lambda part: lambda p: E.CandleShape(part, p["mode"], p["name"]))(part))
      for part, disp, desc in (("body", "Candle Body", "Signed body: ln(C/O) (log) or (C-O)/(H-L) (fraction)."),
                               ("range", "Candle Range", "ln(H/L): the full range of the candle."),
                               ("upper_wick", "Upper Wick", "ln(H / max(O,C)) or its fraction of the range."),
                               ("lower_wick", "Lower Wick", "ln(min(O,C) / L) or its fraction of the range."))],
    node("quanta.features.cyclic_time", "Cyclic Time Encoding", "sin and cos of calendar cycles of the candle's START time in a time zone "
         "(minute_of_day, hour_of_day, day_of_week, day_of_month, day_of_year, month); two columns per cycle. Uses no data from other candles.",
         {"cycles": _param("string", "minute_of_day,day_of_week", "comma-separated"), "timezone": _param("string", "UTC")},
         lambda p: E.CyclicTime([c.strip() for c in p["cycles"].split(",") if c.strip()], p["timezone"], p["name"])),
]
