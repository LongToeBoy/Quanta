# Development and testing reference (agent)

`PY` = `.venv/Scripts/python.exe` (Windows) or `.venv/bin/python`. Run from the repo root. Python >= 3.11 (CI: 3.11 Linux, 3.13 Windows/macOS), Node ^22.13 or >=24.

## Environment

```
uv sync --locked --extra server --extra dev                 # .venv: quanta editable, fastapi/uvicorn, pytest/httpx AND the extension packages
uv sync --locked --extra server --extra dev --extra torch   # also PyTorch (CPU wheels from the pytorch-cpu index)
npm --prefix frontend ci                                    # frontend/node_modules
```
Why packages used to vanish: `uv sync` is exact, so it uninstalls everything not in `uv.lock`, including anything added with `uv pip install` (the in-app extension installer also uses `uv pip`). The extension packages are now in the lock: `pyproject.toml` has extra `extensions` and a dependency group `extensions` listed in `[tool.uv] default-groups`, so a plain sync keeps them. `torch` is a separate opt-in extra (large); a sync without `--extra torch` removes it. To keep any other hand-installed package (for example a CUDA build of torch) sync with `--inexact`.

Hardware: the lock resolves torch from `https://download.pytorch.org/whl/cpu` (macOS uses PyPI wheels). No GPU backend is required to install or test; tests run on CPU. For CUDA/ROCm: `uv pip install torch --index-url <matching index>`, then only sync with `--inexact`. CUDA behavior is unverified on this project.

When an extension gains a Python dependency: add it to that extension's `quanta.toml` AND to `extensions` in `pyproject.toml`, run `uv lock`, commit `uv.lock`. `tests/test_dependency_extras.py` fails if they drift. `tzdata` is listed for Windows (pyarrow raises `The zoneinfo module or pytz package must be installed` without it). `pyusb` and `hidapi` are optional inside `quanta.usb`. A missing package shows up as `missing_definition ... is not installed` failures (an extension silently failed to load; check `PY -m quanta extensions`). Test modules for torch and pyarrow are not collected when those packages are absent; the pytest header says so (`tests/conftest.py`).

## Run

| Need | Command |
|---|---|
| Headless workflow | `PY -m quanta run workflows/demo-arithmetic.json` (also `--json`, `-v`, `--trust`, `--no-side-effects`) |
| Validate only | `PY -m quanta validate <file> --json` |
| List nodes / extensions | `PY -m quanta nodes`, `PY -m quanta extensions` |
| Server + UI | `npm --prefix frontend run build`, then `PY -m quanta serve` (http://127.0.0.1:8765, `--workflows workflows`, `--static frontend/dist`) |
| Frontend dev | `PY -m quanta serve` in one shell, `npm --prefix frontend run dev` in another |
| Frontend check | `npm --prefix frontend run build` (vue-tsc + vite); `npm --prefix frontend run typecheck`; `npm --prefix frontend test` (`node --test tests/`, Node >= 22.18) |

## Tests

Config: `[tool.pytest.ini_options] testpaths = ["tests"]` in `pyproject.toml`. Use `-p no:cacheprovider` to avoid `.pytest_cache` writes. Full suite about 2 to 4 minutes; run a focused set first.

Fixtures (`tests/conftest.py`): `app` (a `Quanta` over `extensions/` with a temp data dir and extensions loaded), `wf(nodes, connections, **kw)` (nodes are `(id, type, params[, extra])`; a bare type name resolves to `quanta.demo.<type>`, `extra` is merged into the node dict e.g. `{"auto_run": False}`), `make_extension(root, dirname, ext_id, code, ...)` for throwaway extensions. `tests/nodekit.py: Harness` calls a node's `process` directly with a real context. `tests/http_server.py` is a local test server.

| Area | Focused command (append `-q -p no:cacheprovider`) |
|---|---|
| Engine, scheduling, modes | `PY -m pytest tests/test_engine.py tests/test_timing.py tests/test_auto_run.py tests/test_streaming_performance.py tests/test_regressions.py` |
| Graph, validation, generics, subgraphs, dynamic ports | `tests/test_graph.py tests/test_generics.py tests/test_subgraph.py tests/test_dynamic_interface.py` |
| Types, codec | `tests/test_types.py tests/test_codec.py` |
| Server / REST / WebSocket | `tests/test_server.py` |
| Extension loading, install, safety, SDK docs | `tests/test_extensions.py tests/test_extension_manager.py tests/test_release_extension_safety.py tests/test_documented_sdk.py tests/test_resources.py` |
| One bundled extension | `tests/test_<name>_extension.py` (audio, binary, code, collections, controls, files, http, logic, market_data, market_features, math, network, numpy, parquet, process, recording, serial, serialization, sqlite, state, string, time, torch_*, usb, video, visualization) |
| Example workflows | `tests/test_integration_example.py tests/test_integration_examples.py tests/test_release_examples.py tests/test_market_examples.py tests/test_torch_example.py` |
| Frontend | none; run the build |

Single test: `PY -m pytest tests/test_engine.py::test_name -q`. Timing tests depend on wall-clock; rerun an isolated failure before concluding a regression. Any engine change must be checked in deterministic and realtime mode.

CI (`.github/workflows/ci.yml`): `uv sync --locked --extra server --extra dev`, `pytest -q`, `quanta run workflows/demo-arithmetic.json` on three OSes; frontend `npm ci` + `npm run build`. CI does not install optional extension packages, so optional-dependency tests are not covered there.

## Ignore-file review (`.gitignore`)

Covered correctly: `.venv*/`, `__pycache__/`, `*.egg-info/`, `build/`, `dist/` (so `frontend/dist`), `.pytest_cache/`, tool caches, `node_modules/`, `*.tsbuildinfo`, `.quanta/` (runtime state: extensions, composites, locks), secrets, editor files, `/IDEAS.md`.
Fixed in the same change as this file: added `frontend/.vite/`, `.cache/`, `*.pt *.pth *.ckpt *.safetensors *.npy *.npz *.sqlite *.sqlite3 *.db`. Still deliberately absent: `*.parquet` (the tracked `examples-data/market-sample.parquet` must stay tracked) and any Hugging Face cache rule (the cache directory is the node's `cache_dir` parameter or the Hugging Face default, outside the repo unless set to a repo path). There is no `.ignore`/`.rgignore`: ripgrep and fd honor `.gitignore`, but plain `ls`/`find`/editors do not, so use `git ls-files`. `/extensions/*` and `/workflows/*` are allowlists (new items must be added).
