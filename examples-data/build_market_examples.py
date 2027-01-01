"""Regenerates examples-data/market-sample.parquet (a small synthetic two-symbol minute dataset with a few
deliberate defects) and the market example workflows. Run from the repository root:
    python examples-data/build_market_examples.py
The data is synthetic (seeded random walk): it exercises the pipeline, it is not market data."""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
DATA = "examples-data/market-sample.parquet"


def make_data() -> None:
    rows = {"Date": [], "Ticker": [], "Open": [], "High": [], "Low": [], "Close": [], "Volume": []}
    t0 = dt.datetime(2024, 1, 2, 14, 30, tzinfo=dt.timezone.utc)
    for k, sym in enumerate(("AAA", "BBB")):
        rng = np.random.default_rng(10 + k)
        n = 600
        close = (100 + 50 * k) * np.exp(np.cumsum(rng.normal(0, 0.001 * (1 + k), n)))
        op = np.concatenate([[close[0]], close[:-1]]) * np.exp(rng.normal(0, 0.0003, n))
        hi = np.maximum(op, close) * (1 + rng.uniform(0, 0.0008, n))
        lo = np.minimum(op, close) * (1 - rng.uniform(0, 0.0008, n))
        vol = np.round(rng.lognormal(6, 0.5, n))
        skip = set(range(300, 306)) if sym == "BBB" else set()  # a 6-minute gap in BBB
        for i in range(n):
            if i in skip:
                continue
            for c, v in zip(rows, (t0 + dt.timedelta(minutes=i), sym, op[i], hi[i], lo[i], close[i], vol[i])):
                rows[c].append(v)
    t = pa.table({"Date": pa.array(rows["Date"], pa.timestamp("ns", "UTC")), "Ticker": rows["Ticker"], "Open": rows["Open"],
                  "High": rows["High"], "Low": rows["Low"], "Close": rows["Close"], "Volume": rows["Volume"]})
    (ROOT / "examples-data").mkdir(exist_ok=True)
    pq.write_table(t, ROOT / DATA, compression="zstd")


class W:
    def __init__(self, id_, name, desc):
        self.d = {"id": id_, "name": name, "description": desc, "nodes": [], "connections": []}
        self.n = 0

    def node(self, id_, type_, params=None, col=0, row=0, title=None):
        self.d["nodes"].append({"id": id_, "type": type_, "version": "1.0.0", "title": title, "position": {"x": col * 330.0, "y": row * 190.0},
                                "parameters": params or {}, "disabled": False, "timing": {}})

    def link(self, *pairs):
        for p in pairs:
            a, b = p.split(">")
            self.n += 1
            self.d["connections"].append({"id": f"c{self.n}", "source": dict(zip(("node", "port"), a.split("."))),
                                          "target": dict(zip(("node", "port"), b.split(".")))})

    def save(self, app, name):
        from quanta.graph import save_workflow, workflow_from_dict
        wf = workflow_from_dict({"format": "quanta.workflow", "schema_version": 1, "settings": {}, **self.d})
        app.stamp_requirements(wf)
        save_workflow(wf, ROOT / "workflows" / f"{name}.json")


MD, FT, TH = "quanta.marketdata.", "quanta.features.", "quanta.torch."


def load_chain(w):
    w.node("read", "quanta.parquet.read", {"path": DATA}, 0, 0, "Read Parquet")
    w.node("adapt", MD + "schema_adapter", {"interval": "1m"}, 1, 0, "Schema adapter (Date/Ticker/... -> candles)")


def ex1(app):
    w = W("example-market-inspection", "Example: historical market inspection",
          "Reads the bundled synthetic Parquet file, adapts its vendor columns to candles, validates them, keeps one symbol and plays its "
          "candles into a candlestick plot, one per clock tick. The validator report and the kept count are shown.")
    load_chain(w)
    w.node("valid", MD + "validator", {"on_invalid": "report"}, 2, 0, "Validate")
    w.node("filt", MD + "symbol_filter", {"symbols": "AAA"}, 3, 0, "Symbol filter")
    w.node("player", MD + "player", {}, 4, 0, "Candle player")
    w.node("clock", "quanta.timing.step_clock", {"mode": "free", "count": 240, "interval": 0.002}, 3, 1, "Clock")
    w.node("plot", "quanta.visualization.candles", {"title": "AAA (synthetic)", "history": 120, "period": 5.0, "by": "count"}, 5, 0)
    w.node("rep", "quanta.visualization.text", {"title": "Validation report"}, 3, 2)
    w.node("kept", "quanta.visualization.number", {"title": "Candles kept (AAA)", "decimals": 0}, 4, 2)
    w.link("read.table>adapt.table", "adapt.candles>valid.candles", "valid.candles>filt.candles", "filt.candles>player.candles",
           "clock.tick>player.next", "player.ohlc>plot.value", "valid.report>rep.value", "filt.kept>kept.value")
    return w


