# quanta-sqlite

SQLite databases. Standard library (`sqlite3`) only. Capability: `filesystem`.

Data type: `quanta.sqlite.connection` (a live resource handle).

## Nodes (Data/SQLite)

| Node | Identifier | Notes |
|---|---|---|
| Open Database | `quanta.sqlite.open` | file path or `:memory:`; mode read_write_create / read_write / read_only; journal default or wal; `busy_timeout`; `foreign_keys` |
| Close Database | `quanta.sqlite.close` | rolls back an open transaction |
| Execute SQL | `quanta.sqlite.execute` | one statement with `parameters` (list for `?`, dict for `:name`), or `script` (several statements, no parameters); rows_affected, last_row_id |
| Query | `quanta.sqlite.query` | rows as a list of `{column: value}`, first, columns, count; `max_rows` then `truncated` |
| Insert Rows | `quanta.sqlite.insert` | a dict or a list of dicts; on_conflict abort / ignore / replace |
| Update Rows | `quanta.sqlite.update` | `values` dict, `where` with `?` bound from `where_parameters` |
| Delete Rows | `quanta.sqlite.delete` | `where` as above |
| Begin Transaction / Commit / Rollback | `quanta.sqlite.begin` / `commit` / `rollback` | Begin mode deferred / immediate / exclusive |

"Execute Parameterized" from the plan is Execute SQL with its `parameters` input: one node, not two.

## Semantics

* **Ordering.** Every node using a connection passes it on through its `connection` output.
  Chain nodes by that output (Open → Begin → Insert → Commit) to fix the order of statements.
* **Transactions.** The connection runs in autocommit mode: each statement commits by itself
  unless Begin opened a transaction, which lasts until Commit or Rollback on the same
  connection. A transaction belongs to the connection, not to a branch of the graph: use a
  second Open Database for an independent writer.
* **Ownership.** Open Database owns the connection. When the run ends (completed, failed or
  cancelled) it is closed, and an uncommitted transaction is rolled back.
* **Threads.** Nodes run in worker threads; the connection is shared across them
  (`check_same_thread=False`) and every operation holds the handle's lock, so statements never
  interleave. Cancelling interrupts a running query.
* **Concurrency between connections.** Writers wait up to `busy_timeout` for each other's
  locks. `journal = wal` lets readers continue while one writer writes.
* **Safety.** Values are always bound as parameters. Table and column names are validated
  (letters, digits, underscore, optional `schema.`) and quoted. Update and Delete refuse an
  empty `where` unless `all_rows` is on. Lists and dicts are stored as JSON text.

## Limitations

No connection pooling, no user-defined SQL functions, no blob streaming.
