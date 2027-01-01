"""The candle data model: one Candle, the columnar Candle Batch and the Candle Series.

TIMESTAMP SEMANTICS (the one rule everything else follows)
    ``timestamp`` is the START of the candle's interval, in UTC, and the interval is
    half-open: ``[timestamp, timestamp + interval)``. A 1-minute candle stamped 09:30:00 covers
    09:30:00 up to, not including, 09:31:00 and is only known (complete) at 09:31:00. Sources
    that stamp the END of the interval must be shifted by Schema Adapter (``timestamp_refers_to
    = end``); that is explicit and recorded in the schema metadata.

INSTRUMENTS
    A symbol is not an identity: tickers are reused, renamed and listed on several venues.
    The instrument key of a row is ``instrument_id`` when present, else ``symbol``. Every
    per-instrument operation (validation, gaps, aggregation, later feature state) uses that key.

NO FABRICATED DATA
    Nothing in this extension forward-fills, interpolates or invents a candle. Missing candles
    are reported, never repaired.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import NodeError, TypeDef

CANDLE = "quanta.marketdata.candle"
CANDLES = "quanta.marketdata.candles"
SERIES = "quanta.marketdata.series"
PARQUET_TABLE = "quanta.parquet.table"

TS = pa.timestamp("ns", "UTC")
REQUIRED = ("timestamp", "symbol", "open", "high", "low", "close", "volume")
PRICES = ("open", "high", "low", "close")
OPTIONAL = {
    "interval": pa.string(), "exchange": pa.string(), "currency": pa.string(), "provider": pa.string(),
    "trade_count": pa.int64(), "adjustment": pa.string(), "instrument_id": pa.string(),
    "session": pa.string(), "complete": pa.bool_(),
}
OPTIONAL_DOC = {
    "interval": "interval length, e.g. 1m, 5m, 1h, 1d", "exchange": "venue or market", "currency": "quote currency",
    "provider": "data provider or dataset", "trade_count": "number of trades in the interval",
    "adjustment": "none | split | split_dividend | unknown (how prices are adjusted)",
    "instrument_id": "stable instrument identifier (FIGI, ISIN, exchange id ...)",
    "session": "regular | pre | post | overnight", "complete": "false while the interval is still open",
}
META_SEMANTICS = b"quanta.marketdata.timestamp_refers_to"
META_VERSION = b"quanta.marketdata.version"
VERSION = "1"

_INTERVAL = re.compile(r"^\s*(\d+)\s*(s|sec|m|min|h|d|w)\s*$", re.I)
_UNIT_NS = {"s": 10**9, "sec": 10**9, "m": 60 * 10**9, "min": 60 * 10**9, "h": 3600 * 10**9,
            "d": 86400 * 10**9, "w": 7 * 86400 * 10**9}


def interval_ns(text) -> int:
    """'30s', '1m', '15min', '4h', '1d', '1w' -> nanoseconds. Months and years are not fixed lengths."""
    if isinstance(text, (int, float)) and not isinstance(text, bool) and text > 0:
        return int(text * 1e9)
    m = _INTERVAL.match(str(text or ""))
    if not m:
        raise NodeError(f"interval '{text}' is not understood; use a number and a unit, e.g. 30s, 1m, 15min, 4h, 1d, 1w "
                        "(months and years are not fixed-length intervals)")
    n = int(m.group(1))
    if n <= 0:
        raise NodeError("interval must be positive")
    return n * _UNIT_NS[m.group(2).lower()]


def interval_text(ns: int) -> str:
    for unit, size in (("w", 7 * 86400 * 10**9), ("d", 86400 * 10**9), ("h", 3600 * 10**9), ("m", 60 * 10**9), ("s", 10**9)):
        if ns % size == 0:
            return f"{ns // size}{unit}"
    return f"{ns}ns"


# ----- one candle ---------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Candle:
    """One candle; the same type whether it comes from a file or a live feed. ``timestamp`` is the
    START of the interval (timezone-aware UTC)."""
    timestamp: datetime
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    interval: str | None = None
    exchange: str | None = None
    currency: str | None = None
    provider: str | None = None
    trade_count: int | None = None
    adjustment: str | None = None
    instrument_id: str | None = None
    session: str | None = None
    complete: bool | None = None

    @property
    def key(self) -> str:
        """The instrument key: the instrument id when known, else the symbol."""
        return self.instrument_id or self.symbol

    @property
    def end(self) -> datetime | None:
        """Start + interval (None when the interval is unknown)."""
        return self.timestamp + timedelta(microseconds=interval_ns(self.interval) / 1000) if self.interval else None

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def utc(value, *, naive_tz: str = "UTC") -> datetime:
    """A timezone-aware UTC datetime from a datetime, an ISO string or epoch seconds/ms/us/ns."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        mag = abs(value)
        per_sec = 1 if mag < 1e11 else 1e3 if mag < 1e14 else 1e6 if mag < 1e17 else 1e9  # s, ms, us, ns
        return datetime.fromtimestamp(0, timezone.utc) + timedelta(microseconds=value / per_sec * 1e6)
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise NodeError(f"timestamp '{value}' is not ISO 8601") from None
    elif hasattr(value, "to_pydatetime"):
        dt = value.to_pydatetime()
    else:
        raise NodeError(f"timestamp: cannot use {type(value).__name__}")
    if dt.tzinfo is None:
        from zoneinfo import ZoneInfo
        dt = dt.replace(tzinfo=ZoneInfo(naive_tz))
    return dt.astimezone(timezone.utc)


