"""Arrow types, shared helpers and path handling.

Conventions (see README):

* Tables, record batches and schemas are immutable: nodes never modify an input and pass
  results by reference. Zero-copy operations (select, rename, slice, concatenate) share the
  underlying buffers with their input.
* Wherever a table is expected a record batch is accepted (wrapped without copying).
"""
from __future__ import annotations

import os
from pathlib import Path

import pyarrow as pa

from quanta.sdk import FileRef, NodeError, Parameter, TypeDef

TABLE = "quanta.parquet.table"
BATCH = "quanta.parquet.batch"
SCHEMA = "quanta.parquet.schema"

PREVIEW_ROWS = 6
PREVIEW_CHARS = 1600


def cell(v, width: int = 24) -> str:
    s = "null" if v is None else (f"{v:.6g}" if isinstance(v, float) else str(v))
    return s if len(s) <= width else s[: width - 1] + "…"


def format_rows(t, n: int = PREVIEW_ROWS) -> str:
    """A small fixed-width text table of the first ``n`` rows."""
    names = list(t.schema.names)
    rows = t.slice(0, n).to_pylist() if names else []
    cols = [[cell(r.get(c)) for r in rows] for c in names]
    widths = [max([len(c)] + [len(x) for x in col]) for c, col in zip(names, cols)]
    lines = ["  ".join(c.ljust(w) for c, w in zip(names, widths))]
    lines += ["  ".join(col[i].ljust(w) for col, w in zip(cols, widths)) for i in range(len(rows))]
    return "\n".join(lines)


def _columns_meta(schema: pa.Schema) -> dict:
    return {"columns": list(schema.names), "types": {f.name: str(f.type) for f in schema}}


def _table_meta(t) -> dict:
    return {"rows": t.num_rows, **_columns_meta(t.schema), "nbytes": int(t.nbytes),
            "chunks": max((c.num_chunks for c in t.columns), default=0)}


def _batch_meta(b) -> dict:
    return {"rows": b.num_rows, **_columns_meta(b.schema), "nbytes": int(b.nbytes)}


def _preview(t) -> dict:
    head = f"{type(t).__name__} {t.num_rows} rows x {t.num_columns} columns, {int(t.nbytes):,} bytes"
    text = head + "\n" + format_rows(t)
    return {"kind": "text", "text": text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + " ..."}


def _ser_table(t) -> dict:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, t.schema) as w:
        w.write_table(t)
    return {"ipc": sink.getvalue().to_pybytes()}


def _des_table(d):
    raw = d["ipc"]
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("ipc: expected binary data")
    return pa.ipc.open_stream(pa.py_buffer(bytes(raw))).read_all()


def _des_batch(d):
    t = _des_table(d)
    return t.combine_chunks().to_batches()[0] if t.num_rows else pa.RecordBatch.from_pylist([], schema=t.schema)


TABLE_TYPE = TypeDef(
    TABLE, "Arrow table", "#ef6c00",
    "A pyarrow.Table: columnar data held in Arrow memory, passed by reference. Treat it as "
    "read-only; zero-copy operations share buffers with their input.",
    validator=lambda v: isinstance(v, pa.Table), metadata=_table_meta, preview=_preview,
    serialize=_ser_table, deserialize=_des_table)

BATCH_TYPE = TypeDef(
    BATCH, "Arrow record batch", "#f57c00",
    "A pyarrow.RecordBatch: one contiguous chunk of columnar data, the unit of streaming reads.",
    validator=lambda v: isinstance(v, pa.RecordBatch), metadata=_batch_meta, preview=_preview,
    serialize=lambda b: _ser_table(pa.Table.from_batches([b])), deserialize=_des_batch)


def _schema_meta(s) -> dict:
    return {"columns": list(s.names), "types": {f.name: str(f.type) for f in s},
            "nullable": {f.name: f.nullable for f in s},
            "metadata": {k.decode(): v.decode(errors="replace") for k, v in (s.metadata or {}).items()}}


def _schema_preview(s) -> dict:
    lines = [f"{f.name}: {f.type}{'' if f.nullable else ' not null'}" for f in s]
    return {"kind": "text", "text": f"Schema, {len(s)} columns\n" + "\n".join(lines)[:PREVIEW_CHARS]}


SCHEMA_TYPE = TypeDef(
    SCHEMA, "Arrow schema", "#ffa726",
    "A pyarrow.Schema: ordered, typed column definitions with optional key-value metadata.",
    validator=lambda v: isinstance(v, pa.Schema), metadata=_schema_meta, preview=_schema_preview,
    serialize=lambda s: {"schema": s.serialize().to_pybytes()},
    deserialize=lambda d: pa.ipc.read_schema(pa.py_buffer(bytes(d["schema"]))))


def as_table(v, name: str = "table") -> pa.Table:
    """A Table from a Table or RecordBatch (a batch is wrapped, not copied)."""
    if isinstance(v, pa.Table):
        return v
    if isinstance(v, pa.RecordBatch):
        return pa.Table.from_batches([v])
    raise NodeError(f"{name}: expected an Arrow table or record batch, got {type(v).__name__}")


def as_schema(v) -> pa.Schema:
    if isinstance(v, pa.Schema):
        return v
    if isinstance(v, (pa.Table, pa.RecordBatch)):
        return v.schema
    raise NodeError(f"expected an Arrow schema, table or record batch, got {type(v).__name__}")


def base_directory(ctx) -> Path:
    base = ((getattr(ctx, "settings", None) or {}).get("files") or {}).get("base_directory") if ctx else None
    return Path(os.path.expanduser(base)).resolve() if base else Path.cwd()


def resolve_path(value, ctx) -> Path:
    """``~`` expands; relative paths follow ``settings.files.base_directory`` like the files
    extension. Local paths only."""
    if isinstance(value, FileRef):
        value = value.path
    if not isinstance(value, str) or not value.strip():
        raise NodeError("path is empty")
    text = value.strip()
    if "://" in text and not text.lower().startswith("file://"):
        raise NodeError("only local paths are supported (no remote URLs)")
    p = Path(os.path.expanduser(text[7:] if text.lower().startswith("file://") else text))
    return p if p.is_absolute() else base_directory(ctx) / p


def name_list(text) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(c).strip() for c in text if str(c).strip()]
    return [c.strip() for c in str(text or "").split(",") if c.strip()]


def check_columns(schema: pa.Schema, names: list[str], what: str = "column") -> None:
    missing = [n for n in names if schema.get_field_index(n) < 0]
    if missing:
        raise NodeError(f"unknown {what}{'s' if len(missing) > 1 else ''}: {', '.join(missing)}; "
                        f"available: {', '.join(schema.names)}")


COLUMNS = Parameter("string", default="", description="comma-separated column names; empty = all")
