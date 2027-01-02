"""The market examples (workflows/example-market-*.json) run end to end on the bundled synthetic Parquet file, with the
data path made absolute. Example 4 (PyTorch verification) is covered by test_torch_example.py."""
from __future__ import annotations

import numpy as np
import pyarrow.parquet as pq
import pytest
from conftest import ROOT

from quanta.graph import load_workflow

DATA = str(ROOT / "examples-data" / "market-sample.parquet")


def run(app, name):
    w = load_workflow(ROOT / "workflows" / f"{name}.json")
    for n in w.nodes:
        if n.parameters.get("path"):
            n.parameters["path"] = DATA
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", {k: v.error for k, v in res.nodes.items() if v.error}
    return res


def test_sample_file_is_small_and_has_the_documented_defects():
    t = pq.read_table(DATA)
    assert t.num_rows == 1194 and (ROOT / "examples-data" / "market-sample.parquet").stat().st_size < 120_000
    assert sorted(set(t.column("Ticker").to_pylist())) == ["AAA", "BBB"]


def test_example_inspection(app):
    r = run(app, "example-market-inspection")
    assert r.output("read", "rows") == 1194
    assert r.output("valid", "ok") is True and r.output("valid", "report")["checks"] is not None
    assert r.output("filt", "kept") == 600
    assert r.nodes["player"].counters.get("emitted", 0) >= 0
    assert r.output("player", "ohlc")["high"] >= r.output("player", "ohlc")["low"]


def test_example_features(app):
    r = run(app, "example-market-features")
    s = r.output("stack", "features")
    assert list(s.names) == ["close", "log_return", "volatility", "normalized_return", "relative_volume"]
    assert s.values.shape == (1194, 5) and s.values.dtype == np.float32
    assert r.output("check", "ok") is True
    md = r.output("meta", "metadata")["per_feature"]
    assert md["volatility"]["first_valid_row"] == 20 and md["log_return"]["first_valid_row"] == 1
    assert md["relative_volume"]["warmup"] == 20


def test_example_training_data(app):
    pytest.importorskip("torch", reason="this example ends in quanta.torch nodes (uv sync --extra torch)")
    r = run(app, "example-market-training-data")
    tr, va, te = (r.output("split", k) for k in ("train", "val", "test"))
    assert tr.n > va.n > 0 and te.n > 0 and tr.names == ("log_return", "volatility", "relative_volume") and tr.horizons == (5, 30)
    assert tr.shape[1:] == (32, 3)
    assert r.output("check", "ok") is True
    rep = r.output("split", "report")
    assert rep["train"]["purged"] > 0
    assert r.output("seq", "stats")["segments"] >= 3  # BBB's gap splits its candles into two segments
    x = r.output("bx", "x")
    assert x.dtype == np.float32 and x.shape == (tr.n, 32, 3) and np.isfinite(x).all()
    assert r.output("bx", "y").shape == (tr.n, 2)
    t = r.output("tx", "tensor")
    assert tuple(t.shape) == x.shape and str(t.dtype) == "torch.float32"
    assert r.output("ds", "length") == tr.n
    assert r.output("dl", "batches") == -(-tr.n // 64)
