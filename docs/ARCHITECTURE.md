# QUANTA architecture

Status: covers Milestones 1 (core contracts) and 2 (finite execution engine).
Everything here is domain-agnostic. The core ships infrastructure; extensions ship functionality.

## 1. Layers and boundaries

```
frontend (Vue, M3)  ──HTTP/WS──▶  quanta.api (FastAPI, M3/M5)
                                      │
             ┌────────────────────────┼─────────────────────────┐
             ▼                        ▼                         ▼
      quanta.graph             quanta.engine              quanta.extensions
  (workflow model, schema,   (planning, scheduling,     (manifest, discovery,
   migration, validation)     lifecycle, events)         loading, staging)
             │                        │                         │
             └──────────────┬─────────┴───────────┬─────────────┘
                            ▼                     ▼
                     quanta.registry        quanta.types
                   (node definitions)     (type registry)
                            ▲                     ▲
                            └────── quanta.sdk ───┘   ◀── the only import surface for extensions
```

* `quanta.sdk` is the public contract. Extensions import only from it. The demo extension
  follows that rule and gets no special access.
* The engine never imports the API or frontend. A saved workflow runs headless through
  `python -m quanta run workflow.json`.
* The frontend never carries computational data. It receives definitions, states, metadata and
  bounded previews.

## 2. Type system

* A type is a `TypeDef` with a namespaced id (`core.float`, `myext.tensor`), a display name, a
  port color, and optional hooks: `validator`, `constraint_checker`, `metadata` (shape, dtype...),
  `preview`, `serialize`/`deserialize`.
* The built-ins are `core.bool, core.int, core.float, core.string, core.bytes, core.list,
  core.dict, core.any, core.event, core.file`. The core imports no numerical library.
* Compatibility of an output type O with an input type I (the backend check is authoritative):
  1. `I == core.any` -> compatible.
  2. `O == I`, or I is an ancestor of O via `parent` (subtyping), or an extension declared an
     explicit rule `O -> I` -> base-compatible.
  3. Constraints: the input port may declare constraints (`{"ndim": 2, "dtype": "float32"}`).
     If the input type has a `constraint_checker`, it decides. Otherwise every constrained key
     must be declared with an equal value on the output port (`None` or `"*"` means "any").
* `core.any` outputs do not connect to typed inputs. Nothing converts silently; use explicit
  conversion nodes (the demo ships `int -> float` as an example).
* Runtime validation of values against port types is on by default and can be switched off
  per run.

## 3. Node contract

```python
class MyNode(Node):
    identifier = "myext.something"       # must start with the extension id
    version = "1.0.0"
    inputs = {"x": Input("core.float")}             # data ports
    outputs = {"y": Output("core.float")}
    event_inputs = {"go": EventInput()}             # optional named event ports
    event_outputs = {"ready": EventOutput()}
    parameters = {"k": Parameter("float", default=1.0, minimum=0)}
    auto = None            # all_new | any_new | once | never (None = derived, see TIMING.md)
    stateful = deterministic = cacheable = side_effects = state_boundary = concurrent_safe = ...
    def setup(self, ctx): ...             # once per run, before the first activation (sync or async)
    def process(self, inputs, ctx): ...  # one activation; returns {output: value} or None; ctx.fire(...)
    async def generate(self, ctx): ...   # sources only: loop calling await ctx.emit(...)
    def reset(self): ...                 # restore initial state
    def cancel(self): ...                # cooperative cancellation request
    def teardown(self, ctx): ...         # always called at run close
```

