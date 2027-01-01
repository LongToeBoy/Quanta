"""Constructors, unpackers, schema adapter, validator."""
from __future__ import annotations

import json

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .adapt import adapt_table
from .model import (CANDLE, CANDLES, OPTIONAL, PRICES, Candle, batch_from_candles, candle_check, float_column,
                    instrument_codes, interval_ns, interval_text, make_candle, require_candles, timestamps_ns, utc)

CAT = "Market / Data"
ANY = "core.any"
NULL_TS = np.iinfo("int64").min


def opt_params():
    return {
        "interval": Parameter("string", default="", description="e.g. 1m, 5m, 1h, 1d"),
        "exchange": Parameter("string", default=""), "currency": Parameter("string", default=""),
        "provider": Parameter("string", default=""),
        "adjustment": Parameter("string", default="", description="none | split | split_dividend | unknown"),
        "instrument_id": Parameter("string", default="", description="stable id; the instrument key when set"),
        "session": Parameter("string", default=""),
    }


class CandleConstructor(Node):
    """One Candle from its fields. ``timestamp`` is the START of the interval (UTC; ISO text, a
    datetime or epoch numbers are accepted, text and datetimes without a zone are read in
    ``naive_timezone``). ``strict`` rejects an impossible candle (non-finite, non-positive price, negative
    volume, high below low, open or close outside the range); turn it off to build invalid
    candles for testing validators. Inputs override the parameters of the same name."""
    identifier = "quanta.marketdata.candle_constructor"
    display_name = "Candle Constructor"
    category = CAT
    inputs = {"timestamp": Input(ANY, "datetime, ISO text or epoch number", optional=True),
              "symbol": Input("core.string", optional=True),
              **{k: Input("core.float", optional=True) for k in PRICES + ("volume",)},
              "trade_count": Input("core.int", optional=True), "complete": Input("core.bool", optional=True)}
    outputs = {"candle": Output(CANDLE), "key": Output("core.string")}
    parameters = {
        "timestamp": Parameter("string", default="1970-01-01T00:00:00Z"), "symbol": Parameter("string", default=""),
        **{k: Parameter("float", default=0.0) for k in PRICES + ("volume",)},
        **opt_params(), "naive_timezone": Parameter("string", default="UTC"),
        "strict": Parameter("bool", default=True),
    }

    def process(self, inputs, ctx):
        p = self.parameters
        v = {k: inputs.get(k) if inputs.get(k) is not None else p[k] for k in ("timestamp", "symbol") + PRICES + ("volume",)}
        v["timestamp"] = utc(v["timestamp"], naive_tz=p["naive_timezone"])
        for k in OPTIONAL:
            if k in p and p[k] not in ("", None):
                v[k] = p[k]
            if inputs.get(k) is not None:
                v[k] = inputs[k]
        c = make_candle(**v)
        if p["strict"]:
            bad = candle_check(c)
            if bad:
                raise NodeError(f"candle {c.symbol} {c.timestamp.isoformat()}: {', '.join(bad)}; set strict = false to build it anyway")
        return {"candle": c, "key": c.key}


class CandleUnpack(Node):
    """The fields of a Candle, plus ``ohlc``: a dictionary with ``time`` (epoch seconds, interval
    start) that Candlestick Plot and other generic nodes understand, and ``end`` (interval end,
    when the interval is known)."""
    identifier = "quanta.marketdata.candle_unpack"
    display_name = "Candle Unpack"
    category = CAT
    inputs = {"candle": Input(CANDLE)}
    outputs = {"timestamp": Output("core.string", "ISO 8601 UTC, interval start"), "time": Output("core.float", "epoch seconds"),
               "symbol": Output("core.string"), "key": Output("core.string"),
               **{k: Output("core.float") for k in PRICES + ("volume",)},
               "interval": Output("core.string"), "complete": Output("core.bool"), "ohlc": Output("core.dict"),
               "metadata": Output("core.dict", "the optional fields that are set")}

    def process(self, inputs, ctx):
        c: Candle = inputs["candle"]
        end = c.end
        t = c.timestamp.timestamp()
        out = {"timestamp": c.timestamp.isoformat(), "time": t, "symbol": c.symbol, "key": c.key,
                "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume,
                "interval": c.interval, "complete": c.complete, "ohlc": ohlc_dict(c, end),
                "metadata": {k: getattr(c, k) for k in OPTIONAL if getattr(c, k) is not None}}
        return {k: v for k, v in out.items() if v is not None}  # an unknown interval or completeness is left unset


