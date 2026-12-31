"""quanta.sqlite: connection handle, parameterized SQL, rows, transactions, ownership."""
import pytest

from conftest import wf
from nodekit import Harness
from quanta.sdk import NodeError, ResourceClosed


def _open(app, **params):
    h = Harness(app, "quanta.sqlite.open", **params)
    return h, h()["connection"]


def _do(app, ident, conn, inputs=None, **params):
    h = Harness(app, ident, **params)
    try:
        return h({"connection": conn, **(inputs or {})})
    finally:
        h.close()


def test_crud_and_query(app):
    h, c = _open(app)
    try:
        _do(app, "quanta.sqlite.execute", c, script=True,
            sql="CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT, meta TEXT); CREATE INDEX i ON t(name);")
        r = _do(app, "quanta.sqlite.insert", c, {"values": [{"name": "a", "meta": {"k": 1}}, {"name": "b", "meta": None}]},
                table="t")
        assert r["rows_affected"] == 2
        r = _do(app, "quanta.sqlite.insert", c, {"values": {"name": "c"}}, table="t")
        assert r["last_row_id"] == 3
        q = _do(app, "quanta.sqlite.query", c, {"parameters": ["a"]}, sql="SELECT id, name, meta FROM t WHERE name <> ?")
        assert q["columns"] == ["id", "name", "meta"] and [x["name"] for x in q["rows"]] == ["b", "c"]
        q = _do(app, "quanta.sqlite.query", c, {"parameters": {"n": "a"}}, sql="SELECT meta FROM t WHERE name = :n")
        assert q["first"] == {"meta": '{"k": 1}'}
        u = _do(app, "quanta.sqlite.update", c, {"values": {"name": "z"}, "where_parameters": [1]}, table="t", where="id = ?")
        assert u["rows_affected"] == 1
        with pytest.raises(NodeError, match="all_rows"):
            _do(app, "quanta.sqlite.delete", c, table="t")
        d = _do(app, "quanta.sqlite.delete", c, table="t", all_rows=True)
        assert d["rows_affected"] == 3
        lim = _do(app, "quanta.sqlite.query", c, sql="WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n "
                                                     "WHERE x < 50) SELECT x FROM n", max_rows=10)
        assert lim["count"] == 10 and lim["truncated"]
    finally:
        h.close()


def test_injection_safe_identifiers_and_errors(app):
    h, c = _open(app)
    try:
        _do(app, "quanta.sqlite.execute", c, sql="CREATE TABLE t (v TEXT)")
        with pytest.raises(NodeError, match="invalid table"):
            _do(app, "quanta.sqlite.insert", c, {"values": {"v": 1}}, table="t; DROP TABLE t")
        _do(app, "quanta.sqlite.insert", c, {"values": {"v": "x'); DROP TABLE t; --"}}, table="t")
        assert _do(app, "quanta.sqlite.query", c, sql="SELECT count(*) AS n FROM t")["first"] == {"n": 1}
        with pytest.raises(NodeError, match="SQLite"):
            _do(app, "quanta.sqlite.query", c, sql="SELECT * FROM missing")
    finally:
        h.close()


def test_transactions(app, tmp_path):
    db = str(tmp_path / "x.db")
    h, c = _open(app, path=db, journal="wal")
    try:
        _do(app, "quanta.sqlite.execute", c, sql="CREATE TABLE t (v INTEGER)")
        assert _do(app, "quanta.sqlite.begin", c)["in_transaction"] is True
        _do(app, "quanta.sqlite.insert", c, {"values": {"v": 1}}, table="t")
        assert _do(app, "quanta.sqlite.rollback", c)["in_transaction"] is False
        _do(app, "quanta.sqlite.begin", c, mode="immediate")
        _do(app, "quanta.sqlite.insert", c, {"values": {"v": 2}}, table="t")
        _do(app, "quanta.sqlite.commit", c)
        _do(app, "quanta.sqlite.begin", c)
        _do(app, "quanta.sqlite.insert", c, {"values": {"v": 3}}, table="t")
    finally:
        h.close()  # owner cleanup rolls back the open transaction
    assert c.closed
    h2, c2 = _open(app, path=db, mode="read_only")
    try:
        assert _do(app, "quanta.sqlite.query", c2, sql="SELECT v FROM t")["rows"] == [{"v": 2}]
        with pytest.raises(NodeError, match="readonly"):
            _do(app, "quanta.sqlite.insert", c2, {"values": {"v": 9}}, table="t")
    finally:
        h2.close()
    with pytest.raises(ResourceClosed):
        _do(app, "quanta.sqlite.query", c2, sql="SELECT 1")


def test_workflow_chain_and_run_cleanup(app, tmp_path):
    w = wf([("db", "quanta.sqlite.open", {"path": "data.db"}),
            ("mk", "quanta.sqlite.execute", {"sql": "CREATE TABLE IF NOT EXISTS t (v TEXT)"}),
            ("val", "quanta.string.constant", {"value": "hi"}),
            ("ins", "quanta.sqlite.execute", {"sql": "INSERT INTO t VALUES (?)"}),
            ("q", "quanta.sqlite.query", {"sql": "SELECT count(*) AS n FROM t"})],
           [("db.connection", "mk.connection"), ("mk.connection", "ins.connection"),
            ("ins.connection", "q.connection"), ("val.value", "ins.parameters")],
           settings={"files": {"base_directory": str(tmp_path)}})
    rep = app.validate(w)
    assert rep.ok, rep.issues
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", {k: v.error for k, v in res.nodes.items() if v.error}
    assert res.output("q", "first") == {"n": 1}
    assert (tmp_path / "data.db").exists() and res.output("db", "connection").closed
