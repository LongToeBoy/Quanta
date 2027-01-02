# ML and market-data extensions (agent)

Human docs: [../TORCH.md](../TORCH.md) (types, 60 nodes, devices, gradient lifecycle, update locks, checkpoints, reproducibility, limits), [../MARKET.md](../MARKET.md) (contracts, math definitions, examples, limitations), per-extension `README.md`.

| Extension id | Dir | Code | Tests |
|---|---|---|---|
| `quanta.parquet` (needs pyarrow, numpy) | `extensions/quanta-parquet/nodes/` `io.py table.py expr.py convert.py types.py` | tables and Parquet I/O | `tests/test_parquet_extension.py` |
| `quanta.marketdata` (pyarrow, numpy, huggingface_hub; requires quanta.parquet) | `extensions/quanta-market-data/nodes/` `core.py sources.py adapt.py filters.py scan.py analysis.py hub.py model.py stream.py` | market types, sources, quality checks, HF datasets | `tests/test_market_data_extension.py` |
| `quanta.features` (numpy, pyarrow; requires marketdata, numpy) | `extensions/quanta-market-features/nodes/` `features.py engine.py manage.py model.py sequence.py` | feature engine, labels, `ChronologicalSplit` in `sequence.py` | `tests/test_market_features_extension.py` |
| `quanta.torch` (torch, numpy) | `extensions/quanta-torch/nodes/` `common.py` (types, `STATE`), `devices.py backends.py tensors.py data.py models.py training.py checkpoint.py repro.py` | native tensors/models/optimizers | `tests/test_torch_{types,devices,tensors,data,models,training,checkpoint,repro,example}.py` |
| market examples | `workflows/example-market-*.json`, `workflows/example-torch-verification.json`; data `examples-data/market-sample.parquet`, generator `examples-data/build_market_examples.py` (synthetic data) | | `tests/test_market_examples.py`, `tests/test_torch_example.py` |

Invariants: the core never imports torch or pyarrow; tensors, tables and models cross ports as native objects; look-ahead safety is a design requirement of the feature/label/split code (`tests/test_market_features_extension.py` covers it; add a test with any change); CUDA and other hardware backends are unverified (no GPU on the dev machine; CI does not install torch); Hugging Face dataset schemas are unverified.

Environment: these tests fail at collection without their packages (`pyarrow`, `torch`). Install into the venv per testing.md before judging failures.
