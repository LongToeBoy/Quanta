"""Table operations on Arrow tables. Select, rename, slice and concatenate share buffers with
their input (no data is copied); filter and sort build new arrays."""
from __future__ import annotations

import json

import pyarrow as pa
import pyarrow.compute as pc

from quanta.sdk import EventInput, Input, Node, NodeError, Output, Parameter

from .expr import compile_filter
from .io import arrow_errors
from .types import (COLUMNS, SCHEMA, TABLE, as_schema, as_table, check_columns, cell, format_rows, name_list)

CAT = "Data/Parquet/Table"
ANY = "core.any"


class TableColumnSelect(Node):
    """Keeps (or, with ``mode = drop``, removes) the listed columns, in the listed order.
    Zero-copy. A missing column is an error unless ``ignore_missing``."""
    identifier = "quanta.parquet.select"
    display_name = "Table Column Select"
    category = CAT
    inputs = {"table": Input(TABLE), "columns": Input("core.list", "overrides the columns parameter", optional=True)}
    outputs = {"table": Output(TABLE), "columns": Output("core.list")}
    parameters = {"columns": COLUMNS,
                  "mode": Parameter("choice", default="keep", choices=("keep", "drop")),
                  "ignore_missing": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        p, t = self.parameters, as_table(inputs["table"])
        names = name_list(inputs.get("columns") or p["columns"])
        if p["ignore_missing"]:
            names = [n for n in names if t.schema.get_field_index(n) >= 0]
        else:
            check_columns(t.schema, names)
        if p["mode"] == "drop":
            gone = set(names)
            names = [n for n in t.schema.names if n not in gone]
        elif not names:
            raise NodeError("select: no columns listed (use mode = drop to remove columns)")
        out = t.select(names)
        return {"table": out, "columns": out.schema.names}


class TableColumnRename(Node):
    """Renames columns from a mapping ``{"old": "new"}`` (parameter or input). Zero-copy.
    ``strict`` fails on an unknown old name; otherwise it is ignored. Resulting names must be
    unique."""
    identifier = "quanta.parquet.rename"
    display_name = "Table Column Rename"
    category = CAT
    inputs = {"table": Input(TABLE), "mapping": Input("core.dict", "overrides the mapping parameter", optional=True)}
    outputs = {"table": Output(TABLE), "columns": Output("core.list")}
    parameters = {"mapping": Parameter("json", default={}, description='{"old name": "new name"}'),
                  "strict": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        p, t = self.parameters, as_table(inputs["table"])
        m = inputs.get("mapping") if inputs.get("mapping") is not None else p["mapping"]
        if not isinstance(m, dict):
            raise NodeError("rename: the mapping must be an object {old: new}")
        if p["strict"]:
            check_columns(t.schema, [str(k) for k in m])
        names = [str(m.get(n, n)) for n in t.schema.names]
        if len(set(names)) != len(names):
            dup = sorted({n for n in names if names.count(n) > 1})
            raise NodeError(f"rename: duplicate column names: {', '.join(dup)}")
        out = t.rename_columns(names)
        return {"table": out, "columns": names}


class TableFilter(Node):
    """Keeps the rows where the expression is true (null counts as false). The expression
    language is the one of the readers: comparisons, ``in [..]``, ``between``, ``is null``,
    ``and``, ``or``, ``not``. New arrays are built for the surviving rows."""
    identifier = "quanta.parquet.filter"
    display_name = "Table Filter"
    category = CAT
    inputs = {"table": Input(TABLE), "expression": Input("core.string", "overrides the expression parameter", optional=True)}
    outputs = {"table": Output(TABLE), "kept": Output("core.int"), "dropped": Output("core.int")}
    parameters = {"expression": Parameter("string", default="", description="e.g. volume > 0 and symbol == 'AAPL'")}

    def process(self, inputs, ctx):
        t = as_table(inputs["table"])
        text = inputs.get("expression") if inputs.get("expression") is not None else self.parameters["expression"]
        with arrow_errors("filter"):
            expr = compile_filter(text, t.schema)
            out = t if expr is None else t.filter(expr)
        return {"table": out, "kept": out.num_rows, "dropped": t.num_rows - out.num_rows}


class TableSlice(Node):
    """Rows ``offset`` to ``offset + length`` (``length`` 0 = to the end; a negative offset counts
    from the end). Zero-copy."""
    identifier = "quanta.parquet.slice"
    display_name = "Table Slice"
    category = CAT
    inputs = {"table": Input(TABLE)}
    outputs = {"table": Output(TABLE), "rows": Output("core.int")}
    parameters = {"offset": Parameter("int", default=0), "length": Parameter("int", default=0, minimum=0)}

    def process(self, inputs, ctx):
        p, t = self.parameters, as_table(inputs["table"])
        off = p["offset"] + t.num_rows if p["offset"] < 0 else p["offset"]
        off = max(0, min(off, t.num_rows))
        out = t.slice(off, p["length"] or None)
        return {"table": out, "rows": out.num_rows}


class TableSort(Node):
    """Stable sort by the listed keys: ``"symbol, timestamp desc"`` (ascending unless ``desc``).
    Builds a permutation and takes the rows, so the result is a new table."""
    identifier = "quanta.parquet.sort"
    display_name = "Table Sort"
    category = CAT
    inputs = {"table": Input(TABLE)}
    outputs = {"table": Output(TABLE), "was_sorted": Output("core.bool", "the input already had this order")}
    parameters = {"keys": Parameter("string", default="", description="comma-separated columns, each optionally followed by asc or desc"),
                  "nulls": Parameter("choice", default="at_end", choices=("at_end", "at_start"))}

    def process(self, inputs, ctx):
        t = as_table(inputs["table"])
        keys = []
        for part in name_list(self.parameters["keys"]):
            bits = part.rsplit(None, 1)
            if len(bits) == 2 and bits[1].lower() in ("asc", "desc", "ascending", "descending"):
                keys.append((bits[0], "descending" if bits[1].lower().startswith("d") else "ascending"))
            else:
                keys.append((part, "ascending"))
        if not keys:
            raise NodeError("sort: no keys")
        check_columns(t.schema, [k for k, _ in keys], "sort key")
        with arrow_errors("sort"):
            place = self.parameters["nulls"]
            try:  # pyarrow 25+: null placement per key
                idx = pc.sort_indices(t, sort_keys=[(k, o, place) for k, o in keys])
            except (TypeError, ValueError, pa.ArrowInvalid):
                idx = pc.sort_indices(t, sort_keys=keys, null_placement=place)
            ident = pc.equal(idx, pa.array(range(len(idx)), pa.uint64())) if len(idx) else pa.array([], pa.bool_())
            was = bool(pc.all(ident).as_py()) if len(idx) else True
            out = t if was else t.take(idx)
        return {"table": out, "was_sorted": was}


class TableConcatenate(Node):
    """Stacks tables with the same columns end to end. Zero-copy: the result is a chunked table
    referencing the inputs' buffers. Add input ports for more tables. ``promote`` allows
    differing columns (missing ones become null) and compatible type widening; otherwise the
    schemas must match. Inputs without a value are skipped."""
    identifier = "quanta.parquet.concatenate"
    display_name = "Table Concatenate"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"a": Input(TABLE, optional=True), "b": Input(TABLE, optional=True)}
    outputs = {"table": Output(TABLE), "rows": Output("core.int")}
    parameters = {"promote": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        tables = [as_table(v) for v in inputs.values() if v is not None]
        if not tables:
            raise NodeError("concatenate: no tables")
        with arrow_errors("concatenate"):
            out = pa.concat_tables(tables, promote_options="permissive" if self.parameters["promote"] else "none")
        return {"table": out, "rows": out.num_rows}


class TableSchema(Node):
    """The schema of a table, record batch or schema: the ``schema`` object, column ``names``,
    a ``types`` dictionary of readable type names and per-column ``info`` (nullable, key-value
    metadata)."""
    identifier = "quanta.parquet.schema"
    display_name = "Table Schema"
    category = CAT
    inputs = {"value": Input(ANY, "a table, record batch or schema")}
    outputs = {"schema": Output(SCHEMA), "names": Output("core.list"), "types": Output("core.dict"),
               "info": Output("core.dict")}

    def process(self, inputs, ctx):
        s = as_schema(inputs["value"])
        info = {"columns": len(s), "nullable": {f.name: f.nullable for f in s},
                "metadata": {k.decode(): v.decode(errors="replace") for k, v in (s.metadata or {}).items()}}
        return {"schema": s, "names": list(s.names), "types": {f.name: str(f.type) for f in s}, "info": info}


class TablePreview(Node):
    """Shows the first ``rows`` rows of a table or batch in the editor and outputs them as text
    and as Python records; the table itself is not modified or copied."""
    identifier = "quanta.parquet.preview"
    display_name = "Table Preview"
    category = CAT
    inputs = {"table": Input(TABLE)}
    outputs = {"text": Output("core.string"), "records": Output("core.list"), "rows": Output("core.int"),
               "info": Output("core.dict")}
    parameters = {"rows": Parameter("int", default=10, minimum=1, maximum=1000),
                  "columns": COLUMNS}

    def process(self, inputs, ctx):
        p, t = self.parameters, as_table(inputs["table"])
        names = name_list(p["columns"])
        if names:
            check_columns(t.schema, names)
            t = t.select(names)
        head = t.slice(0, p["rows"])
        records = head.to_pylist()
        ctx.show("table", {"columns": list(t.schema.names),
                           "rows": [[cell(r.get(c), 60) for c in t.schema.names] for r in records],
                           "total": t.num_rows}, rate=5)
        info = {"rows": t.num_rows, "columns": list(t.schema.names), "types": {f.name: str(f.type) for f in t.schema},
                "nbytes": int(t.nbytes)}
        return {"text": format_rows(t, p["rows"]), "records": records, "rows": t.num_rows, "info": info}


TABLE_NODES = [TableColumnSelect, TableColumnRename, TableFilter, TableSlice, TableSort, TableConcatenate,
               TableSchema, TablePreview]