def make_candle(**kw) -> Candle:
    kw["timestamp"] = utc(kw["timestamp"])
    for k in PRICES + ("volume",):
        v = kw[k]
        if isinstance(v, bool) or not isinstance(v, (int, float, np.floating, np.integer)):
            raise NodeError(f"{k}: a number is required, got {type(v).__name__}")
        kw[k] = float(v)
    if not isinstance(kw["symbol"], str) or not kw["symbol"]:
        raise NodeError("symbol: a non-empty string is required")
    return Candle(**kw)


def candle_check(c: Candle) -> list[str]:
    """Reasons the candle is not a well-formed price bar (empty = fine)."""
    bad = []
    vals = [c.open, c.high, c.low, c.close, c.volume]
    if not all(math.isfinite(v) for v in vals):
        return ["non-finite value"]
    if min(c.open, c.high, c.low, c.close) <= 0:
        bad.append("non-positive price")
    if c.volume < 0:
        bad.append("negative volume")
    if c.high < c.low:
        bad.append("high < low")
    elif not (c.low <= c.open <= c.high and c.low <= c.close <= c.high):
        bad.append("open or close outside [low, high]")
    return bad


# ----- columnar batch -----------------------------------------------------------------------------

def canonical_schema(with_optional=()) -> pa.Schema:
    fs = [pa.field("timestamp", TS), pa.field("symbol", pa.string())] + [pa.field(k, pa.float64()) for k in PRICES + ("volume",)]
    fs += [pa.field(k, OPTIONAL[k]) for k in with_optional]
    return pa.schema(fs, metadata={META_SEMANTICS: b"start", META_VERSION: VERSION.encode()})


def is_candles(v) -> bool:
    if not isinstance(v, pa.Table):
        return False
    s = v.schema
    try:
        if not (pa.types.is_timestamp(s.field("timestamp").type) and s.field("timestamp").type.tz is not None):
            return False
        if not pa.types.is_string(s.field("symbol").type) and not pa.types.is_large_string(s.field("symbol").type) \
                and not pa.types.is_dictionary(s.field("symbol").type):
            return False
        return all(pa.types.is_floating(s.field(k).type) for k in PRICES + ("volume",))
    except KeyError:
        return False


