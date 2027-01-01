"""Schema adaptation: any Arrow table -> the canonical candle batch, explicitly and reversibly documented.

Nothing is guessed silently: every assumption (time zone of naive timestamps, epoch unit, timestamp
semantics shift, constant symbol, dropped columns) is returned in ``info['assumptions']``."""
from __future__ import annotations

import re

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import NodeError

from .model import OPTIONAL, PRICES, REQUIRED, TS, canonical_schema, interval_ns, interval_text, stamp

ALIASES = {
    "timestamp": ("timestamp", "ts", "time", "datetime", "date", "datetimeutc", "opentime", "t", "bartime", "timeutc"),
    "symbol": ("symbol", "ticker", "sym", "code", "instrument", "pair", "asset", "tickersymbol"),
    "open": ("open", "o", "openprice", "priceopen"),
    "high": ("high", "h", "highprice", "pricehigh"),
    "low": ("low", "l", "lowprice", "pricelow"),
    "close": ("close", "c", "closeprice", "priceclose"),
    "volume": ("volume", "vol", "v", "basevolume", "volumeshares"),
    "interval": ("interval", "timeframe", "granularity", "frequency"),
    "exchange": ("exchange", "venue", "market", "mic"),
    "currency": ("currency", "quotecurrency", "ccy"),
    "provider": ("provider", "source", "vendor"),
    "trade_count": ("tradecount", "trades", "numberoftrades", "numtrades", "ntrades", "count"),
    "adjustment": ("adjustment", "adjusted", "adjustmentstatus"),
    "instrument_id": ("instrumentid", "figi", "isin", "cusip", "permid"),
    "session": ("session", "tradingsession"),
    "complete": ("complete", "iscomplete", "closed", "final", "isfinal"),
}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def detect_mapping(names: list[str]) -> dict[str, str]:
    """canonical column -> source column, by case- and punctuation-insensitive aliases."""
    by_norm: dict[str, str] = {}
    for n in names:
        by_norm.setdefault(_norm(n), n)
    out: dict[str, str] = {}
    for canon, aliases in ALIASES.items():
        for a in aliases:
            if a in by_norm and by_norm[a] not in out.values():
                out[canon] = by_norm[a]
                break
    return out


def to_timestamp(col: pa.ChunkedArray, unit: str, naive_tz: str, notes: list[str]) -> pa.ChunkedArray:
    """UTC nanosecond timestamps from timestamps, dates, epoch numbers or ISO strings."""
    t = col.type
    try:
        if pa.types.is_timestamp(t):
            if t.tz is None:
                notes.append(f"naive timestamps interpreted as {naive_tz}")
                col = pc.assume_timezone(col, naive_tz, ambiguous="raise", nonexistent="raise")
            return col.cast(TS)
        if pa.types.is_date(t):
            notes.append(f"dates interpreted as midnight {naive_tz}")
            return pc.assume_timezone(col.cast(pa.timestamp("ns")), naive_tz, ambiguous="raise", nonexistent="raise").cast(TS)
        if pa.types.is_integer(t) or pa.types.is_floating(t):
            u = unit
            if u == "auto":
                mx = pc.max(pc.abs(col)).as_py()
                mx = 0 if mx is None else mx
                u = "s" if mx < 1e11 else "ms" if mx < 1e14 else "us" if mx < 1e17 else "ns"
                notes.append(f"epoch unit detected as '{u}' from magnitude; set timestamp_unit to pin it")
            per = {"s": 1_000_000_000, "ms": 1_000_000, "us": 1_000, "ns": 1}[u]
            ns = pc.multiply(col.cast(pa.float64() if pa.types.is_floating(t) else pa.int64()), per)
            return pc.round(ns).cast(pa.int64()).cast(pa.timestamp("ns")).cast(TS) if pa.types.is_floating(t) else \
                ns.cast(pa.int64()).cast(TS)
        if pa.types.is_string(t) or pa.types.is_large_string(t):
            try:
                return col.cast(TS)
            except pa.ArrowInvalid:
                pass
            naive = col.cast(pa.timestamp("ns"))
            notes.append(f"timestamp strings without an offset interpreted as {naive_tz}")
            return pc.assume_timezone(naive, naive_tz, ambiguous="raise", nonexistent="raise").cast(TS)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as e:
        raise NodeError(f"timestamp: cannot convert column of type {t} ({e})") from None
    raise NodeError(f"timestamp: unsupported column type {t}")


