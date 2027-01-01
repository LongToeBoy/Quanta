"""Sort, symbol and date filters, candle series, preview."""
from __future__ import annotations

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .core import CAT, NULL_TS, guess_interval
from .model import (CANDLES, SERIES, CandleSeries, batch_meta, instrument_codes, interval_text, require_candles, semantics_of,
                    timestamps_ns, utc)


def key_rank(codes: np.ndarray, keys: list[str]) -> np.ndarray:
    """Rank of each row's key in alphabetical key order (independent of first appearance)."""
    rank_of = np.empty(len(keys) + 1, np.int64)
    for r, i in enumerate(sorted(range(len(keys)), key=lambda i: keys[i])):
        rank_of[i] = r
    rank_of[len(keys)] = -1
    return rank_of[np.where(codes < 0, len(keys), codes)]


def names(text) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(x).strip() for x in text if str(x).strip()]
    return [s.strip() for s in str(text or "").replace(";", ",").split(",") if s.strip()]


def to_ns(v, tz) -> int:
    d = utc(v, naive_tz=tz)
    return (int(d.timestamp()) * 10**9) + d.microsecond * 1000


class CandleSort(Node):
    """Stable sort by instrument key then timestamp (``instrument_time``, what series and features
    need) or by timestamp then instrument key (``time_instrument``, the order of a multi-instrument
    feed). Equal keys keep their original order. The input is never modified; an already sorted input is
    returned as is (``was_sorted``)."""
    identifier = "quanta.marketdata.sort"
    display_name = "Candle Sort"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"candles": Output(CANDLES), "was_sorted": Output("core.bool")}
    parameters = {"order": Parameter("choice", default="instrument_time", choices=("instrument_time", "time_instrument"))}

    def process(self, inputs, ctx):
        t = require_candles(inputs["candles"], "candles")
        ts = timestamps_ns(t)
        codes, keys = instrument_codes(t)
        rank = key_rank(codes, keys)
        order = np.lexsort((ts, rank)) if self.parameters["order"] == "instrument_time" else np.lexsort((rank, ts))
        if np.array_equal(order, np.arange(t.num_rows)):
            return {"candles": t, "was_sorted": True}
        return {"candles": t.take(pa.array(order)), "was_sorted": False}


