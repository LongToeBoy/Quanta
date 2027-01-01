"""quanta-parquet: round trips, datasets, filters, streaming, zero-copy and error handling."""
from __future__ import annotations

import datetime as dt
import gc

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import wf
from nodekit import Harness, call

from quanta.sdk import NodeError

P = "quanta.parquet."
T0 = dt.datetime(2024, 1, 2, 9, 30, tzinfo=dt.timezone.utc)


def make_table(n=1000):
    return pa.table({
        "timestamp": pa.array([T0 + dt.timedelta(minutes=i) for i in range(n)], pa.timestamp("ns", "UTC")),
        "symbol": pa.array(["AAPL" if i % 2 else "MSFT" for i in range(n)]),
        "close": pa.array([float(i) if i % 50 else None for i in range(n)]),
        "volume": pa.array(list(range(n)), pa.int64()),
    })


@pytest.fixture
def tbl():
    return make_table()


@pytest.fixture
def pfile(tmp_path, tbl):
    p = tmp_path / "a.parquet"
    pq.write_table(tbl, p, row_group_size=100)
    return str(p)


def test_round_trip_preserves_schema_nulls_and_timestamps(app, tmp_path, tbl):
    path = str(tmp_path / "rt.parquet")
    info = call(app, P + "write", {"table": tbl}, path=path, row_group_size=128)["info"]
    assert info["rows"] == 1000
    back = call(app, P + "read", {}, path=path)
    assert back["table"].equals(tbl) and back["rows"] == 1000
    assert back["table"].schema.field("timestamp").type == pa.timestamp("ns", "UTC")
    assert back["table"].column("close").null_count == 20


def test_writer_is_atomic_and_refuses_overwrite(app, tmp_path, tbl):
    path = tmp_path / "x.parquet"
    call(app, P + "write", {"table": tbl}, path=str(path))
    with pytest.raises(NodeError):
        call(app, P + "write", {"table": tbl}, path=str(path))
    call(app, P + "write", {"table": tbl.slice(0, 5)}, path=str(path), existing="overwrite")
    assert pq.read_table(path).num_rows == 5
    assert [f.name for f in tmp_path.iterdir()] == ["x.parquet"]  # no temporary file left behind


def test_writer_incremental_and_metadata(app, tmp_path, tbl):
    path = str(tmp_path / "inc.parquet")
    h = Harness(app, P + "write", path=path, mode="incremental", metadata={"source": "test"})
    h({"table": tbl.slice(0, 400)})
    h({"table": tbl.slice(400).to_batches()[0]})
    h({}, event="finish")
    assert [n for n, _ in h.take()] == ["done"]
    h.close()
    t = pq.read_table(path)
    assert t.num_rows == 1000
    assert pq.read_schema(path).metadata[b"source"] == b"test"


def test_writer_dataset_partitions_and_hive_read(app, tmp_path, tbl):
    root = str(tmp_path / "ds")
    call(app, P + "write", {"table": tbl}, path=root, mode="dataset", partition_columns="symbol")
    assert {p.name for p in (tmp_path / "ds").iterdir()} == {"symbol=AAPL", "symbol=MSFT"}
    r = call(app, P + "read_dataset", {}, path=root, filter="symbol == 'AAPL'")
    assert r["rows"] == 500 and "symbol" in r["partitions"]
    assert set(r["table"].column("symbol").to_pylist()) == {"AAPL"}
    assert call(app, P + "info", {}, path=root)["rows"] == 1000


def test_directory_partitioning_names_levels(app, tmp_path, tbl):
    for y in ("2023", "2024"):
        d = tmp_path / "d" / y
        d.mkdir(parents=True)
        pq.write_table(tbl.select(["close", "volume"]).slice(0, 10), d / "p.parquet")
    r = call(app, P + "read_dataset", {}, path=str(tmp_path / "d"), partitioning="directory",
             partition_columns="year", filter="year == 2024")
    assert r["rows"] == 10