def require_candles(v, what="candles") -> pa.Table:
    """The candle batch as a Table; a RecordBatch is wrapped. Errors name what is wrong."""
    if isinstance(v, pa.RecordBatch):
        v = pa.Table.from_batches([v])
    if not isinstance(v, pa.Table):
        raise NodeError(f"{what}: expected a candle batch (Arrow table), got {type(v).__name__}")
    if not is_candles(v):
        missing = [c for c in REQUIRED if c not in v.schema.names]
        if missing:
            raise NodeError(f"{what}: not a candle batch, missing columns {missing}; use Candle Schema Adapter to map a source table")
        raise NodeError(f"{what}: columns have the wrong types (timestamp must be timestamp with a time zone, symbol a string, "
                        f"prices and volume floating point); got {dict((f.name, str(f.type)) for f in v.schema)}; use Candle Schema Adapter")
    return v


def timestamps_ns(t: pa.Table) -> np.ndarray:
    """int64 UTC nanoseconds since the epoch; a null timestamp becomes the int64 minimum."""
    col = t.column("timestamp")
    if col.type.unit != "ns":
        col = col.cast(TS)
    ints = col.cast(pa.int64())
    if ints.null_count:
        ints = ints.fill_null(np.iinfo("int64").min)
    return ints.combine_chunks().to_numpy(zero_copy_only=False)


def float_column(t: pa.Table, name: str) -> np.ndarray:
    col = t.column(name)
    if col.num_chunks == 1 and col.null_count == 0:
        return col.chunk(0).to_numpy(zero_copy_only=True)
    return col.fill_null(float("nan")).to_numpy()


def instrument_codes(t: pa.Table) -> tuple[np.ndarray, list[str]]:
    """Integer code per row for the instrument key, and the keys in code order; rows with no key get -1."""
    names = t.schema.names
    if "instrument_id" in names:
        key = pc.coalesce(t.column("instrument_id").cast(pa.string()), t.column("symbol").cast(pa.string()))
    else:
        key = t.column("symbol").cast(pa.string())
    enc = key.combine_chunks().dictionary_encode()
    codes = enc.indices.fill_null(-1).to_numpy(zero_copy_only=False).astype(np.int64)
    return codes, [str(x) for x in enc.dictionary.to_pylist()]


def stamp(t: pa.Table, semantics: str = "start", **extra) -> pa.Table:
    md = dict(t.schema.metadata or {})
    md[META_SEMANTICS] = semantics.encode()
    md[META_VERSION] = VERSION.encode()
    for k, v in extra.items():
        md[f"quanta.marketdata.{k}".encode()] = str(v).encode()
    return t.replace_schema_metadata(md)


def semantics_of(t: pa.Table) -> str:
    return (t.schema.metadata or {}).get(META_SEMANTICS, b"start").decode()


def batch_meta(t) -> dict:
    n = t.num_rows
    out = {"rows": n, "columns": list(t.schema.names), "nbytes": int(t.nbytes),
           "timestamp_refers_to": semantics_of(t), "optional": [c for c in t.schema.names if c in OPTIONAL]}
    if n and "timestamp" in t.schema.names:
        mm = pc.min_max(t.column("timestamp"))
        out["first"], out["last"] = str(mm["min"].as_py()), str(mm["max"].as_py())
        codes, keys = instrument_codes(t)
        out["instruments"] = len(keys)
    return out


def _preview_text(t) -> dict:
    n = t.num_rows
    head = f"Candle batch: {n:,} rows, {t.num_columns} columns"
    if n:
        m = batch_meta(t)
        head += f", {m.get('instruments', '?')} instrument(s)\n{m.get('first')} .. {m.get('last')} (UTC, interval start)"
    rows = t.slice(0, 6).to_pylist()
    lines = [", ".join(f"{k}={v:.6g}" if isinstance(v, float) else f"{k}={v}" for k, v in r.items() if k in REQUIRED) for r in rows]
    return {"kind": "text", "text": (head + "\n" + "\n".join(lines))[:1600]}


def _ser_table(t) -> dict:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, t.schema) as w:
        w.write_table(t)
    return {"ipc": sink.getvalue().to_pybytes()}


def _des_table(d):
    return pa.ipc.open_stream(pa.py_buffer(bytes(d["ipc"]))).read_all()