def ohlc_dict(c: Candle, end=None) -> dict:
    t = c.timestamp.timestamp()
    return {"time": t, "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume,
            "symbol": c.symbol, "end": end.timestamp() if end else None}


class BatchConstructor(Node):
    """A candle batch from columns (lists or NumPy arrays; ``symbol`` may be one string) or from a
    list of Candles. Timestamps are the interval START (see the data model); numbers are epoch
    seconds/ms/us/ns by magnitude unless ``timestamp_unit`` says otherwise. Columns are copied into
    Arrow once (float64 arrays are wrapped without a copy)."""
    identifier = "quanta.marketdata.batch_constructor"
    display_name = "Candle Batch Constructor"
    category = CAT
    inputs = {"candles": Input("core.list", "a list of Candle", optional=True),
              "timestamp": Input(ANY, optional=True), "symbol": Input(ANY, optional=True),
              **{k: Input(ANY, optional=True) for k in PRICES + ("volume",)}}
    outputs = {"batch": Output(CANDLES), "rows": Output("core.int")}
    parameters = {"timestamp_unit": Parameter("choice", default="auto", choices=("auto", "s", "ms", "us", "ns")),
                  "naive_timezone": Parameter("string", default="UTC"), **opt_params()}

    def process(self, inputs, ctx):
        p = self.parameters
        if inputs.get("candles") is not None:
            cs = inputs["candles"]
            if not all(isinstance(c, Candle) for c in cs):
                raise NodeError("candles: a list of Candle is required")
            t = batch_from_candles(list(cs))
            return {"batch": t, "rows": t.num_rows}
        missing = [k for k in ("timestamp", "symbol") + PRICES + ("volume",) if inputs.get(k) is None]
        if missing:
            raise NodeError(f"give either 'candles' or the columns; missing {missing}")
        ts = inputs["timestamp"]
        n = len(ts)
        sym = inputs["symbol"]
        sym = [sym] * n if isinstance(sym, str) else list(sym)
        cols = {k: np.asarray(inputs[k], dtype=np.float64) for k in PRICES + ("volume",)}
        if any(len(v) != n for v in cols.values()) or len(sym) != n:
            raise NodeError("all columns must have the same length")
        table = pa.table({"timestamp": pa.array(ts if isinstance(ts, list) else np.asarray(ts)),
                          "symbol": pa.array(sym, pa.string()), **{k: pa.array(v) for k, v in cols.items()}})
        consts = {k: p[k] for k in OPTIONAL if k in p and p[k] not in ("", None)}
        out, _ = adapt_table(table, timestamp_unit=p["timestamp_unit"], naive_timezone=p["naive_timezone"], constants=consts)
        return {"batch": out, "rows": out.num_rows}


class BatchUnpack(Node):
    """A candle batch as NumPy arrays, one per column. Float columns without nulls in a single
    chunk are views of the Arrow buffers (read-only, ``copied = false``); otherwise they are
    copied (nulls become NaN). ``timestamp`` is int64 UTC nanoseconds (interval start),
    ``time`` float seconds. Symbols come out as a list. ``instrument_codes`` maps every row to an
    instrument key (``keys``)."""
    identifier = "quanta.marketdata.batch_unpack"
    display_name = "Candle Batch Unpack"
    category = CAT
    inputs = {"batch": Input(CANDLES)}
    outputs = {"timestamp": Output("core.any", "int64 ns since epoch"), "time": Output("core.any", "float64 seconds"),
               "symbol": Output("core.list"), **{k: Output("core.any") for k in PRICES + ("volume",)},
               "instrument_codes": Output("core.any"), "keys": Output("core.list"), "rows": Output("core.int"),
               "copied": Output("core.bool", "some column had to be copied"),
               "candles": Output("core.list", "Candle objects (only when materialize is on)")}
    parameters = {"materialize": Parameter("bool", default=False, description="also build a list of Candle objects (slow)")}

    def process(self, inputs, ctx):
        t = require_candles(inputs["batch"], "batch")
        copied = False
        out: dict = {}
        for k in PRICES + ("volume",):
            col = t.column(k)
            copied |= not (col.num_chunks == 1 and col.null_count == 0)
            out[k] = float_column(t, k)
        ts = timestamps_ns(t)
        codes, keys = instrument_codes(t)
        out.update(timestamp=ts, time=ts / 1e9, symbol=t.column("symbol").to_pylist(), instrument_codes=codes, keys=keys,
                   rows=t.num_rows, copied=copied)
        if self.parameters["materialize"]:
            from .model import row_candle
            out["candles"] = [row_candle(t, i) for i in range(t.num_rows)]
        else:
            out["candles"] = None
        return out


