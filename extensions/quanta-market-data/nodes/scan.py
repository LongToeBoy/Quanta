"""Reading candle sources into a canonical candle batch: bounded, cancellable, with filter pushdown."""
from __future__ import annotations

import json
from datetime import timezone

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds

from quanta.sdk import NodeError, Parameter

from .adapt import adapt_table, detect_mapping
from .core import opt_params
from .filters import names, to_ns
from .model import OPTIONAL, REQUIRED, timestamps_ns, utc

MB = 1024 * 1024


def source_params(with_path: bool = True) -> dict:
    p = {
        "mapping": Parameter("json", default={}, description='candle column -> source column; empty = found by name'),
        "timestamp_unit": Parameter("choice", default="auto", choices=("auto", "s", "ms", "us", "ns")),
        "naive_timezone": Parameter("string", default="UTC"),
        "timestamp_refers_to": Parameter("choice", default="start", choices=("start", "end")),
        "symbols": Parameter("string", default="", description="keep only these symbols (comma-separated)"),
        "start": Parameter("string", default="", description="first interval start, inclusive (ISO 8601)"),
        "end": Parameter("string", default="", description="last interval start, exclusive (ISO 8601)"),
        "max_rows": Parameter("int", default=5_000_000, minimum=1, description="stop after this many source rows (reported as truncated)"),
        "max_mb": Parameter("float", default=2048.0, minimum=1e-6, unit="MB", description="fail above this much decoded data"),
        "symbol": Parameter("string", default="", description="constant symbol for single-instrument files"),
        **{k: v for k, v in opt_params().items() if k != "symbol"},
    }
    return p


def mapping_of(p) -> dict:
    m = p["mapping"]
    if isinstance(m, str):
        try:
            m = json.loads(m or "{}")
        except ValueError:
            raise NodeError("mapping: not valid JSON") from None
    return m or {}


def _pushdown(schema: pa.Schema, found: dict, p) -> tuple[ds.Expression | None, list[str]]:
    """A dataset filter for the symbol and date range where the source types make it exact."""
    expr, used = None, []

    def both(a, b):
        return b if a is None else a & b
    syms = names(p["symbols"])
    if syms and "symbol" in found and (pa.types.is_string(schema.field(found["symbol"]).type)
                                        or pa.types.is_large_string(schema.field(found["symbol"]).type)):
        expr = both(expr, ds.field(found["symbol"]).isin(syms))
        used.append("symbol")
    if "timestamp" in found and p["timestamp_refers_to"] == "start":
        f = schema.field(found["timestamp"])
        t = f.type
        for bound, op in ((p["start"], "ge"), (p["end"], "lt")):
            if not bound:
                continue
            lit = None
            if pa.types.is_timestamp(t) and t.tz is not None:
                lit = pa.scalar(utc(bound, naive_tz=p["naive_timezone"]), t)
            elif pa.types.is_integer(t) and p["timestamp_unit"] in ("s", "ms", "us", "ns"):
                per = {"s": 10**9, "ms": 10**6, "us": 10**3, "ns": 1}[p["timestamp_unit"]]
                lit = to_ns(bound, p["naive_timezone"]) // per
            if lit is None:
                continue
            col = ds.field(found["timestamp"])
            expr = both(expr, (col >= lit) if op == "ge" else (col < lit))
            used.append(f"timestamp_{op}")
    return expr, used


def post_filter(t: pa.Table, p) -> pa.Table:
    """The exact symbol/date filters on the canonical batch (pushdown is only an optimization)."""
    mask = None
    syms = names(p["symbols"])
    if syms:
        mask = pc.is_in(t.column("symbol"), value_set=pa.array(syms, pa.string()))
    ts = None
    for bound, cmp in ((p["start"], "ge"), (p["end"], "lt")):
        if bound:
            ts = timestamps_ns(t) if ts is None else ts
            lim = to_ns(bound, p["naive_timezone"])
            m = pa.array(ts >= lim if cmp == "ge" else ts < lim)
            mask = m if mask is None else pc.and_(mask, m)
    return t if mask is None else t.filter(mask.fill_null(False))


def scan_dataset(dataset: ds.Dataset, p, ctx, *, extra_filter=None, progress=None) -> tuple[pa.Table, dict]:
    """Reads the needed columns of a dataset (row group by row group), adapts them to candles and applies the filters."""
    names_in = dataset.schema.names
    found = {**detect_mapping(names_in), **{k: v for k, v in mapping_of(p).items() if v}}
    missing = [c for c in REQUIRED if c not in found and not (c == "symbol" and p["symbol"])]
    if missing:
        raise NodeError(f"cannot find source columns for {missing}; the source has {names_in}; set mapping")
    for k, v in mapping_of(p).items():
        if v and v not in names_in:
            raise NodeError(f"mapping: source column '{v}' (for {k}) does not exist; available: {names_in}")
    cols = sorted(set(found.values()), key=names_in.index)
    flt, used = _pushdown(dataset.schema, found, p)
    if extra_filter is not None:
        flt = extra_filter if flt is None else flt & extra_filter
    frags = list(dataset.get_fragments(filter=flt))
    batches, rows, size, truncated = [], 0, 0, False
    for i, frag in enumerate(frags):
        if ctx.cancelled:
            raise NodeError("cancelled")
        units = [None]
        if isinstance(frag, ds.ParquetFileFragment):
            try:
                sub = frag.subset(filter=flt) if flt is not None else frag
            except (pa.ArrowInvalid, KeyError):
                sub = frag
            units = [[g.id] for g in sub.row_groups] or []
        for unit in units:
            if ctx.cancelled:
                raise NodeError("cancelled")
            piece = frag if unit is None else frag.subset(row_group_ids=unit)
            for b in piece.to_batches(schema=dataset.schema, columns=cols, filter=flt):
                batches.append(b)
                rows += b.num_rows
                size += b.nbytes
                if size > p["max_mb"] * MB:
                    raise NodeError(f"more than max_mb={p['max_mb']:g} MB selected after {rows:,} rows; narrow symbols/dates or raise max_mb")
                if rows >= p["max_rows"]:
                    truncated = True
                    break
            ctx.count("rows_read", 0)
            if truncated:
                break
        if progress:
            progress({"files_done": i + 1, "files": len(frags), "rows_read": rows})
        if truncated:
            break
    raw = pa.Table.from_batches(batches, schema=pa.schema([dataset.schema.field(c) for c in cols])) if batches else \
        pa.schema([dataset.schema.field(c) for c in cols]).empty_table()
    if truncated and rows > p["max_rows"]:
        raw = raw.slice(0, p["max_rows"])
    mp = {k: v for k, v in found.items()}
    out, info = adapt_table(raw, mapping=mp, timestamp_unit=p["timestamp_unit"], naive_timezone=p["naive_timezone"],
                            refers_to=p["timestamp_refers_to"], interval=p["interval"], symbol=p["symbol"],
                            constants={k: p[k] for k in OPTIONAL if k in p and p[k] not in ("", None)})
    kept = post_filter(out, p)
    ctx.count("rows", kept.num_rows)
    info.update(rows_read=raw.num_rows, rows_kept=kept.num_rows, files=len(frags), pushdown=used, truncated=truncated,
                max_rows=p["max_rows"], columns_read=cols)
    return kept, info


def utc_now_iso() -> str:
    from datetime import datetime
    return datetime.now(timezone.utc).isoformat()