# ----- series ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class CandleSeries:
    """The candles of ONE instrument, sorted by timestamp with no duplicate timestamps: what an
    indicator or a model reads. Built by Candle Series from a batch; ``table`` is a view of it."""
    table: pa.Table
    key: str
    interval: str | None = None
    symbol: str = ""
    meta: dict = field(default_factory=dict)

    def __len__(self):
        return self.table.num_rows

    @property
    def start(self):
        return self.table.column("timestamp")[0].as_py() if len(self) else None

    @property
    def end(self):
        return self.table.column("timestamp")[len(self) - 1].as_py() if len(self) else None


def _series_meta(s: CandleSeries) -> dict:
    return {"key": s.key, "symbol": s.symbol, "interval": s.interval, "rows": len(s),
            "first": str(s.start), "last": str(s.end), "timestamp_refers_to": semantics_of(s.table)}


def _series_preview(s: CandleSeries) -> dict:
    return {"kind": "text", "text": f"Candle series {s.key} ({s.interval or 'interval unknown'}): {len(s):,} candles\n{s.start} .. {s.end}"}


def _ser_series(s: CandleSeries) -> dict:
    return {"table": _ser_table(s.table), "key": s.key, "interval": s.interval, "symbol": s.symbol}


def _des_series(d) -> CandleSeries:
    return CandleSeries(_des_table(d["table"]), d["key"], d.get("interval"), d.get("symbol", ""))


def _ser_candle(c: Candle) -> dict:
    return {**c.to_dict(), "timestamp": c.timestamp.isoformat()}


def _candle_preview(c: Candle) -> dict:
    return {"kind": "text", "text": f"{c.symbol} {c.timestamp.isoformat()} O {c.open:.6g} H {c.high:.6g} "
                                    f"L {c.low:.6g} C {c.close:.6g} V {c.volume:.6g}"}


CANDLE_TYPE = TypeDef(
    CANDLE, "Candle", "#00897b",
    "One OHLCV candle: timestamp (UTC, START of the interval), symbol, open, high, low, close, volume and optional "
    "metadata (interval, exchange, currency, provider, trade count, adjustment, instrument id, session, completion). "
    "The same type for historical and live sources.",
    validator=lambda v: isinstance(v, Candle),
    metadata=lambda c: {"symbol": c.symbol, "timestamp": c.timestamp.isoformat(), "interval": c.interval, "key": c.key},
    preview=_candle_preview, serialize=_ser_candle, deserialize=lambda d: make_candle(**d))

CANDLES_TYPE = TypeDef(
    CANDLES, "Candle batch", "#00695c",
    "Columnar candles (Arrow table): timestamp[ns, UTC] = interval start, symbol, open, high, low, close, volume "
    "(float64) plus optional metadata columns. Rows of several instruments may be mixed; the instrument key is "
    "instrument_id when present, else symbol. Treat as read-only.",
    validator=is_candles, metadata=batch_meta, preview=_preview_text, serialize=_ser_table, deserialize=_des_table)

SERIES_TYPE = TypeDef(
    SERIES, "Candle series", "#004d40",
    "The candles of one instrument: sorted, one per timestamp, carrying the instrument key and interval.",
    validator=lambda v: isinstance(v, CandleSeries), metadata=_series_meta, preview=_series_preview,
    serialize=_ser_series, deserialize=_des_series)


def batch_from_candles(candles: list[Candle]) -> pa.Table:
    if not candles:
        return canonical_schema().empty_table()
    opt = [k for k in OPTIONAL if any(getattr(c, k) is not None for c in candles)]
    cols: dict[str, Any] = {
        "timestamp": pa.array([c.timestamp for c in candles], TS), "symbol": pa.array([c.symbol for c in candles], pa.string())}
    for k in PRICES + ("volume",):
        cols[k] = pa.array([c.__getattribute__(k) for c in candles], pa.float64())
    for k in opt:
        cols[k] = pa.array([getattr(c, k) for c in candles], OPTIONAL[k])
    return pa.table(cols, schema=canonical_schema(opt))


def row_candle(t: pa.Table, i: int) -> Candle:
    r = {name: t.column(name)[i].as_py() for name in t.schema.names if name in REQUIRED or name in OPTIONAL}
    r["timestamp"] = utc(r["timestamp"])
    return Candle(**r)