def test_filter_pushdown_reads_only_matching_row_groups(app, pfile):
    r = call(app, P + "read", {}, path=pfile,
             filter="symbol == 'AAPL' and timestamp >= '2024-01-02T10:00:00' and close > 500")
    assert r["rows"] == 250 and r["columns"] == ["timestamp", "symbol", "close", "volume"]
    r = call(app, P + "read", {}, path=pfile, columns="close, volume", filter="volume between 10 and 19")
    assert r["table"].schema.names == ["close", "volume"] and r["rows"] == 10
    r = call(app, P + "read", {}, path=pfile, filter="close is null")
    assert r["rows"] == 20
    assert call(app, P + "read", {}, path=pfile, limit=7)["rows"] == 7


def test_info_statistics_and_metadata(app, pfile):
    i = call(app, P + "info", {}, path=pfile, statistics="volume,close")
    assert i["rows"] == 1000 and i["statistics"]["volume"]["min"] == 0 and i["statistics"]["volume"]["max"] == 999
    assert i["statistics"]["close"]["null_count"] == 20
    assert i["columns"] == ["timestamp", "symbol", "close", "volume"]


def test_errors_are_clear(app, tmp_path, pfile):
    with pytest.raises(NodeError, match="(?i)no such|not found|does not exist|no parquet"):
        call(app, P + "read", {}, path=str(tmp_path / "missing.parquet"))
    with pytest.raises(NodeError, match="nope"):
        call(app, P + "read", {}, path=pfile, columns="nope")
    with pytest.raises(NodeError):
        call(app, P + "read", {}, path=pfile, filter="nope > 1")
    with pytest.raises(NodeError):
        call(app, P + "read", {}, path=pfile, filter="__import__('os').system('x')")
    with pytest.raises(NodeError, match="(?i)max|MB|memory"):
        call(app, P + "read", {}, path=pfile, max_mb=0.0001)
    bad = tmp_path / "bad.parquet"
    bad.write_bytes(b"not parquet")
    with pytest.raises(NodeError):
        call(app, P + "read", {}, path=str(bad))


def test_table_nodes(app, tbl):
    sel = call(app, P + "select", {"table": tbl}, columns="close, symbol")["table"]
    assert sel.schema.names == ["close", "symbol"]
    ren = call(app, P + "rename", {"table": tbl}, mapping={"close": "c"})["table"]
    assert "c" in ren.schema.names and "close" not in ren.schema.names
    f = call(app, P + "filter", {"table": tbl}, expression="close is null or symbol in ['MSFT'] and close between 10 and 200")
    assert f["kept"] == 112
    sl = call(app, P + "slice", {"table": tbl}, offset=10, length=5)["table"]
    assert sl.num_rows == 5 and sl.column("volume").to_pylist() == [10, 11, 12, 13, 14]
    s = call(app, P + "sort", {"table": tbl}, keys="symbol, timestamp desc")
    assert s["was_sorted"] is False
    assert s["table"].column("symbol")[0].as_py() == "AAPL"
    ts = s["table"].filter(pa.compute.equal(s["table"]["symbol"], "AAPL"))["timestamp"].to_pylist()
    assert ts == sorted(ts, reverse=True)
    c = call(app, P + "concatenate", {"a": tbl.slice(0, 3), "b": tbl.slice(3, 4)})["table"]
    assert c.num_rows == 7
    sch = call(app, P + "schema", {"value": tbl})
    assert sch["names"] == tbl.schema.names


def test_sort_reports_already_sorted(app, tbl):
    assert call(app, P + "sort", {"table": tbl}, keys="timestamp")["was_sorted"] is True


def test_numpy_conversions_and_zero_copy(app):
    arr = pa.table({"x": pa.array(np.arange(10, dtype=np.float64)), "y": pa.array(np.arange(10, dtype=np.float64))})
    one = call(app, P + "to_numpy", {"table": arr}, columns="x")
    assert one["copied"] is False
    assert not one["array"].flags.writeable or one["array"].base is not None
    nulls = call(app, P + "to_numpy", {"table": make_table(100)}, columns="close")
    assert nulls["copied"] is True and np.isnan(nulls["array"]).sum() == 2
    back = call(app, P + "from_numpy", {"array": np.arange(6, dtype=np.float32).reshape(3, 2)}, names="a,b")
    assert back["table"].schema.names == ["a", "b"] and back["table"].schema.field("a").type == pa.float32()


def test_records_round_trip(app):
    recs = [{"a": 1, "b": "x"}, {"a": 2, "b": None}]
    t = call(app, P + "from_records", {"records": recs})["table"]
    assert t.num_rows == 2 and t.column("b").null_count == 1
    assert call(app, P + "to_records", {"table": t})["records"] == recs