class SchemaAdapter(Node):
    """Turns any Arrow table (from Parquet, CSV, Hugging Face, records ...) into the canonical candle
    batch. Columns are found by name (case and punctuation insensitive: ``Open``, ``o``, ``ticker``,
    ``Datetime`` ...) or by the explicit ``mapping`` (candle column -> source column, JSON), which
    always wins. Every assumption is reported in ``info``: the time zone of timestamps without one
    (``naive_timezone``, default UTC), the epoch unit (``timestamp_unit``, auto by magnitude),
    whether timestamps mark the interval ``start`` (the canonical meaning) or ``end`` (shifted back
    by ``interval``), constants (a ``symbol`` for single-instrument files), dropped columns.
    Values are not altered: nothing is filled, rounded or repaired. Source rows are kept even when
    invalid (use Candle Validator)."""
    identifier = "quanta.marketdata.schema_adapter"
    display_name = "Candle Schema Adapter"
    category = CAT
    inputs = {"table": Input("quanta.parquet.table", "any Arrow table or record batch")}
    outputs = {"candles": Output(CANDLES), "info": Output("core.dict"), "mapping": Output("core.dict"),
               "rows": Output("core.int")}
    parameters = {
        "mapping": Parameter("json", default={}, description='candle column -> source column, e.g. {"close": "Adj Close"}'),
        "timestamp_unit": Parameter("choice", default="auto", choices=("auto", "s", "ms", "us", "ns")),
        "naive_timezone": Parameter("string", default="UTC", description="zone of timestamps that have none"),
        "timestamp_refers_to": Parameter("choice", default="start", choices=("start", "end"),
                                         description="what the SOURCE timestamp marks; the output always marks the start"),
        "interval": Parameter("string", default="", description="constant interval; required when timestamps mark the end"),
        "symbol": Parameter("string", default="", description="constant symbol when the source has no symbol column"),
        "keep_extra": Parameter("bool", default=False, description="keep source columns that map to nothing"),
        **{k: v for k, v in opt_params().items() if k != "interval"},
    }

    def process(self, inputs, ctx):
        p = self.parameters
        t = inputs["table"]
        if isinstance(t, pa.RecordBatch):
            t = pa.Table.from_batches([t])
        if not isinstance(t, pa.Table):
            raise NodeError(f"table: expected an Arrow table, got {type(t).__name__}")
        mapping = p["mapping"]
        if isinstance(mapping, str):
            try:
                mapping = json.loads(mapping or "{}")
            except ValueError:
                raise NodeError("mapping: not valid JSON") from None
        consts = {k: p[k] for k in OPTIONAL if k in p and p[k] not in ("", None)}
        out, info = adapt_table(t, mapping=mapping, timestamp_unit=p["timestamp_unit"], naive_timezone=p["naive_timezone"],
                                refers_to=p["timestamp_refers_to"], interval=p["interval"], symbol=p["symbol"],
                                keep_extra=p["keep_extra"], constants=consts)
        ctx.count("rows", out.num_rows)
        return {"candles": out, "info": info, "mapping": info["mapping"], "rows": out.num_rows}


# ----- validation ---------------------------------------------------------------------------------------

ERROR_CHECKS = ("missing_values", "invalid_timestamp", "duplicates", "out_of_order", "negative_volume", "nonpositive_price",
                "high_low", "range")