class SymbolFilter(Node):
    """Keeps the rows of the listed symbols (or instrument ids, ``field``). Exact match; ``ignore_case`` relaxes
    that; ``invert`` keeps everything else. The symbols are a comma-separated parameter or a list input.
    Symbols not present are reported in ``missing`` (the node fails with ``require_all``)."""
    identifier = "quanta.marketdata.symbol_filter"
    display_name = "Candle Symbol Filter"
    category = CAT
    inputs = {"candles": Input(CANDLES), "symbols": Input("core.list", optional=True)}
    outputs = {"candles": Output(CANDLES), "kept": Output("core.int"), "missing": Output("core.list", "requested but not present")}
    parameters = {"symbols": Parameter("string", default="", description="comma-separated"),
                  "field": Parameter("choice", default="symbol", choices=("symbol", "instrument_id")),
                  "ignore_case": Parameter("bool", default=False), "invert": Parameter("bool", default=False),
                  "require_all": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        p = self.parameters
        t = require_candles(inputs["candles"], "candles")
        want = names(inputs["symbols"]) if inputs.get("symbols") is not None else names(p["symbols"])
        if not want:
            raise NodeError("no symbols given")
        if p["field"] not in t.schema.names:
            raise NodeError(f"the batch has no '{p['field']}' column")
        col = t.column(p["field"]).cast(pa.string())
        vals = want
        if p["ignore_case"]:
            col, vals = pc.utf8_lower(col), [w.lower() for w in want]
        present = set(pc.unique(col).to_pylist())
        missing = [w for w, v in zip(want, vals) if v not in present]
        if missing and p["require_all"]:
            raise NodeError(f"symbols not present: {missing}")
        mask = pc.is_in(col, value_set=pa.array(vals, pa.string()))
        if p["invert"]:
            mask = pc.invert(mask)
        out = t.filter(mask.fill_null(False))
        return {"candles": out, "kept": out.num_rows, "missing": missing}


class DateRangeFilter(Node):
    """Keeps candles whose interval START is in ``[start, end)`` (UTC; text without a zone is read in
    ``naive_timezone``). ``end_inclusive`` includes a candle starting exactly at ``end``. With
    ``by = interval_end`` the candle's END (start + interval) must be <= ``end`` instead, which keeps only
    candles complete at ``end``: use it to cut a dataset without a half-finished candle."""
    identifier = "quanta.marketdata.date_range_filter"
    display_name = "Candle Date Range Filter"
    category = CAT
    inputs = {"candles": Input(CANDLES), "start": Input("core.any", optional=True), "end": Input("core.any", optional=True)}
    outputs = {"candles": Output(CANDLES), "kept": Output("core.int"), "first": Output("core.string"), "last": Output("core.string")}
    parameters = {"start": Parameter("string", default="", description="ISO 8601, inclusive; empty = no lower bound"),
                  "end": Parameter("string", default="", description="ISO 8601, exclusive; empty = no upper bound"),
                  "end_inclusive": Parameter("bool", default=False),
                  "by": Parameter("choice", default="start", choices=("start", "interval_end")),
                  "interval": Parameter("string", default="", description="for by = interval_end; empty = interval column or inferred"),
                  "naive_timezone": Parameter("string", default="UTC")}

    def process(self, inputs, ctx):
        p = self.parameters
        t = require_candles(inputs["candles"], "candles")
        s = inputs["start"] if inputs.get("start") is not None else p["start"]
        e = inputs["end"] if inputs.get("end") is not None else p["end"]
        ts = timestamps_ns(t)
        key = ts
        if p["by"] == "interval_end":
            iv, _ = guess_interval(t, p["interval"])
            if not iv:
                raise NodeError("by = interval_end needs an interval")
            key = ts + iv
        mask = ts != NULL_TS
        if s not in ("", None):
            mask &= key >= to_ns(s, p["naive_timezone"])
        if e not in ("", None):
            lim = to_ns(e, p["naive_timezone"])
            mask &= (key <= lim) if (p["end_inclusive"] or p["by"] == "interval_end") else (key < lim)
        out = t if mask.all() else t.filter(pa.array(mask))
        n = out.num_rows
        return {"candles": out, "kept": n, "first": str(out.column("timestamp")[0].as_py()) if n else None,
                "last": str(out.column("timestamp")[n - 1].as_py()) if n else None}


class CandleSeriesBuilder(Node):
    """The candles of one instrument as a Candle Series. The batch must contain that instrument only, or you
    name it (``instrument`` = instrument key). It must be sorted by timestamp without duplicates: run Candle
    Sort and Duplicate Detector first; nothing is reordered or dropped here."""
    identifier = "quanta.marketdata.series"
    display_name = "Candle Series"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"series": Output(SERIES), "key": Output("core.string"), "count": Output("core.int")}
    parameters = {"instrument": Parameter("string", default="", description="instrument key; empty = the only one in the batch"),
                  "interval": Parameter("string", default="")}

    def process(self, inputs, ctx):
        p = self.parameters
        t = require_candles(inputs["candles"], "candles")
        codes, keys = instrument_codes(t)
        if p["instrument"]:
            if p["instrument"] not in keys:
                raise NodeError(f"instrument '{p['instrument']}' not in the batch; present: {keys[:20]}")
            t = t.filter(pa.array(codes == keys.index(p["instrument"])))
            key = p["instrument"]
        else:
            if len(keys) > 1:
                raise NodeError(f"the batch holds {len(keys)} instruments ({keys[:10]}); name one with 'instrument' "
                                "or use Candle Symbol Filter")
            key = keys[0] if keys else ""
        ts = timestamps_ns(t)
        if len(ts) > 1 and not np.all(np.diff(ts) > 0):
            raise NodeError("series: timestamps are not strictly increasing; run Candle Sort and remove duplicates first")
        iv, _ = guess_interval(t, p["interval"]) if t.num_rows > 1 or p["interval"] else (None, "")
        sym = t.column("symbol")[0].as_py() if t.num_rows else ""
        return {"series": CandleSeries(t, key, interval_text(iv) if iv else None, sym), "key": key, "count": t.num_rows}


class SeriesUnpack(Node):
    """The candle batch, key, interval and range of a Candle Series."""
    identifier = "quanta.marketdata.series_unpack"
    display_name = "Candle Series Unpack"
    category = CAT
    inputs = {"series": Input(SERIES)}
    outputs = {"candles": Output(CANDLES), "key": Output("core.string"), "symbol": Output("core.string"),
               "interval": Output("core.string"), "count": Output("core.int"), "first": Output("core.string"),
               "last": Output("core.string")}

    def process(self, inputs, ctx):
        s: CandleSeries = inputs["series"]
        return {"candles": s.table, "key": s.key, "symbol": s.symbol, "interval": s.interval, "count": len(s),
                "first": str(s.start) if len(s) else None, "last": str(s.end) if len(s) else None}


class CandlePreview(Node):
    """Shows the first rows of a candle batch and a summary (range, instruments, timestamp meaning)
    in the editor; outputs the same as text. Does not copy or modify the data."""
    identifier = "quanta.marketdata.preview"
    display_name = "Candle Preview"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"text": Output("core.string"), "info": Output("core.dict")}
    parameters = {"rows": Parameter("int", default=10, minimum=1, maximum=1000)}

    def process(self, inputs, ctx):
        t = require_candles(inputs["candles"], "candles")
        info = batch_meta(t)
        cols = list(t.schema.names)
        recs = t.slice(0, self.parameters["rows"]).to_pylist()

        def cell(v):
            return "" if v is None else f"{v:.6g}" if isinstance(v, float) else str(v)

        ctx.show("table", {"columns": cols, "rows": [[cell(r[c]) for c in cols] for r in recs], "total": t.num_rows}, rate=5)
        text = (f"{t.num_rows:,} candles; {info.get('instruments', 0)} instrument(s); {info.get('first')} .. {info.get('last')}; "
                f"timestamps mark the interval {semantics_of(t)} (UTC)\n"
                + "\n".join(", ".join(f"{c}={cell(r[c])}" for c in cols) for r in recs))
        return {"text": text, "info": info}
