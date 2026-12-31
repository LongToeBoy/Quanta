"""The connection handle.

The connection runs in autocommit mode (``isolation_level=None``): every statement commits on
its own unless a Begin node opened a transaction, which lasts until Commit or Rollback. Closing
a connection with an open transaction rolls it back. The connection may be used from any
worker thread; every operation holds the handle's lock, so statements from several nodes on
one connection never interleave mid-statement. A transaction is per connection: open a second
connection for an independent writer."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from quanta.sdk import NodeError, Resource, resource_type

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")


class ConnectionHandle(Resource):
    kind = "sqlite"

    def __init__(self, conn: sqlite3.Connection, path: str) -> None:
        super().__init__(os.path.basename(path) if path != ":memory:" else ":memory:")
        self.conn = conn
        self.path = path

    @property
    def in_transaction(self) -> bool:
        return not self.closed and self.conn.in_transaction

    def run(self, sql: str, params=None, *, script: bool = False, fetch: int | None = None,
            many: bool = False):
        """Execute under the lock. Returns (cursor info, rows or None, column names)."""
        with self.use():
            try:
                if script:
                    before = self.conn.total_changes
                    self.conn.executescript(sql)
                    return {"rows_affected": self.conn.total_changes - before, "last_row_id": None}, None, []
                cur = self.conn.executemany(sql, params) if many else self.conn.execute(sql, params or ())
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = None
                if cols:
                    rows = cur.fetchall() if fetch is None else cur.fetchmany(fetch + 1)
                info = {"rows_affected": cur.rowcount if cur.rowcount is not None else -1,
                        "last_row_id": cur.lastrowid}
                cur.close()
                return info, rows, cols
            except sqlite3.Error as exc:
                raise NodeError(f"SQLite: {exc}") from None
            except (TypeError, ValueError) as exc:  # e.g. unsupported parameter type
                raise NodeError(f"SQLite parameters: {exc}") from None

    def interrupt(self) -> None:
        if not self.closed:
            try:
                self.conn.interrupt()
            except sqlite3.Error:
                pass

    def _release(self) -> None:
        self.interrupt()
        got = self._lock.acquire(timeout=5)
        try:
            if self.conn.in_transaction:
                self.conn.rollback()
            self.conn.close()
        except sqlite3.Error:
            pass
        finally:
            if got:
                self._lock.release()

    def info(self) -> dict[str, Any]:
        return {"path": self.path, "in_transaction": self.in_transaction}


CONNECTION_TYPE = resource_type("quanta.sqlite.connection", ConnectionHandle, "SQLite Connection",
                                color="#4f7cac", description="An open SQLite database connection.")


def resolve_db_path(value: str, ctx) -> str:
    if not value or not value.strip():
        raise NodeError("database path is empty (use :memory: for a temporary database)")
    if value == ":memory:":
        return value
    p = Path(os.path.expanduser(value))
    if not p.is_absolute():
        base = ((ctx.settings or {}).get("files") or {}).get("base_directory") if ctx is not None else None
        p = (Path(os.path.expanduser(base)).resolve() if base else Path.cwd()) / p
    return str(p)


def quote_ident(name: Any, what: str = "table") -> str:
    if not isinstance(name, str) or not IDENT.match(name):
        raise NodeError(f"invalid {what} name {name!r}: letters, digits and underscores only")
    return ".".join(f'"{part}"' for part in name.split("."))


def sql_value(v: Any) -> Any:
    """Python value to an SQLite parameter. Lists and dicts are stored as JSON text."""
    if v is None or isinstance(v, (int, float, str, bytes)):
        return v
    if isinstance(v, (bytearray, memoryview)):
        return bytes(v)
    if isinstance(v, (list, tuple, dict)):
        return json.dumps(v)
    raise NodeError(f"cannot store a {type(v).__name__} in SQLite")


def sql_params(v: Any):
    if v is None:
        return ()
    if isinstance(v, dict):
        return {k: sql_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [sql_value(x) for x in v]
    return [sql_value(v)]