def _to_float(col: pa.ChunkedArray, name: str) -> pa.ChunkedArray:
    try:
        if pa.types.is_float64(col.type):
            return col
        return col.cast(pa.float64())
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as e:
        raise NodeError(f"{name}: cannot convert {col.type} to float64 ({e})") from None


def adapt_table(t: pa.Table, *, mapping: dict | None = None, timestamp_unit: str = "auto", naive_timezone: str = "UTC",
                refers_to: str = "start", interval: str = "", symbol: str = "", keep_extra: bool = False,
                constants: dict | None = None) -> tuple[pa.Table, dict]:
    notes: list[str] = []
    names = t.schema.names
    explicit = {k: v for k, v in (mapping or {}).items() if v}
    for k, v in explicit.items():
        if k not in REQUIRED and k not in OPTIONAL:
            raise NodeError(f"mapping: '{k}' is not a candle column; candle columns are {list(REQUIRED) + list(OPTIONAL)}")
        if v not in names:
            raise NodeError(f"mapping: source column '{v}' (for {k}) does not exist; available: {names}")
    found = {**detect_mapping(names), **explicit}
    consts = dict(constants or {})
    if symbol:
        consts.setdefault("symbol", symbol)
    if interval:
        consts.setdefault("interval", interval)
    missing = [c for c in REQUIRED if c not in found and c not in consts]
    if missing:
        raise NodeError(f"cannot find source columns for {missing}; source columns are {names}. "
                        "Set the mapping (candle column -> source column) or a constant (e.g. symbol) explicitly")
    cols: dict[str, pa.ChunkedArray | pa.Array] = {}
    n = t.num_rows
    ts = to_timestamp(t.column(found["timestamp"]), timestamp_unit, naive_timezone, notes)
    iv = consts.get("interval")
    if refers_to == "end":
        ivs = iv
        if not ivs and "interval" in found:
            distinct = pc.unique(t.column(found["interval"])).to_pylist()
            if len(distinct) == 1:
                ivs = distinct[0]
        if not ivs:
            raise NodeError("timestamps refer to the END of the interval: set interval (e.g. 1m) so they can be shifted "
                            "to the interval start")
        shift = interval_ns(ivs)
        ts = pa.chunked_array([pa.array(c.cast(pa.int64()).to_numpy(zero_copy_only=False) - shift, pa.int64()).cast(TS)
                               for c in ts.chunks], TS)
        notes.append(f"timestamps shifted from interval END to interval START by {interval_text(shift)}")
    cols["timestamp"] = ts
    if "symbol" in found:
        cols["symbol"] = t.column(found["symbol"]).cast(pa.string())
    else:
        cols["symbol"] = pa.chunked_array([pa.array([consts["symbol"]] * n, pa.string())])
        notes.append(f"symbol is the constant '{consts['symbol']}' for all rows")
    for k in PRICES + ("volume",):
        cols[k] = _to_float(t.column(found[k]), k) if k in found else pa.chunked_array([pa.array([float(consts[k])] * n)])
    extras = []
    for k, typ in OPTIONAL.items():
        if k in found:
            col = t.column(found[k])
            if k == "adjustment" and pa.types.is_boolean(col.type):
                col = pc.if_else(col, "adjusted", "none")
                notes.append("adjustment: boolean source mapped to 'adjusted' / 'none'")
            try:
                cols[k] = col.cast(typ)
            except (pa.ArrowInvalid, pa.ArrowNotImplementedError) as e:
                raise NodeError(f"{k}: cannot convert {col.type} to {typ} ({e})") from None
            extras.append(k)
        elif k in consts and consts[k] not in (None, ""):
            cols[k] = pa.chunked_array([pa.array([consts[k]] * n, typ)])
            extras.append(k)
    used = set(found.values())
    dropped = [c for c in names if c not in used]
    schema_fields = [pa.field(k, cols[k].type) for k in list(REQUIRED) + extras]
    if keep_extra:
        for c in dropped:
            cols[c] = t.column(c)
            schema_fields.append(pa.field(c, t.schema.field(c).type))
        dropped = []
    out = pa.table(cols, schema=pa.schema(schema_fields))
    out = stamp(out, "start")
    info = {"mapping": {k: found.get(k) for k in list(REQUIRED) + extras if k in found},
            "constants": {k: v for k, v in consts.items() if k not in found},
            "assumptions": notes, "dropped_columns": dropped, "rows": n, "timestamp_refers_to_in": refers_to}
    return out, info