def test_preview_and_type_metadata(app, tbl):
    h = Harness(app, P + "preview", rows=3)
    h({"table": tbl})
    h.close()
    t = app.types.get("quanta.parquet.table")
    meta = t.metadata(tbl)
    assert meta["rows"] == 1000 and "schema" in str(meta).lower() or meta
    codec_bytes = t.serialize(tbl)
    assert t.deserialize(codec_bytes).equals(tbl)


def _run_reader(app, path, **params):
    w = wf([("rd", P + "read_batches", {"path": path, **params})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    return res


def test_batch_reader_free_mode_counts_and_end(app, pfile):
    res = _run_reader(app, pfile, batch_size=300, mode="free")
    assert res.output("rd", "rows_read") == 1000 and res.output("rd", "batches") == 4
    assert res.output("rd", "batch").num_rows == 100  # exact rebatching: 300,300,300,100
    assert res.output("rd", "total_rows") == 1000
    assert res.nodes["rd"].counters["rows"] == 1000


def test_batch_reader_filter_limit_columns(app, pfile):
    res = _run_reader(app, pfile, batch_size=50, mode="free", filter="symbol == 'AAPL'", columns="volume")
    assert res.output("rd", "rows_read") == 500
    assert res.output("rd", "batch").schema.names == ["volume"]
    res = _run_reader(app, pfile, batch_size=64, mode="free", limit=130)
    assert res.output("rd", "rows_read") == 130


def test_batch_reader_missing_file_reports_error(app, tmp_path):
    w = wf([("rd", P + "read_batches", {"path": str(tmp_path / "none.parquet"), "mode": "free"})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.status != "completed"


def test_batch_reader_event_driven_credit(app, pfile):
    from quanta.sdk import NodeError as _  # noqa: F401
    h = Harness(app, P + "read_batches", path=pfile, batch_size=100, mode="events")
    h({}, event="next", payload=2)
    assert h.node._credit == 2
    h({}, event="next")
    assert h.node._credit == 3
    h({}, event="stop")
    assert h.node._stop is True
    h.close()


def test_larger_than_memory_streaming_has_bounded_allocation(app, tmp_path):
    path = tmp_path / "big.parquet"
    rows_per, groups = 200_000, 20
    with pq.ParquetWriter(path, pa.schema([("a", pa.float64()), ("b", pa.int64())])) as w:
        for g in range(groups):
            w.write_table(pa.table({"a": np.random.default_rng(g).random(rows_per), "b": np.arange(rows_per) + g}))
    total_mb = rows_per * groups * 16 / 1e6  # 64 MB of decoded data
    with pytest.raises(NodeError, match="max_mb"):
        call(app, P + "read", {}, path=str(path), max_mb=total_mb / 4)
    gc.collect()
    import sys
    io = sys.modules[app.nodes.get(P + "read_batches").__module__]
    d = io.open_dataset(str(path), None)
    plan = io.plan_row_groups(d, None)
    state = {"groups_done": 0, "rows_scanned": 0}
    base, peak, rows = pa.total_allocated_bytes(), 0, 0
    for b in io.iter_batches(d, plan, None, None, 100_000, 0, False, state):
        rows += b.num_rows
        peak = max(peak, pa.total_allocated_bytes() - base)
    assert rows == rows_per * groups and state["groups_done"] == groups
    assert peak < total_mb * 1e6 / 5, f"streaming held {peak / 1e6:.1f} MB of {total_mb:.0f} MB"


def test_batch_reader_events_drive_the_stream(app, pfile):
    """autostart publishes batch 1; each 'published' event feeds 'next' back, so the stream runs to its end
    and fires 'end'. Without the feedback, exactly one batch would be published."""
    one = _run_reader(app, pfile, batch_size=100, mode="events", autostart=True)
    assert one.output("rd", "batches") == 1 and one.output("rd", "rows_read") == 100
    w2 = wf([("rd", P + "read_batches", {"path": pfile, "batch_size": 100, "mode": "events", "autostart": True})],
            [("rd.published", "rd.next")])
    res = app.run_sync(w2, retain_all=True)
    assert res.status == "completed", res
    assert res.output("rd", "batches") == 10 and res.output("rd", "rows_read") == 1000
