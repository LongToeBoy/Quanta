# Market data, features and PyTorch: the four extensions

Four independently installable extensions; the core knows nothing about markets or PyTorch. Each uses only the public SDK and declares
its dependencies in `quanta.toml`. Nothing here contains a model, strategy, evaluator, trader or broker integration.

| Extension | Folder | Category | Requires (extensions) | Python packages |
|---|---|---|---|---|
| `quanta.parquet` | `extensions/quanta-parquet/` | Data / Parquet | none | `pyarrow>=14` |
| `quanta.marketdata` | `extensions/quanta-market-data/` | Market / Data | `quanta.parquet` | `pyarrow`, `numpy`, `huggingface_hub>=0.24` (imported only by the Hugging Face nodes) |
| `quanta.features` | `extensions/quanta-market-features/` | Market / Features | `quanta.marketdata`, `quanta.numpy` | `numpy>=1.24`, `pyarrow>=14` |
| `quanta.torch` | `extensions/quanta-torch/` | Machine Learning / PyTorch | `quanta.numpy` | `torch`, `numpy>=1.24` |

Node inventories with one line per node: [EXTENSIONS.md](EXTENSIONS.md). Details: each extension's README; PyTorch, devices and GPU setup:
[TORCH.md](TORCH.md).

## Installation

From the project virtual environment, install the Python packages of the extensions you use (Quanta shows the plan and asks first):

```
pip install pyarrow numpy                  # parquet, market data, features
pip install huggingface_hub                # only for Hugging Face dataset nodes
pip install torch                          # CPU build; for CUDA / ROCm / XPU use the command from pytorch.org for your driver
```

Quanta never installs a driver or a PyTorch build on its own. `quanta.features` and `quanta.torch` are independent: features produce NumPy
arrays, PyTorch converts them (`NumPy to Tensor` shares memory when the layout allows).

## Data contracts

* **Candle batch** (`quanta.marketdata.candles`, an Arrow table): `timestamp` (UTC, START of the interval), `symbol`, `open`, `high`, `low`,
  `close`, `volume` plus optional columns. Adapter configuration (`mapping`, `timestamp_unit`, `naive_timezone`, `timestamp_refers_to`,
  constants for symbol/interval/exchange/...) is documented in the market-data README; nothing is guessed silently.
* **Candle** (`quanta.marketdata.candle`): the same fields for one candle, identical whether it comes from a file, a replay or a live feed.
* **Feature series** (`quanta.features.series`): float32 `[rows, features]`, ordered names, candle START timestamps, instrument codes, validity
  masks, per-feature configuration. Row `i` aligns with candle row `i`.
* **Sample set** (`quanta.features.samples`): lazy windows `[samples, time, features]`, observation times (END of the last candle), targets per
  horizon with resolution times. Batches become `float32` arrays `x [B, T, F]` and `y [B, H]`.

## Mathematical definitions

See [the features README](../extensions/quanta-market-features/README.md#mathematics). Indexing, warm-up and the causality rules are in the
same file.

## Examples

| Workflow | Shows |
|---|---|
| `example-market-inspection` | Parquet → schema adapter → validator → symbol filter → candle player → candlestick plot |
| `example-market-features` | close, log returns, EW volatility, normalized returns, relative volume; metadata, validation, preview |
| `example-market-training-data` | candles → features → windows → targets → chronological split with purge/embargo → leakage validation → arrays → tensors → DataLoader |
| `example-torch-verification` | synthetic regression on the CPU (or an accelerator you select): forward, loss, backward, Adam, falling loss, checkpoint save and load |

The first three read `examples-data/market-sample.parquet`, a tiny **synthetic** random-walk dataset (two symbols, minute candles, one
deliberate 6-minute gap). It is not market data. `python examples-data/build_market_examples.py` regenerates the file and the workflows.
Run from the repository root (the data path is relative).

## Limitations

* No real market dataset was inspected. The Hugging Face adapter is generic; `mito0o852/OHLCV-1m` returned an authorization error and
  `paperswithbacktest/Stocks-1Min-Price` is gated (manual approval, license "other"), so their real schemas are unverified. Tests use a fake Hub.
* Features and sequences are built in memory (float64 working columns); chunk very large tables by symbol. Recursive features (EW volatility,
  EMA, and what depends on them) run a Python loop per segment (~0.3 M rows/s); windowed ones are vectorized (~10 M rows/s).
* Exchange calendars and corporate actions are not modeled: holidays appear as gaps, adjustments are whatever the source holds.
* CUDA, ROCm, MPS and XPU paths are implemented and detected at runtime but were not run on real hardware (see TORCH.md for what is verified).
* Security: the Hugging Face nodes use the network and a token taken from a `secret` parameter; Parquet/CSV nodes read and write any file your
  account can. See SECURITY.md.
