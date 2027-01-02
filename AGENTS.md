# AGENTS.md: QUANTA

Domain-agnostic visual dataflow environment. Python backend (`backend/quanta`), Vue 3 + Vue Flow frontend
(`frontend/src`), functionality shipped as extensions (`extensions/quanta-*`). This file is the entry point for
AI coding agents. Read it, then load only the reference file for the area you touch (table below).

## Load only what you need

| Working on | Read next |
|---|---|
| Engine, scheduling, events, run API, workflow model, validation, subgraphs, types | [docs/agent/backend.md](docs/agent/backend.md) |
| Frontend (nodes, palette, menus, stores, styles) | [docs/agent/frontend.md](docs/agent/frontend.md) |
| Adding or changing a node, type or extension; extension loading/install | [docs/agent/extensions.md](docs/agent/extensions.md) |
| Running or choosing tests, env setup, build | [docs/agent/testing.md](docs/agent/testing.md) |
| `quanta.torch`, `quanta.marketdata`, `quanta.features`, `quanta.parquet` | [docs/agent/ml-market.md](docs/agent/ml-market.md) |

Existing human docs (authoritative for semantics; link, do not copy): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/TIMING.md](docs/TIMING.md), [docs/EXTENSION_DEVELOPMENT.md](docs/EXTENSION_DEVELOPMENT.md) (1670 lines, read by
section number), [docs/EXTENSIONS.md](docs/EXTENSIONS.md) (generated catalog: every bundled node),
[docs/VISUALIZATION.md](docs/VISUALIZATION.md), [docs/TORCH.md](docs/TORCH.md), [docs/MARKET.md](docs/MARKET.md),
[docs/USER_GUIDE.md](docs/USER_GUIDE.md), [CHANGELOG.md](CHANGELOG.md), [SECURITY.md](SECURITY.md).

## Task to location

| Task | Where |
|---|---|
| New node in an existing extension | `extensions/quanta-<x>/nodes/*.py` (a `Node` subclass), add it to that module's node list, which `register(api)` unpacks in `extensions/quanta-<x>/__init__.py`; test `tests/test_<x>_extension.py`; regenerate the catalog entry in docs/EXTENSIONS.md |
| New extension | new dir `extensions/quanta-<x>/` with `quanta.toml` + `__init__.py:register`; **add `!/extensions/quanta-<x>/` to `.gitignore` or Git will not see it**; docs/agent/extensions.md |
| New data type | `api.register_type(TypeDef(...))` inside an extension's `register`; core built-ins are only in `backend/quanta/types/builtin.py` |
| Scheduling / activation / publication behavior | `backend/quanta/engine/runtime.py` (`Run`), spec in docs/TIMING.md |
| Per-node auto-run switch | `NodeInstance.auto_run` (`graph/model.py`), `_NodeRT.auto_on` and `Run.set_auto_run` (`engine/runtime.py`), `POST /api/runs/{id}/auto_run` |
| Workflow JSON shape, migration | `backend/quanta/graph/model.py`, `graph/io.py` (`migrate`) |
| Validation rules, connection checks | `backend/quanta/graph/validate.py`, `graph/generics.py`, `graph/subgraph.py` |
| REST/WebSocket endpoint | `backend/quanta/server/app.py` (`create_app`), client wrapper `frontend/src/api.ts` |
| CLI command | `backend/quanta/cli.py` (`main`, `cmd_*`) |
| Node UI (header, ports, display) | `frontend/src/components/QuantaNode.vue` |
| Icon / button / style | the component using it; global CSS `frontend/src/style.css` |
| Canvas shortcuts, copy/paste, file actions | `frontend/src/App.vue`, `frontend/src/editor/clipboard.ts`, `components/MenuBar.vue` |
| Drag a port to empty canvas (node menu), rewire an occupied input | `frontend/src/App.vue`, `components/ConnectMenu.vue`, `editor/connect.ts`; backend `graph/validate.py: compatible_nodes` |
| Palette | `components/Palette.vue`, `editor/palette.ts`, `stores/palette.ts` |
| Parameter inspector | `components/Inspector.vue`, `ParamField.vue` |
| Plots / displays | `components/VizView.vue`, `viz/plot.ts`, docs/VISUALIZATION.md |
| Editor state (document) | `frontend/src/stores/workflow.ts`; run state `stores/runtime.ts`; node catalog `stores/catalog.ts` |
| Extension install / enable / lock file | `backend/quanta/extensions/service.py`, `loader.py`, `lockfile.py`, `packages.py`; UI `components/Extensions.vue` |
| Public SDK surface for extensions | `backend/quanta/sdk/` (`__init__.py` exports), `backend/quanta/extensions/api.py` |

## Architectural invariants (do not break; details in docs/ARCHITECTURE.md and docs/TIMING.md)

1. **Domain-independent core.** `backend/quanta` imports no numerical/ML/hardware library. Domain code lives only in extensions.
   Core type ids: `core.*` (`bool int float string bytes list dict any event file`).
2. **Native object exchange.** Values move between nodes as the same Python objects, never copied or serialized in-process.
   Published outputs are read-only by convention. The frontend never receives bulk data, only definitions, states, metadata and bounded previews.
