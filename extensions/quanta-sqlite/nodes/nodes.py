"""SQLite nodes. Every node that uses a connection passes it on through its ``connection``
output, so chaining nodes by that output orders their statements."""
from __future__ import annotations

import sqlite3
from urllib.parse import quote

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .connection import ConnectionHandle, quote_ident, resolve_db_path, sql_params, sql_value

CAT = "Data/SQLite"
CONN = "quanta.sqlite.connection"


def _conn_io():
    return ({"connection": Input(CONN)}, {"connection": Output(CONN, description="the same connection, for chaining")})


class OpenDatabase(Node):
    """Opens (or creates) a database file, or ``:memory:``. The connection is owned by this
    node and closed when the run ends; uncommitted work is rolled back then."""
    identifier = "quanta.sqlite.open"
    display_name = "Open Database"
    category = CAT
    side_effects = True
    inputs = {"path": Input("core.string", optional=True, description="overrides the parameter")}
    outputs = {"connection": Output(CONN), "path": Output("core.string")}
    parameters = {"path": Parameter("file", default=":memory:",
                                    description="relative to settings.files.base_directory, like the files extension"),
                  "mode": Parameter("choice", default="read_write_create",
                                    choices=["read_write_create", "read_write", "read_only"]),
                  "journal": Parameter("choice", default="default", choices=["default", "wal"],
                                       description="wal lets readers work while one writer writes"),
                  "busy_timeout": Parameter("float", default=5.0, minimum=0, maximum=600, unit="s",
                                            description="how long to wait for another writer's lock"),
                  "foreign_keys": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        p = self.parameters
        path = resolve_db_path(inputs.get("path") or p["path"], ctx)
        mode = {"read_write_create": "rwc", "read_write": "rw", "read_only": "ro"}[p["mode"]]
        conn = None
        try:
            if path == ":memory:":
                conn = sqlite3.connect(":memory:", timeout=p["busy_timeout"], isolation_level=None,
                                       check_same_thread=False)
            else:
                uri = "file:" + quote(path.replace("\\", "/"), safe="/:") + f"?mode={mode}"
                conn = sqlite3.connect(uri, uri=True, timeout=p["busy_timeout"], isolation_level=None,
                                       check_same_thread=False)
            if p["foreign_keys"]:
                conn.execute("PRAGMA foreign_keys = ON")
            if p["journal"] == "wal" and path != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error as exc:
            if conn is not None:  # a PRAGMA failed after connecting: do not leak the connection
                conn.close()
            raise NodeError(f"cannot open {path}: {exc}") from None
        h = ctx.own(ConnectionHandle(conn, path))
        return {"connection": h, "path": path}


class CloseDatabase(Node):
    """Closes the connection now (rolling back an open transaction)."""
    identifier = "quanta.sqlite.close"
    display_name = "Close Database"
    category = CAT
    side_effects = True
    inputs = {"connection": Input(CONN)}
    outputs = {"closed": Output("core.bool", description="false if it was already closed")}

    def process(self, inputs, ctx):
        return {"closed": inputs["connection"].close("closed by Close Database")}


class _Uses(Node):
    category = CAT
    inputs, outputs = _conn_io()

    def setup(self, ctx):
        self._h = None

    def cancel(self):
        if self._h is not None:
            self._h.interrupt()

    def _run(self, inputs, *a, **kw):
        self._h = inputs["connection"]
        try:
            return self._h.run(*a, **kw)
        finally:
            self._h = None


class ExecuteSQL(_Uses):
    """Runs one statement with optional parameters (a list for ``?`` placeholders, a dict for
    ``:name``), or, with ``script`` on, several statements separated by semicolons (no
    parameters). Parameters are always bound, never pasted into the SQL."""
    identifier = "quanta.sqlite.execute"
    display_name = "Execute SQL"
    side_effects = True
    inputs = {**_Uses.inputs, "parameters": Input("core.any", optional=True, description="list or dict"),
              "sql": Input("core.string", optional=True, description="overrides the parameter")}
    outputs = {**_Uses.outputs, "rows_affected": Output("core.int"), "last_row_id": Output("core.any")}
    parameters = {"sql": Parameter("text", default=""),
                  "script": Parameter("bool", default=False, description="several statements, no parameters")}

    def process(self, inputs, ctx):
        sql = inputs.get("sql") or self.parameters["sql"]
        if not sql.strip():
            raise NodeError("no SQL")
        if self.parameters["script"] and inputs.get("parameters") is not None:
            raise NodeError("a script takes no parameters")
        info, _rows, _ = self._run(inputs, sql, sql_params(inputs.get("parameters")), script=self.parameters["script"])
        return {"connection": inputs["connection"], **info}


class Query(_Uses):
    """Runs a SELECT (or any statement returning rows) and outputs the rows as a list of dicts
    keyed by column name."""
    identifier = "quanta.sqlite.query"
    display_name = "Query"
    inputs = ExecuteSQL.inputs
    outputs = {**_Uses.outputs, "rows": Output("core.list", description="list of {column: value}"),
               "first": Output("core.any", description="the first row, or None"),
               "columns": Output("core.list"), "count": Output("core.int"), "truncated": Output("core.bool")}
    parameters = {"sql": Parameter("text", default="SELECT 1"),
                  "max_rows": Parameter("int", default=100000, minimum=1, maximum=10_000_000)}

    def process(self, inputs, ctx):
        sql = inputs.get("sql") or self.parameters["sql"]
        limit = self.parameters["max_rows"]
        _info, rows, cols = self._run(inputs, sql, sql_params(inputs.get("parameters")), fetch=limit)
        rows = rows or []
        truncated = len(rows) > limit
        out = [dict(zip(cols, r)) for r in rows[:limit]]
        ctx.count("rows", len(out))
        return {"connection": inputs["connection"], "rows": out, "first": out[0] if out else None,
                "columns": cols, "count": len(out), "truncated": truncated}


class Insert(_Uses):
    """Inserts one row (a dict) or many (a list of dicts with the same keys)."""
    identifier = "quanta.sqlite.insert"
    display_name = "Insert Rows"
    side_effects = True
    inputs = {**_Uses.inputs, "values": Input("core.any", description="dict, or list of dicts")}
    outputs = {**_Uses.outputs, "rows_affected": Output("core.int"), "last_row_id": Output("core.any")}
    parameters = {"table": Parameter("string", default=""),
                  "on_conflict": Parameter("choice", default="abort", choices=["abort", "ignore", "replace"])}

    def process(self, inputs, ctx):
        v = inputs["values"]
        rows = [v] if isinstance(v, dict) else v
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise NodeError("values must be a dict or a non-empty list of dicts")
        keys = list(rows[0])
        if not keys or any(list(r) != keys and set(r) != set(keys) for r in rows):
            raise NodeError("every row needs the same, non-empty set of columns")
        verb = {"abort": "INSERT", "ignore": "INSERT OR IGNORE", "replace": "INSERT OR REPLACE"}[self.parameters["on_conflict"]]
        sql = (f"{verb} INTO {quote_ident(self.parameters['table'])} "
               f"({', '.join(quote_ident(k, 'column') for k in keys)}) VALUES ({', '.join('?' * len(keys))})")
        params = [[sql_value(r[k]) for k in keys] for r in rows]
        if len(params) == 1:
            info, _, _ = self._run(inputs, sql, params[0])
        else:
            info, _, _ = self._run(inputs, sql, params, many=True)
        ctx.count("rows", len(params))
        return {"connection": inputs["connection"], **info}


def _where(node, inputs):
    where = (node.parameters["where"] or "").strip()
    if not where and not node.parameters["all_rows"]:
        raise NodeError("where is empty; enable all_rows to affect every row")
    return where


class Update(_Uses):
    """Sets columns from ``values`` on the rows matching ``where`` (SQL with ``?`` placeholders
    bound from ``where_parameters``). An empty ``where`` is refused unless ``all_rows`` is on."""
    identifier = "quanta.sqlite.update"
    display_name = "Update Rows"
    side_effects = True
    inputs = {**_Uses.inputs, "values": Input("core.dict"),
              "where_parameters": Input("core.list", optional=True)}
    outputs = {**_Uses.outputs, "rows_affected": Output("core.int")}
    parameters = {"table": Parameter("string", default=""), "where": Parameter("string", default="",
                                                                               description="e.g. id = ?"),
                  "all_rows": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        v = inputs["values"]
        if not v:
            raise NodeError("values is empty")
        where = _where(self, inputs)
        sets = ", ".join(f"{quote_ident(k, 'column')} = ?" for k in v)
        sql = f"UPDATE {quote_ident(self.parameters['table'])} SET {sets}" + (f" WHERE {where}" if where else "")
        params = [sql_value(x) for x in v.values()] + list(sql_params(inputs.get("where_parameters") or []))
        info, _, _ = self._run(inputs, sql, params)
        return {"connection": inputs["connection"], "rows_affected": info["rows_affected"]}


class Delete(_Uses):
    """Deletes the rows matching ``where``. An empty ``where`` is refused unless ``all_rows`` is on."""
    identifier = "quanta.sqlite.delete"
    display_name = "Delete Rows"
    side_effects = True
    inputs = {**_Uses.inputs, "where_parameters": Input("core.list", optional=True)}
    outputs = {**_Uses.outputs, "rows_affected": Output("core.int")}
    parameters = Update.parameters

    def process(self, inputs, ctx):
        where = _where(self, inputs)
        sql = f"DELETE FROM {quote_ident(self.parameters['table'])}" + (f" WHERE {where}" if where else "")
        info, _, _ = self._run(inputs, sql, list(sql_params(inputs.get("where_parameters") or [])))
        return {"connection": inputs["connection"], "rows_affected": info["rows_affected"]}


class _Tx(_Uses):
    side_effects = True
    outputs = {**_Uses.outputs, "in_transaction": Output("core.bool")}
    statement = ""

    def process(self, inputs, ctx):
        self._run(inputs, self._sql())
        return {"connection": inputs["connection"], "in_transaction": inputs["connection"].in_transaction}

    def _sql(self):
        return self.statement


class Begin(_Tx):
    """Starts a transaction. ``immediate`` takes the write lock now instead of at the first write."""
    identifier = "quanta.sqlite.begin"
    display_name = "Begin Transaction"
    parameters = {"mode": Parameter("choice", default="deferred", choices=["deferred", "immediate", "exclusive"])}

    def _sql(self):
        return f"BEGIN {self.parameters['mode'].upper()}"


class Commit(_Tx):
    """Commits the open transaction."""
    identifier = "quanta.sqlite.commit"
    display_name = "Commit"
    statement = "COMMIT"


class Rollback(_Tx):
    """Discards the open transaction."""
    identifier = "quanta.sqlite.rollback"
    display_name = "Rollback"
    statement = "ROLLBACK"


NODES = [OpenDatabase, CloseDatabase, ExecuteSQL, Query, Insert, Update, Delete, Begin, Commit, Rollback]