def ex2(app):
    w = W("example-market-features", "Example: feature inspection",
          "Computes close, log returns, exponentially weighted volatility, volatility-normalized returns and relative volume from the "
          "bundled synthetic candles, stacks them in a fixed order and shows the feature metadata, validation and a preview.")
    load_chain(w)
    w.node("close", FT + "sma", {"window": 1, "field": "close", "name": "close"}, 2, 0, "Close")
    w.node("ret", FT + "log_return", {"name": "log_return"}, 2, 1)
    w.node("vol", FT + "ew_volatility", {"span": 30, "min_periods": 20, "name": "volatility"}, 2, 2)
    w.node("norm", FT + "vol_normalization", {"span": 30, "min_periods": 20, "name": "normalized_return"}, 2, 3)
    w.node("rv", FT + "relative_volume", {"window": 20, "name": "relative_volume"}, 2, 4)
    w.node("stack", FT + "stack", {}, 3, 2, "Feature stack")
    w.node("meta", FT + "metadata", {}, 4, 1)
    w.node("check", FT + "validation", {"min_valid_fraction": 0.9}, 4, 2)
    w.node("prev", FT + "preview", {"rows": 6, "start": 30}, 4, 3)
    w.node("t_meta", "quanta.visualization.text", {"title": "Feature metadata"}, 5, 1)
    w.node("t_check", "quanta.visualization.text", {"title": "Validation"}, 5, 2)
    w.node("t_prev", "quanta.visualization.text", {"title": "Preview"}, 5, 3)
    w.link("read.table>adapt.table")
    for a, p in zip("abcde", ("close", "ret", "vol", "norm", "rv")):
        w.link(f"adapt.candles>{p}.candles", f"{p}.features>stack.{a}")
    w.link("stack.features>meta.features", "stack.features>check.features", "stack.features>prev.features", "meta.metadata>t_meta.value",
           "check.report>t_check.value", "prev.text>t_prev.value")
    return w


def ex3(app):
    w = W("example-market-training-data", "Example: training data construction",
          "Bundled synthetic candles -> causal features -> windows of 32 candles per symbol -> targets ln(C[t+h]/C[t]) for horizons 5 and 30 "
          "(volatility-normalized) -> chronological split with purging and embargo -> leakage validation -> float32 arrays -> PyTorch tensors "
          "-> TensorDataset -> DataLoader. Shapes, feature names, horizons, counts, date ranges and missing-data statistics are shown.")
    load_chain(w)
    w.node("ret", FT + "log_return", {"name": "log_return"}, 2, 0)
    w.node("vol", FT + "ew_volatility", {"span": 20, "min_periods": 10, "name": "volatility"}, 2, 1)
    w.node("rv", FT + "relative_volume", {"window": 10, "name": "relative_volume"}, 2, 2)
    w.node("stack", FT + "stack", {}, 3, 1, "Feature stack")
    w.node("seq", FT + "sequences", {"context_length": 32, "stride": 1, "max_gap": "1m"}, 4, 1, "Historical sequences")
    w.node("tgt", FT + "targets", {"horizons": "5,30", "normalize": True, "vol_span": 20, "vol_min_periods": 10}, 5, 1, "Targets")
    w.node("split", FT + "split", {"train": 0.7, "val": 0.15, "test": 0.15, "purge": True, "embargo": 5}, 6, 1, "Chronological split")
    w.node("check", FT + "sequence_validation", {"fail_on_error": True}, 7, 0, "Leakage validation")
    w.node("prev", FT + "sequence_preview", {"rows": 3}, 7, 2, "Train preview")
    w.node("bx", FT + "batch", {"batch_size": 0, "fill_invalid": True}, 7, 1, "Train arrays")
    w.node("tx", TH + "from_numpy", {"dtype": "float32"}, 8, 0, "x -> tensor")
    w.node("ty", TH + "from_numpy", {"dtype": "float32"}, 8, 1, "y -> tensor")
    w.node("ds", TH + "tensor_dataset", {}, 9, 0)
    w.node("dl", TH + "dataloader", {"batch_size": 64, "shuffle": True, "seed": 1}, 10, 0)
    w.node("info", TH + "dataset_info", {}, 10, 1)
    w.node("t_seq", "quanta.visualization.text", {"title": "Sequence stats (skipped windows, segments)"}, 4, 2)
    w.node("t_split", "quanta.visualization.text", {"title": "Split report"}, 6, 2)
    w.node("t_check", "quanta.visualization.text", {"title": "Leakage validation"}, 8, 2)
    w.node("t_prev", "quanta.visualization.text", {"title": "Train samples"}, 8, 3)
    w.node("t_info", "quanta.visualization.text", {"title": "Dataset"}, 11, 1)
    w.node("n_batches", "quanta.visualization.number", {"title": "Batches per epoch", "decimals": 0}, 11, 0)
    w.link("read.table>adapt.table")
    for a, p in zip("abc", ("ret", "vol", "rv")):
        w.link(f"adapt.candles>{p}.candles", f"{p}.features>stack.{a}")
    w.link("stack.features>seq.features", "seq.samples>tgt.samples", "adapt.candles>tgt.candles", "tgt.samples>split.samples",
           "split.train>check.train", "split.val>check.val", "split.test>check.test", "split.train>prev.samples", "split.train>bx.samples",
           "bx.x>tx.array", "bx.y>ty.array", "tx.tensor>ds.inputs", "ty.tensor>ds.targets", "ds.dataset>dl.dataset", "ds.dataset>info.dataset",
           "seq.stats>t_seq.value", "split.report>t_split.value", "check.report>t_check.value", "prev.text>t_prev.value",
           "info.info>t_info.value", "dl.batches>n_batches.value")
    return w


if __name__ == "__main__":
    from quanta.app import Quanta
    make_data()
    app = Quanta([str(ROOT / "extensions")])
    app.load_extensions()
    for name, fn in (("example-market-inspection", ex1), ("example-market-features", ex2), ("example-market-training-data", ex3)):
        fn(app).save(app, name)
        print("wrote", name)