3. **Typed ports.** Compatibility: `core.any` input accepts anything; same type, ancestor via `parent`, or an explicit `register_compatibility`. No implicit conversion; `core.any` outputs do not feed typed inputs. The backend check is authoritative; the frontend only mirrors it.
4. **Explicit event choreography.** Data ports carry the latest published value (one connection per input); event ports carry discrete `Event`s (fan-in allowed). Every node has control ports `@exec`, `@publish` (in), `@done`, `@error` (out).
5. **Execution is separate from publication.** `@exec` starts an activation; outputs are committed atomically on return; `@publish` (if connected) holds results until triggered. Engine guarantee: outputs are visible before any event from that activation is delivered.
6. **Automatic policy is separate from enablement.** `auto` (`all_new | any_new | once | never`) decides what triggers a node automatically. `disabled` removes the node from the run. `auto_run` (per instance; `null`/missing = on) only suppresses automatic triggering; the node still receives and retains data and responds to `@exec`/`@publish`.
7. **Node lifecycle.** One instance per node per run: `setup` (once, before first activation) -> `process` per activation / `generate` for sources -> `teardown` always at close; `reset`, `cancel` cooperative. Resources have ownership rules (`sdk/resources.py`).
8. **Extension isolation.** Extensions import only `quanta.sdk`. Node ids are `<extension id>.<name>` and are permanent (saved workflows hold them). One failing extension never blocks the others (statuses, e.g. `missing_dependency`). Extensions run in-process in the shared environment (not sandboxed).
9. **Headless first.** The engine never imports the server or frontend. A workflow runs via `quanta run` with identical semantics. Engine changes must work in both run modes: deterministic (discrete events + delta cycles) and realtime.
10. **Hard-to-reverse surfaces:** SDK public names, identifier scheme, workflow JSON shape and `schema_version`, cycle/state-boundary semantics. Changes need migration or an alias (aliases keep old node ids loading).

Ownership: types -> `quanta.types`; graph model/validation/flattening -> `quanta.graph`; scheduling/lifecycle/events -> `quanta.engine`; node definitions registry -> `quanta.registry`; loading/installing extensions -> `quanta.extensions`; transport only -> `quanta.server`; UI state -> frontend stores. Subgraphs are flattened before running (`graph/subgraph.py: flatten`); the engine sees a flat graph.

## Exploring efficiently

- Enumerate with Git, never by recursive listing: `git ls-files <dir>`, `git ls-files | rg <pattern>`, `rg -l <symbol> backend frontend/src tests`, `rg -n "^(class|def|async def) " <file>`.
- Read files by range (`view --start/--end`); `engine/runtime.py` is 1347 lines, `extensions/service.py` ~1000, `docs/EXTENSION_DEVELOPMENT.md` 1670. Find the symbol first, then read around it.
- Never traverse: `.venv/`, `frontend/node_modules/`, `frontend/dist/`, `__pycache__/`, `.pytest_cache/`, `.quanta/` (runtime state), `.git/`, `*.egg-info/`, `uv.lock`, `frontend/package-lock.json`, `examples-data/*.parquet`. Do not open lock files or `docs/EXTENSIONS.md` whole (generated, ~900 lines); grep it.
- Tracked file count is ~375; `git ls-files` is cheap. Per-extension layout is uniform: `quanta.toml`, `__init__.py`, `nodes/`.
- `.gitignore` caveats: `/extensions/*` and `/workflows/*` are allowlists. A new extension dir or workflow is silently untracked until added. `extensions/quanta-random/` exists locally but is untracked for this reason. `/IDEAS.md` is a local backlog (see below).

## Commands (run from the repo root; `PY` = `.venv/Scripts/python.exe` on Windows, `.venv/bin/python` on POSIX)

```
uv sync --locked --extra server --extra dev          # env incl. extension packages (default group); add --extra torch for CPU PyTorch
uv sync ... --inexact                                # keep hand-installed packages (e.g. a CUDA torch); otherwise sync removes them
PY -m pytest tests/test_<area>.py -q -p no:cacheprovider   # focused
PY -m pytest tests -q -p no:cacheprovider                  # full, ~2-4 min
PY -m quanta run workflows/demo-arithmetic.json            # headless smoke (CI runs this)
PY -m quanta serve                                         # API + built UI on 127.0.0.1:8765
npm --prefix frontend ci && npm --prefix frontend run build   # typecheck (vue-tsc) + bundle
npm --prefix frontend test                                 # node --test on frontend/tests (pure editor logic)
npm --prefix frontend run dev                              # Vite on 127.0.0.1:5173, proxies /api to :8765
```

## Conventions

- Do not push or publish without explicit user approval. Commit only the files you changed (other agents may have uncommitted work in the tree).
- Keep each file's existing line endings (mixed CRLF/LF); CRLF warnings from Git are harmless.
- Ideas the user mentions for later go into `IDEAS.md` (local, gitignored) and are not implemented until asked; remove entries once implemented.
- Tests that need optional packages fail at collection when they are missing (`pyarrow`, `torch`...). That is an environment problem, not a regression; see docs/agent/testing.md.
- A node's output value of `None` fails validation: omit the key instead.

## Keeping this documentation true (required)

When your change alters architecture, a public interface (SDK, REST/WebSocket, workflow JSON, CLI), a significant file location, execution semantics, or a development/test procedure, update in the SAME task: this file and the relevant `docs/agent/*.md`, plus the human doc that owns the semantics (TIMING/ARCHITECTURE/EXTENSION_DEVELOPMENT/USER_GUIDE) and `CHANGELOG.md`. Describe only what is implemented and verified in code; verify every path and symbol you write with `git ls-files`/`rg`. Remove stale lines instead of appending contradictions.
