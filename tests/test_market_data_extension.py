"""quanta-market-data: candle types, schema adaptation, validation, filters, aggregation, gap detection, sources
(local and a fake Hub) and replay. Small deterministic fixtures only; no network."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest
from conftest import wf
from nodekit import Harness, call

from quanta.sdk import NodeError

M = "quanta.marketdata."
T0 = dt.datetime(2024, 1, 2, 14, 30, tzinfo=dt.timezone.utc)  # a Tuesday
MIN = dt.timedelta(minutes=1)


def raw(n=10, sym="AAA", t0=T0, start_price=100.0, step=MIN):
    """Raw source columns with typical vendor names."""
    return pa.table({
        "Date": pa.array([t0 + i * step for i in range(n)], pa.timestamp("ns", "UTC")),
        "Ticker": pa.array([sym] * n),
        "Open": [start_price + i for i in range(n)],
        "High": [start_price + i + 1.0 for i in range(n)],
        "Low": [start_price + i - 1.0 for i in range(n)],
        "Close": [start_price + i + 0.5 for i in range(n)],
        "Volume": [float(100 + i) for i in range(n)],
    })


def candles(app, n=10, sym="AAA", **kw):
    return call(app, M + "schema_adapter", {"table": raw(n, sym, **kw)})["candles"]


def cat(*tables):
    return pa.concat_tables(tables)


# ------------------------------------------------------------------ types and constructors
def test_types_registered(app):
    for t in ("candle", "candles", "series"):
        assert app.types.get(M + t) is not None


def test_candle_constructor_and_unpack(app):
    out = call(app, M + "candle_constructor", {}, timestamp="2024-01-02T14:30:00Z", symbol="AAA", open=1.0, high=2.0,
               low=0.5, close=1.5, volume=10.0, interval="1m")
    c = out["candle"]
    assert c.timestamp.tzinfo is not None and c.timestamp.utcoffset() == dt.timedelta(0)
    assert c.end - c.timestamp == MIN and out["key"] == "AAA"
    u = call(app, M + "candle_unpack", {"candle": c})
    assert u["ohlc"]["high"] == 2.0 and u["ohlc"]["time"] == c.timestamp.timestamp() and u["ohlc"]["end"] == c.end.timestamp()
    with pytest.raises(NodeError, match="high"):
        call(app, M + "candle_constructor", {}, timestamp="2024-01-02T14:30:00Z", symbol="A", open=1.0, high=0.5, low=0.4,
             close=1.0, volume=1.0)
    ok = call(app, M + "candle_constructor", {}, timestamp="2024-01-02T14:30:00Z", symbol="A", open=1.0, high=0.5, low=0.4,
              close=1.0, volume=1.0, strict=False)
    assert ok["candle"].high == 0.5  # built as given, so the validator can flag it later


def test_instrument_id_is_the_key_not_the_symbol(app):
    out = call(app, M + "candle_constructor", {}, timestamp="2024-01-02T14:30:00Z", symbol="FB", open=1.0, high=2.0, low=0.5,
               close=1.5, volume=1.0, instrument_id="FIGI-1")
    assert out["key"] == "FIGI-1" and out["candle"].symbol == "FB"


def test_batch_constructor_unpack_round_trip(app):
    t = candles(app, 5)
    u = call(app, M + "batch_unpack", {"batch": t})
    assert u["rows"] == 5 and list(u["symbol"]) == ["AAA"] * 5
    b = call(app, M + "batch_constructor", {c: t.column(c).to_pylist() for c in ("timestamp", "symbol", "open", "high", "low", "close", "volume")}, interval="1m")
    assert b["rows"] == 5 and b["batch"].column("close").to_pylist() == t.column("close").to_pylist()
    cs = call(app, M + "batch_unpack", {"batch": t}, materialize=True)["candles"]
    assert len(cs) == 5 and cs[0].close == 100.5


# ------------------------------------------------------------------ schema adapter
def test_schema_adapter_aliases_and_canonical_schema(app):
    out = call(app, M + "schema_adapter", {"table": raw(4)})
    t = out["candles"]
    assert t.schema.names[:7] == ["timestamp", "symbol", "open", "high", "low", "close", "volume"]
    assert t.schema.field("timestamp").type == pa.timestamp("ns", "UTC")
    assert all(t.schema.field(c).type == pa.float64() for c in ("open", "high", "low", "close", "volume"))
    assert out["mapping"]["close"] == "Close" and out["rows"] == 4
    assert t.schema.metadata[b"quanta.marketdata.timestamp_refers_to"] == b"start"


def test_schema_adapter_epoch_units(app):
    base = int(T0.timestamp())
    for unit, mult in (("s", 1), ("ms", 1000), ("us", 10**6), ("ns", 10**9)):
        r = raw(3).drop(["Date"]).append_column("ts", pa.array([(base + 60 * i) * mult for i in range(3)], pa.int64()))
        t = call(app, M + "schema_adapter", {"table": r}, timestamp_unit=unit, mapping={"timestamp": "ts"})["candles"]
        assert t.column("timestamp")[1].as_py() == T0 + MIN, unit


def test_schema_adapter_end_stamped_timestamps_are_shifted_to_start(app):
    out = call(app, M + "schema_adapter", {"table": raw(3)}, timestamp_refers_to="end", interval="1m")
    assert out["candles"].column("timestamp")[0].as_py() == T0 - MIN
    assert any("end" in a.lower() for a in out["info"]["assumptions"])
    with pytest.raises(NodeError, match="interval"):
        call(app, M + "schema_adapter", {"table": raw(3)}, timestamp_refers_to="end")


def test_schema_adapter_naive_timestamps_use_the_named_zone(app):
    naive = raw(2).set_column(0, "Date", pa.array([dt.datetime(2024, 1, 2, 9, 30), dt.datetime(2024, 1, 2, 9, 31)], pa.timestamp("ns")))
    t = call(app, M + "schema_adapter", {"table": naive}, naive_timezone="America/New_York")["candles"]
    assert t.column("timestamp")[0].as_py() == dt.datetime(2024, 1, 2, 14, 30, tzinfo=dt.timezone.utc)


def test_schema_adapter_constant_symbol_and_missing_columns(app):
    r = raw(3).drop(["Ticker"])
    assert call(app, M + "schema_adapter", {"table": r}, symbol="XYZ")["candles"].column("symbol").to_pylist() == ["XYZ"] * 3
    with pytest.raises(NodeError, match="symbol"):
        call(app, M + "schema_adapter", {"table": r})
    with pytest.raises(NodeError, match="close"):
        call(app, M + "schema_adapter", {"table": raw(3).drop(["Close"])})


def test_schema_adapter_keeps_source_values_unmodified(app):
    r = raw(3)
    t = call(app, M + "schema_adapter", {"table": r})["candles"]
    assert t.column("close").to_pylist() == r.column("Close").to_pylist()
    assert r.schema.names[0] == "Date"  # the input table is untouched


# ------------------------------------------------------------------ validator
def bad_table():
    """Row i has exactly one defect (see DEFECTS)."""
    t0 = T0
    rows = [
        (t0, "A", 10, 11, 9, 10.5, 5),              # 0 ok
        (t0 + MIN, "A", 10, 11, 9, 10.5, -1),       # 1 negative volume
        (t0 + 2 * MIN, "A", 0, 11, 9, 10.5, 5),     # 2 nonpositive price
        (t0 + 3 * MIN, "A", 10, 8, 9, 9.0, 5),      # 3 high < low
        (t0 + 4 * MIN, "A", 10, 11, 9, 12.0, 5),    # 4 close outside range
        (t0 + 5 * MIN, "A", 10, 11, 9, float("nan"), 5),  # 5 missing value
        (t0 + 6 * MIN, "A", 10, 11, 9, 10, 5),      # 6 ok
        (t0 + 6 * MIN, "A", 10, 11, 9, 10, 5),      # 7 duplicate of 6
        (t0 + 3 * MIN + dt.timedelta(seconds=30), "A", 10, 11, 9, 10, 5),  # 8 out of order
    ]
    return pa.table({"Date": pa.array([r[0] for r in rows], pa.timestamp("ns", "UTC")), "Ticker": [r[1] for r in rows],
                     "Open": [float(r[2]) for r in rows], "High": [float(r[3]) for r in rows],
                     "Low": [float(r[4]) for r in rows], "Close": [float(r[5]) for r in rows],
                     "Volume": [float(r[6]) for r in rows]})


def test_validator_flags_every_defect_and_never_drops_by_default(app):
    t = call(app, M + "schema_adapter", {"table": bad_table()})["candles"]
    out = call(app, M + "validator", {"candles": t})
    chk = out["report"]["checks"]
    assert chk["negative_volume"]["count"] == 1
    assert chk["nonpositive_price"]["count"] == 1
    assert chk["high_low"]["count"] == 1
    assert chk["range"]["count"] >= 1
    assert chk["missing_values"]["count"] == 1
    assert chk["duplicates"]["count"] == 1
    assert chk["out_of_order"]["count"] == 1
    assert out["ok"] is False and out["errors"] >= 7
    assert out["candles"].num_rows == 9          # report mode: nothing removed
    assert out["rejected"].num_rows == out["errors"] and "reasons" in out["rejected"].schema.names


def test_validator_drop_and_error_modes(app):
    t = call(app, M + "schema_adapter", {"table": bad_table()})["candles"]
    dropped = call(app, M + "validator", {"candles": t}, on_invalid="drop")
    assert dropped["candles"].num_rows == 9 - dropped["errors"] and dropped["rejected"].num_rows == dropped["errors"]
    with pytest.raises(NodeError, match="invalid rows"):
        call(app, M + "validator", {"candles": t}, on_invalid="error")


def test_validator_accepts_clean_data_and_zero_volume(app):
    t = candles(app, 6)
    assert call(app, M + "validator", {"candles": t})["ok"] is True
    z = call(app, M + "schema_adapter", {"table": raw(3).set_column(6, "Volume", pa.array([0.0, 0.0, 0.0]))})["candles"]
    assert call(app, M + "validator", {"candles": z})["ok"] is True


def test_validator_unexpected_interval_is_a_warning(app):
    t = cat(candles(app, 3), candles(app, 3, t0=T0 + dt.timedelta(minutes=2, seconds=30)))
    out = call(app, M + "validator", {"candles": t}, interval="1m")
    assert out["warnings"] >= 1 and out["ok"] is True
    assert call(app, M + "validator", {"candles": candles(app, 3)}, interval="1m", check_alignment=True)["ok"] is True


# ------------------------------------------------------------------ sort and filters
def test_sort_and_filters(app):
    t = cat(candles(app, 4, "B"), candles(app, 4, "A"))
    s = call(app, M + "sort", {"candles": t})
    assert s["was_sorted"] is False and s["candles"].column("symbol").to_pylist() == ["A"] * 4 + ["B"] * 4
    assert call(app, M + "sort", {"candles": s["candles"]})["was_sorted"] is True
    f = call(app, M + "symbol_filter", {"candles": t}, symbols="A")
    assert f["kept"] == 4 and set(f["candles"].column("symbol").to_pylist()) == {"A"}
    assert call(app, M + "symbol_filter", {"candles": t}, symbols="A", invert=True)["kept"] == 4
    assert call(app, M + "symbol_filter", {"candles": t}, symbols="a", ignore_case=True)["kept"] == 4
    with pytest.raises(NodeError, match="Z"):
        call(app, M + "symbol_filter", {"candles": t}, symbols="A,Z", require_all=True)


def test_date_range_is_half_open_on_interval_start(app):
    t = candles(app, 10)
    start, end = (T0 + 2 * MIN).isoformat(), (T0 + 5 * MIN).isoformat()
    r = call(app, M + "date_range_filter", {"candles": t}, start=start, end=end)
    assert r["kept"] == 3
    assert r["candles"].column("timestamp")[0].as_py() == T0 + 2 * MIN and r["last"] is not None
    assert call(app, M + "date_range_filter", {"candles": t}, start=start, end=end, end_inclusive=True)["kept"] == 4


# ------------------------------------------------------------------ aggregation
def test_interval_aggregator_ohlcv_is_exact_and_marks_incomplete(app):
    t = candles(app, 12, t0=dt.datetime(2024, 1, 2, 14, 30, tzinfo=dt.timezone.utc))
    out = call(app, M + "aggregator", {"candles": t}, interval="5m", source_interval="1m")
    a = out["candles"]
    assert a.num_rows == 3 and out["incomplete"] == 1  # 5 + 5 + 2 minutes
    r0 = {c: a.column(c)[0].as_py() for c in ("open", "high", "low", "close", "volume")}
    assert r0 == {"open": 100.0, "high": 105.0, "low": 99.0, "close": 104.5, "volume": float(sum(range(100, 105)))}
    assert a.column("complete").to_pylist() == [True, True, False]
    assert a.column("timestamp")[1].as_py() == T0 + 5 * MIN
    dropped = call(app, M + "aggregator", {"candles": t}, interval="5m", source_interval="1m", incomplete="drop")
    assert dropped["candles"].num_rows == 2
    with pytest.raises(NodeError):
        call(app, M + "aggregator", {"candles": t}, interval="5m", source_interval="1m", incomplete="error")


def test_aggregator_never_mixes_instruments(app):
    t = cat(candles(app, 5, "A"), candles(app, 5, "B", start_price=200.0))
    a = call(app, M + "aggregator", {"candles": t}, interval="5m", source_interval="1m")["candles"]
    assert sorted(a.column("symbol").to_pylist()) == ["A", "B"]
    assert {r["symbol"]: r["open"] for r in a.to_pylist()} == {"A": 100.0, "B": 200.0}


# ------------------------------------------------------------------ gaps and duplicates
def test_missing_detector_separates_gaps_from_closures(app):
    fri = dt.datetime(2024, 1, 5, 20, 58, tzinfo=dt.timezone.utc)   # Friday evening, last session slots
    mon = dt.datetime(2024, 1, 8, 14, 30, tzinfo=dt.timezone.utc)   # next Monday open
    t = cat(candles(app, 2, t0=fri), candles(app, 2, t0=mon), candles(app, 1, t0=mon + 5 * MIN))
    out = call(app, M + "missing_detector", {"candles": t}, interval="1m", calendar="session", session_open="14:30",
               session_close="21:00")
    s = out["summary"]
    assert s["gaps_closure"] == 1 and s["gaps_missing"] == 1 and s["missing_open_slots"] == 3
    assert sorted(g["classification"] for g in out["gaps"].to_pylist()) == ["closure", "missing"]
    assert out["missing"] == 3
    nocal = call(app, M + "missing_detector", {"candles": t}, interval="1m", calendar="none")["summary"]
    assert nocal["gaps_closure"] == 0 and nocal["missing_open_slots"] > 3  # without a calendar every slot counts as missing
    weekdays = call(app, M + "missing_detector", {"candles": t}, interval="1m", calendar="weekdays")["summary"]
    assert weekdays["closed_slots"] == 2880  # the weekend is a closure, the rest of the day is not


def test_missing_detector_reports_without_filling(app):
    t = cat(candles(app, 3), candles(app, 3, t0=T0 + 6 * MIN))
    out = call(app, M + "missing_detector", {"candles": t}, interval="1m")
    assert out["missing"] == 3 and t.num_rows == 6
    assert out["coverage"] == pytest.approx(6 / 9)


def test_duplicate_detector_actions(app):
    t = cat(candles(app, 3), candles(app, 1, t0=T0 + MIN, start_price=500.0))
    rep = call(app, M + "duplicate_detector", {"candles": t})
    assert rep["candles"].num_rows == 4 and rep["summary"]["groups"] == 1 and rep["rows_removed"] == 0
    first = call(app, M + "duplicate_detector", {"candles": t}, action="keep_first")
    assert first["candles"].num_rows == 3 and first["candles"].column("open").to_pylist()[1] == 101.0
    last = call(app, M + "duplicate_detector", {"candles": t}, action="keep_last")
    assert sorted(last["candles"].column("open").to_pylist()) == [100.0, 102.0, 500.0]
    assert call(app, M + "duplicate_detector", {"candles": t}, action="drop_all")["candles"].num_rows == 2


def test_statistics_series_and_preview(app):
    t = cat(candles(app, 4, "A"), candles(app, 6, "B"))
    s = call(app, M + "statistics", {"candles": t})
    assert s["rows"] == 10 and s["instruments"] == 2
    ser = call(app, M + "series", {"candles": t}, instrument="B")
    assert ser["count"] == 6 and ser["key"] == "B"
    un = call(app, M + "series_unpack", {"series": ser["series"]})
    assert un["candles"].num_rows == 6 and un["symbol"] == "B"
    pv = call(app, M + "preview", {"candles": t}, rows=3)
    assert "AAA" not in pv["text"] and "A" in pv["text"] and pv["info"]["rows"] == 10


# ------------------------------------------------------------------ local sources
def write_parquet(path, *tables, row_group_size=4):
    pq.write_table(cat(*tables), path, row_group_size=row_group_size)
    return str(path)


def test_parquet_source_filters_symbols_and_dates(app, tmp_path):
    p = write_parquet(tmp_path / "c.parquet", raw(20, "AAA"), raw(20, "BBB", start_price=50.0))
    out = call(app, M + "parquet_source", {}, path=p)
    assert out["rows"] == 40 and out["info"]["source"] == "parquet" and out["info"]["truncated"] is False
    only = call(app, M + "parquet_source", {}, path=p, symbols="BBB", start=(T0 + 5 * MIN).isoformat(), end=(T0 + 10 * MIN).isoformat())
    assert only["rows"] == 5 and set(only["candles"].column("symbol").to_pylist()) == {"BBB"}
    assert only["candles"].column("timestamp")[0].as_py() == T0 + 5 * MIN


def test_parquet_source_is_bounded_and_reports_truncation(app, tmp_path):
    p = write_parquet(tmp_path / "c.parquet", raw(100))
    out = call(app, M + "parquet_source", {}, path=p, max_rows=10)
    assert out["rows"] == 10 and out["info"]["truncated"] is True
    with pytest.raises(NodeError, match="max_mb"):
        call(app, M + "parquet_source", {}, path=p, max_mb=1e-5)
    with pytest.raises(NodeError, match="does not exist"):
        call(app, M + "parquet_source", {}, path=str(tmp_path / "nope"))


def test_parquet_source_directory_of_files_and_mapping(app, tmp_path):
    d = tmp_path / "ds"
    d.mkdir()
    for i, s in enumerate(("A", "B")):
        r = raw(5, s).rename_columns(["t", "s", "o", "h", "l", "c", "v"])
        pq.write_table(r, d / f"part-{i}.parquet")
    with pytest.raises(NodeError, match="mapping"):
        call(app, M + "parquet_source", {}, path=str(d))
    m = {"timestamp": "t", "symbol": "s", "open": "o", "high": "h", "low": "l", "close": "c", "volume": "v"}
    out = call(app, M + "parquet_source", {}, path=str(d), mapping=m)
    assert out["rows"] == 10 and out["info"]["files"] == 2
    with pytest.raises(NodeError, match="does not exist"):
        call(app, M + "parquet_source", {}, path=str(d), mapping={**m, "close": "zzz"})


def test_csv_source_reads_and_adapts(app, tmp_path):
    p = tmp_path / "c.csv"
    with open(p, "w", newline="") as f:
        f.write("timestamp,symbol,open,high,low,close,volume\n")
        for i in range(6):
            f.write(f"{(T0 + i * MIN).strftime('%Y-%m-%dT%H:%M:%SZ')},AAA,{1 + i},{2 + i},{i},{1.5 + i},{10 * i}\n")
    out = call(app, M + "csv_source", {}, path=str(p))
    assert out["rows"] == 6 and out["candles"].column("timestamp")[2].as_py() == T0 + 2 * MIN
    assert out["candles"].column("volume").type == pa.float64()
    assert call(app, M + "csv_source", {}, path=str(p), max_rows=2)["info"]["truncated"] is True
    with pytest.raises(NodeError):
        call(app, M + "csv_source", {}, path=str(tmp_path / "missing.csv"))


def test_only_local_paths_in_local_sources(app):
    with pytest.raises(NodeError, match="local"):
        call(app, M + "parquet_source", {}, path="https://example.com/x.parquet")


# ------------------------------------------------------------------ Hugging Face adapter (fake hub, no network)
class FakeHub:
    """An in-memory stand-in for the Hub: records what was asked and what was read."""

    def __init__(self, root, files, *, gated=False, private=False, sha="a" * 40):
        self.root, self.files, self.gated, self.private, self.sha = root, files, gated, private, sha
        self.calls, self.opened, self.downloaded = [], [], []

    def __call__(self):
        return self

    def info(self, repo, revision, token):
        from importlib import import_module  # noqa: F401
        self.calls.append(("info", repo, revision, token))
        if repo == "missing/ds":
            raise NodeError("dataset 'missing/ds' was not found or is private")
        if self.gated and not token:
            raise NodeError(f"'{repo}' is gated: accept its terms and provide a token")
        return self.HubInfo(repo, self.sha, self.private, self.gated, [(p, (self.root / p).stat().st_size) for p in self.files],
                            {"license": "mit"}, "mit")

    def filesystem(self, repo, sha, token):
        self.opened.append((repo, sha))
        return pafs.LocalFileSystem(), str(self.root).replace("\\", "/") + "/"

    def download(self, repo, sha, path, cache_dir, token):
        self.downloaded.append((repo, sha, path, cache_dir))
        return str(self.root / path)


@pytest.fixture
def hub(app, tmp_path):
    import sys
    mod = sys.modules[app.nodes.get(M + "hf_source").__module__.rsplit(".", 1)[0] + ".hub"]
    root = tmp_path / "hubroot"
    (root / "data").mkdir(parents=True)
    files = []
    for split, sym in (("train", "AAA"), ("train", "BBB"), ("test", "AAA")):
        name = f"data/{split}-{len(files):05d}.parquet"
        pq.write_table(raw(12, sym), root / name, row_group_size=4)
        files.append(name)
    (root / "README.md").write_text("card")
    fake = FakeHub(root, files + ["README.md"])
    fake.HubInfo = mod.HubInfo
    mod.set_client_factory(fake)
    yield fake
    mod.set_client_factory(None)


def test_hf_inspect_reads_metadata_and_footer_only(app, hub):
    out = call(app, M + "hf_inspect", {}, repo="o/ds", revision="main")
    assert out["sha"] == "a" * 40 and out["info"]["downloaded"] is False
    assert out["splits"] == ["test", "train"] and len(out["files"]) == 3
    assert out["schema"]["Close"] == "double" and out["mapping"]["close"] == "Close"
    assert hub.downloaded == []


def test_hf_source_pins_sha_selects_split_and_streams(app, hub):
    out = call(app, M + "hf_source", {}, repo="o/ds", split="test", revision="main")
    assert out["sha"] == "a" * 40 and out["info"]["sha"] == "a" * 40 and out["info"]["mode"] == "stream"
    assert out["rows"] == 12 and out["info"]["files_selected"] == ["data/test-00002.parquet"]
    assert hub.downloaded == [] and hub.opened == [("o/ds", "a" * 40)]  # the data is read at the pinned commit
    both = call(app, M + "hf_source", {}, repo="o/ds", split="train", symbols="BBB")
    assert both["rows"] == 12 and set(both["candles"].column("symbol").to_pylist()) == {"BBB"}


def test_hf_source_download_mode_fetches_only_selected_files(app, hub, tmp_path):
    out = call(app, M + "hf_source", {}, repo="o/ds", split="test", mode="download", cache_dir=str(tmp_path / "cache"))
    assert out["rows"] == 12 and [d[2] for d in hub.downloaded] == ["data/test-00002.parquet"]


def test_hf_source_never_downloads_more_than_its_limits(app, hub):
    with pytest.raises(NodeError, match="max_files"):
        call(app, M + "hf_source", {}, repo="o/ds", max_files=2)  # 3 files match without a split
    with pytest.raises(NodeError, match="max_download_mb"):
        call(app, M + "hf_source", {}, repo="o/ds", split="train", max_download_mb=1e-4)
    assert hub.downloaded == [] and hub.opened == []


def test_hf_source_errors_are_explicit(app, hub, tmp_path):
    with pytest.raises(NodeError, match="repo is empty"):
        call(app, M + "hf_source", {}, repo="")
    with pytest.raises(NodeError, match="not found"):
        call(app, M + "hf_source", {}, repo="missing/ds")
    with pytest.raises(NodeError, match="split='val'"):
        call(app, M + "hf_source", {}, repo="o/ds", split="val")
    hub.gated = True
    with pytest.raises(NodeError, match="gated"):
        call(app, M + "hf_source", {}, repo="o/ds", split="test")
    assert call(app, M + "hf_source", {}, repo="o/ds", split="test", token="hf_x")["rows"] == 12
    assert hub.calls[-1][3] == "hf_x"


def test_hf_source_without_parquet_says_so(app, hub):
    hub.files = ["README.md"]
    with pytest.raises(NodeError, match="no Parquet"):
        call(app, M + "hf_source", {}, repo="o/ds")


# ------------------------------------------------------------------ replay, player, stream
def cspec(**kw):
    base = dict(timestamp="2024-01-02T14:30:00Z", symbol="A", open=1.0, high=2.0, low=0.5, close=1.5, volume=1.0, interval="1m")
    base.update(kw)
    return base


def test_candle_stream_rejects_old_and_incomplete_and_keeps_instruments_apart(app):
    cs = []
    for i in range(3):
        cs.append(call(app, M + "candle_constructor", {}, **cspec(timestamp=(T0 + i * MIN).isoformat()))["candle"])
    h = Harness(app, M + "stream", size=2)
    assert h({"candle": cs[0]})["accepted"] == 1
    assert h({"candle": cs[0]}).get("candle") is None          # duplicate timestamp
    assert h.take()[-1][1]["reason"] == "duplicate timestamp"
    h({"candle": cs[2]})
    h({"candle": cs[1]})                                        # older
    assert h.take()[-1][1]["reason"] == "out of order"
    other = call(app, M + "candle_constructor", {}, **cspec(symbol="B", timestamp=T0.isoformat()))["candle"]
    out = h({"candle": other})
    assert out["accepted"] == 3 and out["window"].num_rows == 1  # B has its own window and order
    inc = call(app, M + "candle_constructor", {"complete": False}, **cspec(symbol="B", timestamp=(T0 + MIN).isoformat()))["candle"]
    assert h({"candle": inc}).get("candle") is None
    assert h.take()[-1][1]["reason"] == "incomplete candle"
    assert h({"candle": cs[2]}) .get("candle") is None
    h.close()


def test_batch_player_plays_in_order_and_signals_the_end(app):
    t = candles(app, 3)
    h = Harness(app, M + "player")
    got = [h({"candles": t}, event="next")["candle"].close for _ in range(3)]
    assert got == [100.5, 101.5, 102.5]
    assert [k for k, _ in h.take()].count("end") == 1
    assert h({"candles": t}, event="next") == {}
    h({"candles": t}, event="restart")
    assert h({"candles": t}, event="next")["index"] == 0
    with pytest.raises(NodeError, match="time order"):
        Harness(app, M + "player")({"candles": cat(candles(app, 2), candles(app, 2))}, event="next")
    shuffled = candles(app, 4).take([3, 0, 2, 1])
    assert Harness(app, M + "player", sort=True)({"candles": shuffled}, event="next")["candle"].timestamp == T0


def test_replay_emits_candles_in_order_with_virtual_time(app, tmp_path):
    p = write_parquet(tmp_path / "r.parquet", raw(6, "AAA"))
    w = wf([("rp", M + "replay", {"path": p, "speed": 0}), ("u", M + "candle_unpack", {})],
           [("rp.candle", "u.candle")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed"
    assert res.nodes["rp"].counters["candles"] == 6
    assert res.output("u", "close") == 105.5  # the last candle


def test_replay_refuses_unsorted_input_unless_told(app, tmp_path):
    r = raw(4)
    p = write_parquet(tmp_path / "u.parquet", r.take([2, 0, 1, 3]))
    res = app.run_sync(wf([("rp", M + "replay", {"path": p})], []), retain_all=True)
    assert res.status != "completed"
    res = app.run_sync(wf([("rp", M + "replay", {"path": p, "sort": True})], []), retain_all=True)
    assert res.status == "completed" and res.nodes["rp"].counters["candles"] == 4


def test_historical_and_live_candles_share_the_registered_type(app):
    for n in ("candle_constructor", "player", "replay", "stream"):
        assert app.nodes.get(M + n).outputs["candle"].type == M + "candle"
    assert app.nodes.get(M + "stream").inputs["candle"].type == M + "candle"


def test_scan_is_cancellable_and_reports_progress(app, tmp_path):
    import sys

    import pyarrow.dataset as ds
    cls = app.nodes.get(M + "parquet_source")
    scan = sys.modules[cls.__module__.rsplit(".", 1)[0] + ".scan"]
    p = write_parquet(tmp_path / "many.parquet", raw(40))
    params = {k: v.default for k, v in cls.parameters.items()}

    class Ctx:
        def __init__(self, cancelled):
            self.cancelled, self.counts, self.events = cancelled, {}, []

        def count(self, k, n=1):
            self.counts[k] = self.counts.get(k, 0) + n

    dset = ds.dataset(p, format="parquet")
    with pytest.raises(NodeError, match="cancelled"):
        scan.scan_dataset(dset, params, Ctx(True))
    seen = []
    table, info = scan.scan_dataset(dset, params, Ctx(False), progress=seen.append)
    assert table.num_rows == 40 and seen and seen[-1]["files_done"] == seen[-1]["files"]
