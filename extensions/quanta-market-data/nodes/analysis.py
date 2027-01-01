"""Interval aggregation, statistics, missing candle and duplicate detection. None of these nodes
invents data: aggregation only combines existing candles, detectors only report."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .core import CAT, NULL_TS, guess_interval
from .filters import key_rank, names, to_ns
from .model import (CANDLES, OPTIONAL, PRICES, TS, canonical_schema, float_column, instrument_codes, interval_ns, interval_text,
                    require_candles, stamp, timestamps_ns)

TABLE = "quanta.parquet.table"


class IntervalAggregator(Node):
    """Combines candles into a coarser interval, per instrument: open = first, high = max, low = min,
    close = last, volume = sum (trade count = sum). Buckets are ``[k*target + origin, (k+1)*target + origin)`` in
    UTC with ``origin`` 1970-01-01T00:00Z by default, so 1h and 1d buckets follow UTC clock hours and UTC days
    (set ``origin`` for another alignment, e.g. an exchange's session start in UTC; daylight saving
    is not modelled).

    A bucket is ``complete`` when it holds target/source candles, all of them complete (or unflagged).
    ``incomplete = mark`` keeps such buckets with complete = false (so a feature can skip them), ``drop``
    removes them, ``error`` fails. A missing candle inside a bucket makes it incomplete; nothing is filled.
    The source interval comes from the parameter, the interval column or the most common step (reported). Inputs must be
    finite and free of duplicate timestamps (run Candle Validator); they need not be sorted."""
    identifier = "quanta.marketdata.aggregator"
    display_name = "Candle Interval Aggregator"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"candles": Output(CANDLES), "info": Output("core.dict"), "incomplete": Output("core.int")}
    parameters = {"interval": Parameter("string", default="5m", description="target interval, a multiple of the source interval"),
                  "source_interval": Parameter("string", default="", description="empty = interval column or inferred"),
                  "origin": Parameter("string", default="1970-01-01T00:00:00Z"),
                  "incomplete": Parameter("choice", default="mark", choices=("mark", "drop", "error"))}

    def process(self, inputs, ctx):
        p = self.parameters
        t = require_candles(inputs["candles"], "candles")
        target = interval_ns(p["interval"])
        src, how = guess_interval(t, p["source_interval"])
        if src is None:
            raise NodeError("cannot determine the source interval; set source_interval")
        if target % src or target < src:
            raise NodeError(f"target {p['interval']} is not a whole multiple of the source interval {interval_text(src)}")
        ratio = target // src
        ts, (codes, keys) = timestamps_ns(t), instrument_codes(t)
        o, h, lo, c, v = (float_column(t, k) for k in PRICES + ("volume",))
        if not all(np.isfinite(x).all() for x in (o, h, lo, c, v)) or (codes < 0).any() or (ts == NULL_TS).any():
            raise NodeError("aggregation needs finite values, symbols and timestamps: run Candle Validator (on_invalid = drop) first")
        origin = to_ns(p["origin"], "UTC")
        bucket = (ts - origin) // target
        order = np.lexsort((ts, bucket, key_rank(codes, keys)))
        cs, bs, ts_s = codes[order], bucket[order], ts[order]
        if len(ts_s) > 1 and ((cs[1:] == cs[:-1]) & (ts_s[1:] == ts_s[:-1])).any():
            raise NodeError("duplicate timestamps for one instrument: run Duplicate Detector first")
        n = len(order)
        if n == 0:
            return {"candles": t, "info": {"source_interval": interval_text(src), "target_interval": p["interval"]}, "incomplete": 0}
        start = np.nonzero(np.r_[True, (cs[1:] != cs[:-1]) | (bs[1:] != bs[:-1])])[0]
        cnt = np.diff(np.r_[start, n])
        first_rows, last_rows = order[start], order[np.r_[start[1:] - 1, n - 1]]
        out_o, out_c = o[first_rows], c[last_rows]
        out_h, out_l = np.maximum.reduceat(h[order], start), np.minimum.reduceat(lo[order], start)
        out_v = np.add.reduceat(v[order], start)
        complete = cnt == ratio
        if "complete" in t.schema.names:
            flags = t.column("complete").fill_null(True).to_numpy(zero_copy_only=False)[order]
            complete &= np.logical_and.reduceat(flags, start)
        bstart = (bs[start] * target + origin)
        cols = {"timestamp": pa.array(bstart, pa.int64()).cast(TS), "symbol": t.column("symbol").take(pa.array(first_rows)),
                "open": pa.array(out_o), "high": pa.array(out_h), "low": pa.array(out_l), "close": pa.array(out_c),
                "volume": pa.array(out_v)}
        extra = []
        for k in ("exchange", "currency", "provider", "adjustment", "instrument_id", "session"):
            if k in t.schema.names:
                cols[k] = t.column(k).take(pa.array(first_rows))
                extra.append(k)
        if "trade_count" in t.schema.names:
            tc = t.column("trade_count").fill_null(0).to_numpy(zero_copy_only=False)[order]
            cols["trade_count"] = pa.array(np.add.reduceat(tc, start), pa.int64())
            extra.append("trade_count")
        cols["interval"] = pa.array([interval_text(target)] * len(start), pa.string())
        cols["complete"] = pa.array(complete)
        extra += ["interval", "complete"]
        out = pa.table(cols, schema=canonical_schema(extra))
        n_inc = int((~complete).sum())
        if n_inc and p["incomplete"] == "error":
            raise NodeError(f"{n_inc} incomplete buckets (fewer candles than {ratio}, or flagged incomplete)")
        if n_inc and p["incomplete"] == "drop":
            out = out.filter(pa.array(complete))
        info = {"source_interval": interval_text(src), "source_interval_from": how, "target_interval": interval_text(target),
                "ratio": ratio, "rows_in": t.num_rows, "rows_out": out.num_rows, "incomplete_buckets": n_inc,
                "origin": p["origin"], "timestamp_refers_to": "start"}
        ctx.count("rows", out.num_rows)
        return {"candles": stamp(out, "start"), "info": info, "incomplete": n_inc}


class CandleStatistics(Node):
    """Descriptive statistics per instrument and overall: candle count, first and last timestamp (interval
    start), lowest low, highest high, total volume, zero-volume candles, median step between candles, null
    counts. ``table`` has one row per instrument."""
    identifier = "quanta.marketdata.statistics"
    display_name = "Candle Statistics"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"stats": Output("core.dict"), "table": Output(TABLE), "instruments": Output("core.int"), "rows": Output("core.int")}

    def process(self, inputs, ctx):
        t = require_candles(inputs["candles"], "candles")
        ts, (codes, keys) = timestamps_ns(t), instrument_codes(t)
        o, h, lo, c, v = (float_column(t, k) for k in PRICES + ("volume",))
        rows = []
        for i, key in enumerate(keys):
            idx = np.nonzero(codes == i)[0]
            tsi = np.sort(ts[idx])
            steps = np.diff(tsi)
            steps = steps[steps > 0]
            with np.errstate(all="ignore"):
                rows.append({"key": key, "candles": int(len(idx)),
                             "first": datetime.fromtimestamp(tsi[0] / 1e9, timezone.utc).isoformat().replace("+00:00", "Z") if len(tsi) else None,
                             "last": datetime.fromtimestamp(tsi[-1] / 1e9, timezone.utc).isoformat().replace("+00:00", "Z") if len(tsi) else None,
                             "low_min": float(np.nanmin(lo[idx])) if len(idx) else None,
                             "high_max": float(np.nanmax(h[idx])) if len(idx) else None,
                             "volume_sum": float(np.nansum(v[idx])), "zero_volume": int((v[idx] == 0).sum()),
                             "median_step_seconds": float(np.median(steps) / 1e9) if len(steps) else None,
                             "null_values": int(sum(int((~np.isfinite(x[idx])).sum()) for x in (o, h, lo, c, v)))})
        table = pa.Table.from_pylist(rows) if rows else pa.table({"key": pa.array([], pa.string())})
        return {"stats": {"rows": t.num_rows, "instruments": len(keys), "per_instrument": rows,
                          "timestamp_refers_to": "start"}, "table": table, "instruments": len(keys), "rows": t.num_rows}


def _open_mask(slots: np.ndarray, calendar: str, tz: str, open_t: str, close_t: str, closed_dates: list[str]) -> np.ndarray:
    if calendar == "none" or not len(slots):
        return np.ones(len(slots), bool)
    arr = pa.array(slots, pa.int64()).cast(pa.timestamp("ns", tz))
    dow = pc.day_of_week(arr).to_numpy(zero_copy_only=False)  # Monday = 0
    ok = dow < 5
    if calendar == "session":
        mins = (pc.hour(arr).to_numpy(zero_copy_only=False) * 60 + pc.minute(arr).to_numpy(zero_copy_only=False))
        oh, om = (int(x) for x in open_t.split(":"))
        ch, cm = (int(x) for x in close_t.split(":"))
        a, b = oh * 60 + om, ch * 60 + cm
        ok &= ((mins >= a) & (mins < b)) if a < b else ((mins >= a) | (mins < b))
    if closed_dates:
        day = pc.strftime(arr, "%Y-%m-%d")
        ok &= ~pc.is_in(day, value_set=pa.array(closed_dates, pa.string())).to_numpy(zero_copy_only=False)
    return ok


class MissingCandleDetector(Node):
    """Finds the candles that are not there, per instrument, and separates gaps from market closures. For
    every pair of consecutive candles further apart than the interval, the expected slots in between are
    listed; with ``calendar = none`` every slot counts as missing (the cause is unknown), with ``weekdays``
    Saturday and Sunday are closed, with ``session`` only ``session_open`` <= local time < ``session_close``
    on weekdays (in ``timezone``, DST aware) is open, and ``closed_dates`` (local dates, YYYY-MM-DD) are
    holidays. A gap is ``missing`` if any open slot is absent, otherwise ``closure``. The calendar is
    yours to state: the node knows no exchange's holidays or half days, so treat the classification as
    only as good as the calendar given. Nothing is filled or interpolated. A timestamp off the interval grid
    is reported as ``misaligned``. The detector looks only inside the data: a missing first or last candle
    of a request is outside its view."""
    identifier = "quanta.marketdata.missing_detector"
    display_name = "Missing Candle Detector"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"gaps": Output(TABLE, "one row per gap"), "summary": Output("core.dict"), "missing": Output("core.int"),
               "coverage": Output("core.float", "present / (present + missing) over open slots")}
    parameters = {"interval": Parameter("string", default="", description="empty = interval column or inferred"),
                  "calendar": Parameter("choice", default="none", choices=("none", "weekdays", "session")),
                  "timezone": Parameter("string", default="UTC"), "session_open": Parameter("string", default="09:30"),
                  "session_close": Parameter("string", default="16:00"),
                  "closed_dates": Parameter("string", default="", description="comma-separated local dates, YYYY-MM-DD"),
                  "max_slots": Parameter("int", default=20_000_000, minimum=1, description="safety limit on expanded slots")}

    def process(self, inputs, ctx):
        p = self.parameters
        t = require_candles(inputs["candles"], "candles")
        iv, how = guess_interval(t, p["interval"])
        if iv is None:
            raise NodeError("cannot determine the interval; set interval")
        ts, (codes, keys) = timestamps_ns(t), instrument_codes(t)
        good = np.nonzero((codes >= 0) & (ts != NULL_TS))[0]
        order = good[np.lexsort((ts[good], codes[good]))]
        cs, st = codes[order], ts[order]
        d = np.diff(st)
        pair = (cs[1:] == cs[:-1]) & (d > iv)
        gi = np.nonzero(pair)[0]
        slots_per = (d[gi] // iv) - 1 + ((d[gi] % iv) != 0).astype(np.int64) * 0
        total_slots = int(slots_per.sum())
        if total_slots > p["max_slots"]:
            raise NodeError(f"{total_slots:,} expected slots are missing, above max_slots={p['max_slots']:,}; narrow the date range")
        prev = np.repeat(st[gi], slots_per)
        off = np.arange(total_slots) - np.repeat(np.cumsum(slots_per) - slots_per, slots_per) + 1
        slots = prev + off * iv
        open_mask = _open_mask(slots, p["calendar"], p["timezone"], p["session_open"], p["session_close"], names(p["closed_dates"]))
        gap_of = np.repeat(np.arange(len(gi)), slots_per)
        open_n = np.bincount(gap_of, weights=open_mask, minlength=len(gi)).astype(np.int64)
        closed_n = slots_per - open_n
        misaligned = (d[gi] % iv) != 0
        cls = np.where(misaligned, "misaligned", np.where(open_n > 0, "missing", "closure"))
        first_idx = order[gi]
        gaps = pa.table({"key": pa.array([keys[cs[i]] for i in gi], pa.string()),
                         "gap_after": pa.array(st[gi], pa.int64()).cast(TS), "next_candle": pa.array(st[gi + 1], pa.int64()).cast(TS),
                         "missing_open_slots": pa.array(open_n), "closed_slots": pa.array(closed_n),
                         "classification": pa.array(cls.tolist(), pa.string())})
        present = int(len(order))
        missing = int(open_n.sum())
        summary = {"interval": interval_text(iv), "interval_source": how, "calendar": p["calendar"], "candles": present,
                   "gaps": int(len(gi)), "missing_open_slots": missing, "closed_slots": int(closed_n.sum()),
                   "gaps_missing": int((cls == "missing").sum()), "gaps_closure": int((cls == "closure").sum()),
                   "gaps_misaligned": int(misaligned.sum()), "instruments": len(keys),
                   "largest_gap_slots": int(slots_per.max()) if len(gi) else 0}
        coverage = present / (present + missing) if present + missing else 1.0
        ctx.count("missing", missing)
        return {"gaps": gaps, "summary": summary, "missing": missing, "coverage": coverage}


class DuplicateDetector(Node):
    """Finds rows that share an instrument key and a timestamp. ``duplicates`` lists every row that is part of
    a duplicate group with its ``group`` number, ``identical`` (all values equal) or ``conflicting``. ``action``
    decides what the ``candles`` output is, explicitly: ``report`` = the input unchanged, ``keep_first`` /
    ``keep_last`` = one row per group (the first or last in input order), ``drop_all`` = no row of any
    duplicate group. Nothing is averaged or merged."""
    identifier = "quanta.marketdata.duplicate_detector"
    display_name = "Candle Duplicate Detector"
    category = CAT
    inputs = {"candles": Input(CANDLES)}
    outputs = {"candles": Output(CANDLES, "per action"), "duplicates": Output(TABLE), "summary": Output("core.dict"),
               "groups": Output("core.int"), "rows_removed": Output("core.int")}
    parameters = {"action": Parameter("choice", default="report", choices=("report", "keep_first", "keep_last", "drop_all"))}

    def process(self, inputs, ctx):
        t = require_candles(inputs["candles"], "candles")
        ts, (codes, keys) = timestamps_ns(t), instrument_codes(t)
        n = t.num_rows
        good = np.nonzero((codes >= 0) & (ts != NULL_TS))[0]
        order = good[np.lexsort((np.arange(len(good)), ts[good], codes[good]))]
        cs, st = codes[order], ts[order]
        new = np.r_[True, (cs[1:] != cs[:-1]) | (st[1:] != st[:-1])] if len(order) else np.zeros(0, bool)
        gid = np.cumsum(new) - 1
        sizes = np.bincount(gid) if len(order) else np.zeros(0, int)
        in_dup = sizes[gid] > 1 if len(order) else np.zeros(0, bool)
        rows = order[in_dup]
        gids = gid[in_dup]
        vals = np.column_stack([float_column(t, k)[rows] for k in PRICES + ("volume",)]) if len(rows) else np.zeros((0, 5))
        firsts = {}
        for j, g in enumerate(gids):
            firsts.setdefault(int(g), j)
        ident = np.zeros(len(rows), bool)
        for j, g in enumerate(gids):
            a, b = vals[firsts[int(g)]], vals[j]
            ident[j] = bool(np.all((a == b) | (np.isnan(a) & np.isnan(b))))
        group_ident = {}
        for j, g in enumerate(gids):
            group_ident[int(g)] = group_ident.get(int(g), True) and bool(ident[j])
        dup_t = t.take(pa.array(rows)) if len(rows) else t.slice(0, 0)
        ren = {int(g): i for i, g in enumerate(sorted(group_ident))}
        dup_t = dup_t.append_column("group", pa.array([ren[int(g)] for g in gids], pa.int64())).append_column(
            "identical_group", pa.array([group_ident[int(g)] for g in gids], pa.bool_()))
        action = self.parameters["action"]
        out = t
        if len(rows) and action != "report":
            drop = np.zeros(n, bool)
            if action == "drop_all":
                drop[rows] = True
            else:
                pos = {}
                for r, g in zip(rows, gids):
                    pos.setdefault(int(g), []).append(int(r))
                for g, rs in pos.items():
                    rs.sort()
                    for r in (rs[1:] if action == "keep_first" else rs[:-1]):
                        drop[r] = True
            out = t.filter(pa.array(~drop))
        ng = len(group_ident)
        ctx.count("duplicate_groups", ng)
        return {"candles": out, "duplicates": dup_t,
                "summary": {"groups": ng, "rows_in_groups": int(len(rows)), "identical_groups": int(sum(group_ident.values())),
                            "conflicting_groups": int(ng - sum(group_ident.values())), "action": action},
                "groups": ng, "rows_removed": n - out.num_rows}
