"""Conversions between Arrow tables, NumPy arrays and Python records."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .io import arrow_errors
from .types import COLUMNS, SCHEMA, TABLE, as_table, check_columns, name_list

CAT = "Data/Parquet/Convert"


def column_to_numpy(col: pa.ChunkedArray, nulls: str, fill: float) -> tuple[np.ndarray, bool]:
    """(array, copied). Zero-copy (a read-only view of the Arrow buffer) when the column is one
    chunk of a fixed-width type without nulls; otherwise the data is copied: several chunks
    are combined, nulls become NaN/fill, and booleans and strings are unpacked."""
    copied = False
    if col.null_count:
        if nulls == "error":
            raise NodeError(f"a column has {col.null_count} null values; set nulls to nan or fill")
        if nulls == "fill":
            col = pc.fill_null(col, pa.scalar(fill).cast(col.type, safe=False))
        copied = True
    if col.num_chunks == 1:
        arr = col.chunk(0)
    elif col.num_chunks == 0:
        arr = pa.array([], col.type)
    else:
        arr = col.combine_chunks()
        copied = True
        if isinstance(arr, pa.ChunkedArray):
            arr = arr.chunk(0) if arr.num_chunks else pa.array([], col.type)
    try:
        return arr.to_numpy(zero_copy_only=True), copied
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return arr.to_numpy(zero_copy_only=False), True


class TableToNumpy(Node):
    """Columns of a table as NumPy arrays. ``columns`` (a dictionary name -> 1-D array) never
    copies a column that is a single chunk without nulls: the array is a read-only view of the
    Arrow buffer. ``array`` stacks the selected columns into one [rows, columns] matrix of a
    common dtype; with one column that is a reshaped view (no copy), with several columns the
    data must be copied, because Arrow stores each column separately. Copies are also made for
    multi-chunk columns, nulls (they become NaN, or ``fill``; integers turn to float64),
    booleans and strings. ``copied`` says whether any copy happened. Timestamps become
    datetime64 of the column's unit. Non-numeric columns are refused unless ``allow_objects``."""
    identifier = "quanta.parquet.to_numpy"
    display_name = "Table to NumPy"
    category = CAT
    inputs = {"table": Input(TABLE)}
    outputs = {"array": Output("core.any", "[rows, columns] matrix (or 1-D with one column and squeeze)"),
               "columns": Output("core.dict", "column name -> 1-D array"), "names": Output("core.list"),
               "copied": Output("core.bool")}
    parameters = {"columns": COLUMNS,
                  "matrix": Parameter("bool", default=True, description="also build the stacked matrix (copies when several columns)"),
                  "dtype": Parameter("string", default="", description="matrix dtype, e.g. float32; empty = common type"),
                  "squeeze": Parameter("bool", default=False, description="one column: 1-D instead of [rows, 1]"),
                  "nulls": Parameter("choice", default="nan", choices=("nan", "fill", "error")),
                  "fill": Parameter("float", default=0.0),
                  "allow_objects": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        p, t = self.parameters, as_table(inputs["table"])
        names = name_list(p["columns"]) or list(t.schema.names)
        check_columns(t.schema, names)
        cols, copied = {}, False
        for n in names:
            col = t.column(n)
            ty = col.type
            if not p["allow_objects"] and not (pa.types.is_integer(ty) or pa.types.is_floating(ty) or
                                               pa.types.is_boolean(ty) or pa.types.is_timestamp(ty) or
                                               pa.types.is_date(ty) or pa.types.is_time(ty) or
                                               pa.types.is_duration(ty)):
                raise NodeError(f"column '{n}' has type {ty}; only numeric, boolean and time columns convert "
                                "(set allow_objects for an object array)")
            with arrow_errors("to numpy"):
                a, c = column_to_numpy(col, p["nulls"], p["fill"])
            cols[n] = a
            copied = copied or c
        out = None
        if p["matrix"]:
            dtype = np.dtype(p["dtype"]) if p["dtype"] else None
            if len(cols) == 1:
                a = next(iter(cols.values()))
                a = a.astype(dtype) if dtype is not None and a.dtype != dtype else a
                copied = copied or (dtype is not None and a.dtype != dtype)
                out = a if p["squeeze"] else a.reshape(-1, 1)
            else:
                try:
                    common = dtype or np.result_type(*cols.values())
                except TypeError as e:
                    raise NodeError(f"the columns have no common dtype ({e}); set dtype or select fewer columns") from None
                out = np.empty((t.num_rows, len(cols)), dtype=common)
                for j, a in enumerate(cols.values()):
                    out[:, j] = a
                copied = True
        ctx.count("copies" if copied else "zero_copy")
        return {"array": out, "columns": cols, "names": names, "copied": copied}


class NumpyToTable(Node):
    """Builds a table from a NumPy array or a dictionary of arrays. A 1-D contiguous array of
    a primitive dtype becomes a column without copying (the table references the array's
    memory, so do not modify the array afterwards). A 2-D array becomes one column per matrix
    column; columns of a C-ordered matrix are strided, so each is copied once. ``nan_as_null``
    turns NaN into nulls (copies). datetime64 arrays become timestamp columns."""
    identifier = "quanta.parquet.from_numpy"
    display_name = "NumPy to Table"
    category = CAT
    inputs = {"array": Input("core.any", "a NumPy array or a dict of arrays")}
    outputs = {"table": Output(TABLE), "copied": Output("core.bool")}
    parameters = {"names": Parameter("string", default="", description="comma-separated column names; default c0, c1, ..."),
                  "nan_as_null": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        v, p = inputs["array"], self.parameters
        names = name_list(p["names"])
        if isinstance(v, dict):
            cols = {str(k): np.asarray(a) for k, a in v.items()}
            if names:
                if len(names) != len(cols):
                    raise NodeError(f"{len(names)} names for {len(cols)} columns")
                cols = dict(zip(names, cols.values()))
        else:
            a = np.asarray(v)
            if a.ndim == 1:
                cols = {(names[0] if names else "c0"): a}
            elif a.ndim == 2:
                if names and len(names) != a.shape[1]:
                    raise NodeError(f"{len(names)} names for {a.shape[1]} columns")
                cols = {(names[j] if names else f"c{j}"): a[:, j] for j in range(a.shape[1])}
            else:
                raise NodeError(f"expected a 1-D or 2-D array, got {a.ndim} dimensions")
        arrays, copied = [], False
        with arrow_errors("from numpy"):
            for name, a in cols.items():
                if a.ndim != 1:
                    raise NodeError(f"column '{name}' is {a.ndim}-dimensional")
                copied = copied or not a.flags.c_contiguous or a.dtype.kind not in "iufM" or p["nan_as_null"]
                arrays.append(pa.array(a, from_pandas=p["nan_as_null"]))
        return {"table": pa.Table.from_arrays(arrays, names=list(cols)), "copied": copied}


def _time_value(v, mode: str):
    if isinstance(v, dt.datetime):
        return v.isoformat() if mode == "iso" else int(v.timestamp() * 1e9)
    return v


class TableToRecords(Node):
    """Python records: a list of dictionaries, one per row (``orient = rows``), or a dictionary
    of lists (``columns``). Creates Python objects for every value; that is slow and large for
    big tables, so ``limit`` (default 10 000; 0 = all) caps the rows. ``timestamps`` keeps
    datetime objects, or gives ISO-8601 text or epoch nanoseconds."""
    identifier = "quanta.parquet.to_records"
    display_name = "Table to Records"
    category = CAT
    inputs = {"table": Input(TABLE)}
    outputs = {"records": Output("core.any"), "rows": Output("core.int"), "truncated": Output("core.bool")}
    parameters = {"columns": COLUMNS,
                  "limit": Parameter("int", default=10_000, minimum=0),
                  "orient": Parameter("choice", default="rows", choices=("rows", "columns")),
                  "timestamps": Parameter("choice", default="python", choices=("python", "iso", "epoch_ns"))}

    def process(self, inputs, ctx):
        p, t = self.parameters, as_table(inputs["table"])
        names = name_list(p["columns"])
        if names:
            check_columns(t.schema, names)
            t = t.select(names)
        cut = bool(p["limit"]) and t.num_rows > p["limit"]
        if cut:
            t = t.slice(0, p["limit"])
        with arrow_errors("to records"):
            data = t.to_pylist() if p["orient"] == "rows" else t.to_pydict()
        if p["timestamps"] != "python":
            if p["orient"] == "rows":
                data = [{k: _time_value(v, p["timestamps"]) for k, v in r.items()} for r in data]
            else:
                data = {k: [_time_value(v, p["timestamps"]) for v in col] for k, col in data.items()}
        return {"records": data, "rows": t.num_rows, "truncated": cut}


class RecordsToTable(Node):
    """Builds a table from a list of dictionaries (rows) or a dictionary of lists (columns).
    Types are inferred from the values unless a ``schema`` is connected (then values are
    converted to it and missing keys become null). All values are copied into Arrow memory."""
    identifier = "quanta.parquet.from_records"
    display_name = "Records to Table"
    category = CAT
    inputs = {"records": Input("core.any", "list of dicts or dict of lists"),
              "schema": Input(SCHEMA, "column types to enforce", optional=True)}
    outputs = {"table": Output(TABLE), "rows": Output("core.int")}
    parameters = {}

    def process(self, inputs, ctx):
        v, schema = inputs["records"], inputs.get("schema")
        with arrow_errors("from records"):
            if isinstance(v, dict):
                t = pa.Table.from_pydict(v, schema=schema)
            elif isinstance(v, (list, tuple)):
                if not v and schema is None:
                    t = pa.table({})
                elif all(isinstance(r, dict) for r in v):
                    t = pa.Table.from_pylist(list(v), schema=schema)
                else:
                    raise NodeError("records must be dictionaries")
            else:
                raise NodeError(f"expected a list of dictionaries or a dictionary of lists, got {type(v).__name__}")
        return {"table": t, "rows": t.num_rows}


CONVERT_NODES = [TableToNumpy, NumpyToTable, TableToRecords, RecordsToTable]