WARNING_CHECKS = ("unexpected_interval",)
ALL_CHECKS = ERROR_CHECKS + WARNING_CHECKS


def guess_interval(t: pa.Table, given: str = "") -> tuple[int | None, str]:
    """(nanoseconds, where it came from): the parameter, the interval column (one distinct value), or
    the most common positive step between consecutive candles of an instrument."""
    if given:
        return interval_ns(given), "parameter"
    if "interval" in t.schema.names:
        vals = [v for v in pc.unique(t.column("interval")).to_pylist() if v]
        if len(vals) == 1:
            return interval_ns(vals[0]), "interval column"
    if t.num_rows < 2:
        return None, "unknown"
    ts, (codes, _) = timestamps_ns(t), instrument_codes(t)
    order = np.lexsort((ts, codes))
    st, sc = ts[order], codes[order]
    d = np.diff(st)[(sc[1:] == sc[:-1]) & (sc[1:] >= 0) & (st[1:] != NULL_TS) & (st[:-1] != NULL_TS)]
    d = d[d > 0]
    if not len(d):
        return None, "unknown"
    vals, counts = np.unique(d, return_counts=True)
    return int(vals[np.argmax(counts)]), "most common step between candles"


def validate_masks(t: pa.Table, checks: list[str], interval: str = "", check_alignment: bool = False) -> tuple[dict, dict]:
    n = t.num_rows
    ts = timestamps_ns(t)
    codes, _ = instrument_codes(t)
    o, h, lo, c, v = (float_column(t, k) for k in PRICES + ("volume",))
    need_iv = ("invalid_timestamp" in checks and check_alignment) or "unexpected_interval" in checks
    iv, src = guess_interval(t, interval) if need_iv else (None, "")
    with np.errstate(invalid="ignore"):
        fo, fh, fl, fc, fv = (np.isfinite(x) for x in (o, h, lo, c, v))
        m: dict[str, np.ndarray] = {}
        m["missing_values"] = ~(fo & fh & fl & fc & fv) | (codes < 0)
        bad_ts = ts == NULL_TS
        if check_alignment and iv:
            bad_ts = bad_ts | ((ts % iv) != 0)
        m["invalid_timestamp"] = bad_ts
        m["negative_volume"] = fv & (v < 0)
        m["nonpositive_price"] = (fo & (o <= 0)) | (fh & (h <= 0)) | (fl & (lo <= 0)) | (fc & (c <= 0))
        m["high_low"] = fh & fl & (h < lo)
        m["range"] = fh & fl & (h >= lo) & ((fo & ((o < lo) | (o > h))) | (fc & ((c < lo) | (c > h))))
    dup = np.zeros(n, bool)
    ooo = np.zeros(n, bool)
    unexpected = np.zeros(n, bool)
    if n > 1:
        idx_good = np.nonzero((codes >= 0) & (ts != NULL_TS))[0]
        cg, tg = codes[idx_good], ts[idx_good]
        order = np.argsort(cg, kind="stable")
        same = cg[order][1:] == cg[order][:-1]
        ooo[idx_good[order][1:][same & (np.diff(tg[order]) < 0)]] = True
        order2 = np.lexsort((tg, cg))
        same2 = (cg[order2][1:] == cg[order2][:-1]) & (tg[order2][1:] == tg[order2][:-1])
        dup[idx_good[order2][1:][same2]] = True
        if "unexpected_interval" in checks and iv:
            d = np.diff(tg[order2])
            sm = (cg[order2][1:] == cg[order2][:-1]) & (d > 0)
            unexpected[idx_good[order2][1:][sm & (((d % iv) != 0) | (d < iv))]] = True
    m["duplicates"], m["out_of_order"], m["unexpected_interval"] = dup, ooo, unexpected
    return {k: m[k] for k in checks}, {"interval_ns": iv, "interval_source": src}


