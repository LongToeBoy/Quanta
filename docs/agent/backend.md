# Backend reference (agent)

Package `backend/quanta` (installed editable; `import quanta`). Semantics live in [../ARCHITECTURE.md](../ARCHITECTURE.md) and [../TIMING.md](../TIMING.md); this file maps them to code.

## Module map

| Module | Role | Key symbols |
|---|---|---|
| `app.py` | Facade used by CLI, server, tests | `Quanta` (`load_extensions`, `validate`, `prepare`, `run_sync`, `trust`, `untrusted_code`, `stamp_requirements`), `default_extension_paths` |
| `cli.py` | `quanta` command | `main`; `cmd_nodes/extensions/ext/validate/run/serve`. Subcommands: nodes, extensions, ext (plan, install, enable, disable, uninstall, lock, packages), validate, run, serve |
| `graph/model.py` | Workflow JSON model (pydantic, open to extra fields) | `Workflow`, `NodeInstance` (`disabled`, `auto_run`, `timing`, `interface`, `subgraph`), `Connection`, `PortRef`, `SubgraphDef`, `Requirements` |
| `graph/io.py` | Load/save/migrate | `load_workflow`, `save_workflow`, `migrate`, `workflow_from_dict`, `update_requirements`, `WorkflowFormatError` |
| `graph/validate.py` | Static validation | `validate_workflow`, `ValidationReport`, `check_connection`, `check_ports`, `find_cycle`, `resolve_mode` |
| `graph/generics.py` | `$T` generic port binding | see EXTENSION_DEVELOPMENT section 16 |
| `graph/subgraph.py` | Subgraphs: flatten, convert, expand, interface edits | `flatten`, `convert_to_subgraph`, `expand_subgraph`, `apply_subgraph_interface`, `definition_issues` |
| `graph/composites.py` | Reusable subgraph store | `CompositeStore`, `add_composite` |
| `graph/interface.py`, `sdk/interface.py` | Per-instance dynamic ports | `PortSpec`, `parse_interface` |
| `graph/issues.py` | `Issue` (severity, code, node, port...) | codes asserted in tests, e.g. `missing_definition`, `unconnected_input` |
| `engine/runtime.py` | Scheduler and lifecycle (single file) | `Engine` (`prepare`, `run`, `run_sync`), `Run`, `RunOptions`, `RunResult`, `NodeState`, `Activation`, `_NodeRT`, `WorkflowInvalid`, `UntrustedCode` |
| `registry/nodes.py` | Node definition registry | `NodeRegistry`, `NodeEntry`, `RegistrationError`; `registry/core_nodes.py`: `SubgraphInstance`, `GroupInput`, `GroupOutput` (structural) |
| `types/` | Type system | `registry.py` (`TypeDef`, `TypeRegistry`), `builtin.py` (core.* types), `codec.py` (`ValueCodec`), `values.py` (`Event`, `Meta`, `FileRef`) |
| `sdk/` | Public extension API (stable surface) | `Node`, `NodeError`, `Input`, `Output`, `EventInput`, `EventOutput`, `Parameter`, `Resource`, `resource_type`, `TypeVar`; `__init__.py` is the export list |
| `runtime/` | Per-activation contexts, secrets, trust | `context.py` (`ActivationContext`, `SourceContext`, `StreamContext`, `Stream`), `trust.py`, `secrets.py` |
| `extensions/` | Discovery, loading, install | see [extensions.md](extensions.md) |
| `server/app.py` | FastAPI transport | `create_app(quanta, workflows_dir, static_dir)` |

## Engine layout (`engine/runtime.py`, one file; use `rg -n "def <name>"`)

- Construction: `Run.__init__`; per-node runtime state `_NodeRT` (`auto`, `auto_on`, `once_done`, `consumed`, `pending`, `held`, `busy`).
- Policy resolution: `_resolve_auto` (sources and nodes with `@exec` connected resolve to `never`; else `timing.auto` override, class `auto`, event-input nodes -> `never`, default `all_new` with data inputs else `once`). Readiness: `_ready` (requires `auto_on`).
- Activation: `_make_activation` (snapshots inputs), `_invoke`, `_commit`, `_hold_or_commit`, `_publish_held`, `_fail`.
- Realtime mode: `_main_rt`, `_react_rt`, `_admit_rt`, `_run_act_rt`, `_start_sources`, `_source_task`.
- Deterministic mode: `_main_det`, `_settle`, `_admit_det`, `_run_node_det`, dirty set `_det_dirty`.
- External control (thread-safe via `_on_loop`): `cancel`, `set_parameter`, `set_auto_run` (`_set_auto_run`), `send_event` (`_send_event`).
- Events emitted (plain dicts through `_emit`, listeners + WebSocket): `run_started`, `node_state`, `node_stats`, `node_display`, `node_publish`, `node_auto`, `run_finished`; `node_progress`/`node_log` are documented in ARCHITECTURE.
- `Run.execute`, `Run.close`, `snapshot`.

### Auto-run switch (implemented)
`NodeInstance.auto_run`: `None`/missing = on. `_NodeRT.auto_on = cfg.auto_run is not False`. Off: `_ready` is false and the `once` start is skipped; data still arrives, `consumed` bookkeeping unchanged, `@exec`, `@publish` and event inputs still activate the node. `Run.set_auto_run` at runtime: turning on re-evaluates readiness (deterministic: adds to `_det_dirty`; realtime: `_react_rt`), so data already consumed does not re-run; a `once` node whose start was skipped starts once (`once_done`). Tests: `tests/test_auto_run.py`.

## Server (`server/app.py`)

`create_app` defines all routes inside one function. Run endpoints: `POST /api/runs`, `GET /api/runs`, `GET /api/runs/{id}`, `POST /api/runs/{id}/cancel|event|parameter|auto_run`, WebSocket `/api/ws`. Others: `/api/health`, `nodes`, `types`, `extensions*`, `packages/*`, `workflows*`, `validate`, `check-connection`, `interface`, `nodes/{type_id}/template`, `trust*`, `subgraphs/*`, `composites*`. Frontend wrappers are in `frontend/src/api.ts`. New endpoint: add route here, wrapper in `api.ts`, test in `tests/test_server.py`, list in ARCHITECTURE section 7.

## Where to change X

- Run semantics -> `engine/runtime.py` + TIMING.md + `tests/test_engine.py`/`test_timing.py` (must pass in both modes).
- Workflow field -> `graph/model.py` (nullable/defaulted so old files load), `graph/io.py: migrate` if shape changes, frontend `types.ts`, `stores/workflow.ts`.
- Validation issue -> `graph/validate.py` (plus `graph/subgraph.py: definition_issues` for subgraph definitions), assert the `Issue.code` in `tests/test_graph.py`.
- Core type -> `types/builtin.py` only if truly domain-free; otherwise an extension.