* Class attribute `parameters` is the schema. On an instance, `self.parameters` holds the
  validated values (this matches the spec's example). Code that needs the schema reads
  `type(self).parameters`.
* One Python object per node instance per run, so state never leaks between instances.
* Sync `process` runs in a worker thread by default (`run_in_thread = True`), so blocking code
  does not stall the event loop. Async `process` runs on the loop.
* Every node also has the control ports `@exec`, `@publish` (in) and `@done`, `@error` (out).
* Parameters are configuration. Port values are data. A parameter can change during a run only
  when it declares `runtime_mutable=True`.

## 4. Execution semantics

The timing model (triggers, clocks, busy policies, metadata, deterministic and realtime modes)
is specified in [TIMING.md](TIMING.md) and implemented in `backend/quanta/engine/runtime.py`.
The points below are the parts that are not about timing.

* **Active subgraph.** All nodes by default. With `targets=[...]`, only the targets and their
  ancestors (through data and event connections).
* **States.** `idle, waiting, running, completed, failed, cancelled, disabled`. A failed
  activation fires `@error`; nodes that never ran because an upstream node failed or is
  disabled end as `cancelled`, with the reason. Independent branches continue. With
  `fail_fast=True`, everything stops on the first failure.
* **Cancellation.** `run.cancel()` (thread-safe) cancels pending work and calls `node.cancel()`
  on running nodes. Python cannot kill a sync node running in a thread, so it must poll
  `ctx.cancelled`.
* **Lifetimes.** Values pass between nodes as plain Python objects with no copying. By
  convention, consumers treat published outputs as read-only. See TIMING.md section 8.
* **Side effects.** Nodes declare `side_effects = True`. A run with
  `allow_side_effects=False` refuses to start when an active node has side effects.
* **Events.** The engine emits plain dicts (`run_started`, `node_state`, `node_stats`,
  `node_progress`, `node_log`, `node_display`, `node_publish`, `run_finished`) to listeners. The
  WebSocket layer is one more listener.

## 5. Extensions

```
extensions/<dir>/quanta.toml     manifest ([extension] table)
extensions/<dir>/__init__.py     entry module (default entry: "__init__:register")
```

* The manifest fields are: id, name, version, author, description, license, repository,
  `quanta` (compatible core versions, PEP 440 specifier), entry, `python_dependencies`
  (PEP 508), `requires` (other extensions: id -> version specifier), capabilities, resources.
* Loading:
  1. Discover the manifests.
  2. Skip disabled extensions.
  3. Check core compatibility.
  4. Order by `requires` (topological).
  5. Check that the Python dependencies are already installed.
  6. Import the extension under a private module name.
  7. Call `register(api)`.
* Registrations go into a staging area and are committed only when `register` returns
  without error. A broken extension leaves no partial state and never stops startup; its
  record holds the error and traceback for display.
* Namespacing: node and type ids must start with `<extension id>.`. The `core.` prefix is
  reserved.
* Trust: an extension is arbitrary Python running on the host. It is **not sandboxed**.
  Installation (M4) needs explicit user approval.
* Dependency strategy (M4): one shared Python environment. Installation runs a dry-run
  resolve first and refuses changes that would downgrade or replace packages other
  extensions pin. The limitations are documented rather than hidden.

## 6. Workflow format (`quanta.workflow`, schema_version 1)

```json
{
  "format": "quanta.workflow", "schema_version": 1, "id": "...", "name": "...",
  "settings": {}, "requirements": {"extensions": {"quanta.demo": "0.1.0"}},
  "nodes": [{"id": "n1", "type": "quanta.demo.constant", "version": "1.0.0",
             "position": {"x": 0, "y": 0}, "parameters": {"value": 2.0}, "disabled": false}],
  "connections": [{"id": "c1", "source": {"node": "n1", "port": "value"},
                   "target": {"node": "n2", "port": "a"}}],
  "ui": {}, "subgraphs": {}
}
```

* Unknown fields are preserved on every object, so a round trip never drops data.
* Unknown node types load as placeholders. Validation reports them as `missing_definition`
  together with the extension that probably provides them. Their configuration and
  connections are kept.
* Migration: a chain of `vN -> vN+1` functions runs before parsing. Files newer than the
  installed core are rejected with a clear message.
* Secrets never go in the file. A `secret` parameter stores a reference name, and the node
  resolves it through `ctx.secret(name)` (environment variable `QUANTA_SECRET_<NAME>` or the
  local secrets file).
* `subgraphs` is reserved. A future composite node is an ordinary node whose definition is a
  workflow with exposed ports, so containing workflows stay unaware of the difference.

## 7. Frontend/backend communication (M3/M5)

* REST: `GET /api/nodes`, `GET /api/types`, `GET /api/extensions`,
  `POST /api/validate`, `POST /api/connections/check`, CRUD on `/api/workflows`,
  `POST /api/runs`, `POST /api/runs/{id}/cancel`.
* WebSocket `/ws`: engine events, bounded previews, logs.
* The frontend builds ordinary node UIs from `GET /api/nodes`. Custom visualizations register
  later through an optional extension-provided JS module (deferred).
* Bind to `127.0.0.1` by default.

## 8. Decisions that are hard to reverse

1. **Public SDK surface** (`Node`, `Input`, `Output`, `Parameter`, `ExtensionAPI`, the hook
   names and their sync/async freedom). Every third-party extension depends on it.
2. **Identifier scheme** (`<extension id>.<name>` for nodes and types). Saved workflows hold
   these ids forever.
3. **Workflow JSON shape and schema_version.** Migrations soften this but cannot undo it.
4. **Tick and state-boundary semantics for cycles.** Feedback workflows depend on the two-phase
   emit/absorb order.
5. **Compatibility rules**: no implicit conversion, `core.any` only as a sink. Loosening this
   later is easy; tightening it later breaks saved workflows.
6. **In-process, shared-environment extensions.** Sandboxing or per-extension environments
   later would change the performance and data-sharing model (zero-copy objects, GPU tensors).
7. **Python objects as the transport.** Values never leave the process, which rules out
   distributing nodes across machines without an explicit serialization layer.

## 9. Deferred or limited

* Continuous execution, queues, sync policies (M6). Caching (the `cacheable` flag is declared
  but unused). Subgraph editing. Custom frontend components. The remote extension catalog.
* Sync nodes running in threads cannot be forcibly interrupted.
* Read-only outputs are a convention, not enforced.
* The secrets file is plaintext on local disk.