class CandleValidator(Node):
    """Data quality checks for a candle batch. Errors: ``missing_values`` (null, NaN or infinite
    value, or no symbol), ``invalid_timestamp`` (null; optionally not aligned to the interval),
    ``duplicates`` (repeated instrument and timestamp; the later rows are flagged),
    ``out_of_order`` (a timestamp earlier than the previous row of the same instrument),
    ``negative_volume``, ``nonpositive_price``, ``high_low`` (high < low), ``range`` (open or close outside
    [low, high]). Warning: ``unexpected_interval`` (the step to the previous candle is not a multiple of
    the interval, or shorter than it). Gaps, i.e. missing candles, are the job of Missing Candle
    Detector, because a gap may be a market closure.

    ``on_invalid``: ``report`` passes the batch through unchanged (the default: nothing is
    silently removed), ``drop`` outputs only rows without an error, ``error`` fails the node. Flagged
    rows and their reasons are always in ``rejected``. Zero volume is valid."""
    identifier = "quanta.marketdata.validator"
    display_name = "Candle Validator"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"candles": Output(CANDLES, "per on_invalid"), "rejected": Output("quanta.parquet.table", "rows with errors + reasons column"),
               "report": Output("core.dict"), "ok": Output("core.bool", "no errors"), "errors": Output("core.int", "rows with errors"),
               "warnings": Output("core.int")}
    parameters = {
        "checks": Parameter("string", default="", description="comma list; empty = all: " + ", ".join(ALL_CHECKS)),
        "on_invalid": Parameter("choice", default="report", choices=("report", "drop", "error")),
        "interval": Parameter("string", default="", description="expected interval; empty = interval column or inferred"),
        "check_alignment": Parameter("bool", default=False, description="timestamps must be multiples of the interval since the epoch (UTC)"),
        "examples": Parameter("int", default=5, minimum=0, maximum=100),
    }

    def process(self, inputs, ctx):
        p = self.parameters
        t = require_candles(inputs["candles"], "candles")
        wanted = [c.strip() for c in p["checks"].split(",") if c.strip()] or list(ALL_CHECKS)
        bad = [c for c in wanted if c not in ALL_CHECKS]
        if bad:
            raise NodeError(f"unknown checks {bad}; available: {list(ALL_CHECKS)}")
        masks, meta = validate_masks(t, wanted, p["interval"], p["check_alignment"])
        err_rows = np.zeros(t.num_rows, bool)
        for k in wanted:
            if k in ERROR_CHECKS:
                err_rows |= masks[k]
        report: dict = {"rows": t.num_rows, "interval": interval_text(meta["interval_ns"]) if meta["interval_ns"] else None,
                        "interval_source": meta["interval_source"], "checks": {}}
        reasons: dict[int, list[str]] = {}
        for k in wanted:
            idx = np.nonzero(masks[k])[0]
            ex = [{"row": int(i), "timestamp": str(t.column("timestamp")[int(i)].as_py()),
                   "symbol": t.column("symbol")[int(i)].as_py()} for i in idx[: p["examples"]]]
            report["checks"][k] = {"count": int(len(idx)), "severity": "error" if k in ERROR_CHECKS else "warning", "examples": ex}
            if k in ERROR_CHECKS:
                for i in idx:
                    reasons.setdefault(int(i), []).append(k)
        n_err = int(err_rows.sum())
        n_warn = int(sum(masks[k].sum() for k in wanted if k in WARNING_CHECKS))
        report.update(error_rows=n_err, ok=n_err == 0, warning_rows=n_warn)
        ctx.count("error_rows", n_err)
        if n_err and p["on_invalid"] == "error":
            worst = ", ".join(f"{k}={v['count']}" for k, v in report["checks"].items() if v["count"] and v["severity"] == "error")
            raise NodeError(f"{n_err} invalid rows of {t.num_rows} ({worst}); set on_invalid to report or drop to continue")
        rows = np.nonzero(err_rows)[0]
        rej = t.filter(pa.array(err_rows)) if n_err else t.slice(0, 0)
        rej = rej.append_column("reasons", pa.array([",".join(reasons[int(i)]) for i in rows], pa.string()))
        kept = t.filter(pa.array(~err_rows)) if (p["on_invalid"] == "drop" and n_err) else t
        return {"candles": kept, "rejected": rej, "report": report, "ok": n_err == 0, "errors": n_err, "warnings": n_warn}
