# QUANTA architecture

For the extension-facing contract, see [Extension development](EXTENSION_DEVELOPMENT.md).
Everything here is domain-agnostic. The core ships infrastructure; extensions ship functionality.

## 1. Layers and boundaries

```
frontend (Vue)  ──HTTP/WS──▶  quanta.server (FastAPI)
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
  conversion nodes (`quanta.math` ships Int to Float and To Integer).
* Generic ports (`$T`) are the exception that keeps this usable: validation binds each node
  instance's type variables from its connections (`graph/generics.py`), so a generic Add fed
  two `core.int` values has a `core.int` output. See EXTENSION_DEVELOPMENT section 16.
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
  `node_progress`, `node_log`, `node_display`, `node_publish`, `node_auto`, `run_finished`) to listeners. The
  WebSocket layer is one more listener.

## 5. Extensions

```
<dir>/quanta.toml     manifest ([extension] table); plain TOML, read without running code
<dir>/__init__.py     entry module (default entry: "__init__:register")
```

### 5.1 Manifest

* Identity and metadata: id, name, version, author, description, license, repository,
  capabilities, resources, entry.
* Compatibility: `quanta` (SDK compatibility baseline) and `python` (interpreter
  version), both PEP 440 specifiers. The alpha displays `0.1.0a0` as its package version
  but preserves `0.1.0` for existing extension manifests.
* `python_dependencies`: PEP 508 requirement strings. Environment markers are honored; a
  requirement whose marker is false on this machine is reported as not applicable.
* `requires` / `optional_requires`: other extensions, id -> version specifier. Optional ones
  only affect load order and are listed in the plan; they are never installed automatically.
* `[extension.sources]`: where to fetch a required extension that is not installed. A value is
  a Git URL, a path relative to the declaring extension, or a table `{git, ref, path, subdir}`.
* `[[extension.system_dependencies]]`: `name`, `kind` (`executable` on PATH, `library` found by
  the OS loader, `env` variable set, `file` exists), `check` (defaults to name), `optional`,
  `description`, `url`, and `install` (instructions per `windows`/`linux`/`macos`/`default`).
  QUANTA only checks these, without executing anything, and never installs them.

### 5.2 Locations and loading

Extensions come from three locations. When an id appears in several, the highest one wins and
the others are reported as `shadowed`. Two copies at the same level fail as duplicates.

| Location | Where | Precedence |
|---|---|---|
| linked | editable installs, loaded in place; recorded in the lock file | 3 |
| managed | copies made by the extension manager in `<data_dir>/extensions/<id>` | 2 |
| bundled | the configured search paths (`./extensions` by default) | 1 |

Loading:
1. Discover the manifests.
2. Select one copy per id.
3. Order by `requires` and `optional_requires`, marking cycles `failed` with the cycle path.
4. Skip disabled extensions.
5. Check QUANTA and Python compatibility, required extensions, Python packages and required
   system prerequisites. Any failure leaves the extension unimported.
6. Import the extension under a private module name and call `register(api)`.

Registrations go into a staging area and are committed only when `register` returns without
error, so a broken extension leaves no partial state and never stops startup. Its record holds
the error and traceback for display. Node and type ids must start with `<extension id>.`; the
`core.` prefix is reserved.

### 5.3 Installation (`quanta.extensions.service`)

Trust: an extension is arbitrary Python running in the QUANTA process. It is **not sandboxed**.
Nothing from a new source is imported, and no package is installed, until the user approves.

1. **Plan** (`POST /api/extensions/plan`, `quanta ext plan`). The source (a local directory or
   a Git repository with optional ref and subdirectory) is copied or cloned into
   `<data_dir>/staging/<token>`. Git runs with hooks disabled and no terminal prompts,
   and only standard transports are allowed.
   Manifests are read, and required extensions are resolved recursively:
   * an installed, compatible extension is reused (and enabled if it was disabled);
   * otherwise its `sources` entry is fetched and checked;
   * otherwise the dependency is reported missing.

   The plan also covers:
   * cycles;
   * extensions that stay installed and would break;
   * core and Python compatibility;
   * Python requirements classified as satisfied, missing, incompatible or not applicable;
   * system prerequisites with platform instructions;
   * whether a restart is needed.
2. **Conflict check**. For missing or incompatible packages the installer dry-runs
   `uv pip install --no-build` against QUANTA's own interpreter. If a dependency requires a
   source build, install it manually from a trusted source, then replan. The requirements of
   the QUANTA core and of every loaded extension are passed as constraints. A failed resolution, or a downgrade or
   removal of a package that a loaded extension uses (found through the reverse dependency
   closure), blocks the plan.
3. **Install** (`POST /api/extensions/install` with `approve: true`). The installer runs as a
   background job that reports each stage to the UI as WebSocket `extension_job` events and to
   `GET /api/extensions/jobs/<id>`:
   1. Re-check the plan. Fail if the environment changed.
   2. Install the Python packages with uv.
   3. Copy the extensions into place atomically, keeping a backup of any copy being replaced.
   4. Write the lock file.
   5. Verify the dependencies.
   6. Load the new extensions on the event-loop thread.

   On failure, the copied files and the lock file are rolled back. Package changes cannot be
   rolled back, so the error lists the packages that were changed.
4. **Restart**. If the plan replaces an extension or a package that is already imported, the
   files are installed but not loaded, and the UI asks for a backend restart. Python cannot
   safely unload modules.

### 5.4 Lock file, enable/disable, package removal

* `<data_dir>/extensions.lock.json` records, for each installed extension:
  * version and source (with the resolved Git commit);
  * location, path and install time;
  * required extensions;
  * declared Python requirements and their resolved `name: version` closure.

  It also records the packages QUANTA installed and for whom, and the disabled set, which is
  applied at startup. `GET /api/extensions/lock` (`quanta ext lock`) adds the bundled
  extensions and the exact versions of every required distribution.
* Disabling unregisters the extension's nodes, types and preview handlers. If enabled
  extensions depend on it, it is refused unless the dependents are disabled too (cascade).
  Packages are never touched.
* Uninstalling removes a managed copy or a link and its lock entry. Bundled extensions can only
  be disabled. An extension that other installed extensions require cannot be uninstalled.
  Packages are kept.
* Package removal is a separate, approved operation. Only packages QUANTA installed for
  extensions are candidates. A package that the core or any installed extension (enabled or
  not) still needs, directly or transitively, is refused.

### 5.5 Environment strategy

There is one shared Python environment, so nodes exchange native objects (arrays, tensors)
without serialization. The cost is that all extensions must agree on versions; the
constraint-based resolve makes that explicit at install time instead of breaking at run time.
Per-extension environments would need out-of-process nodes and remain a possible later option.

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
* A node of a class with `dynamic_interface` may carry `interface`: its port records
  (`id, name, kind, direction, type, optional, constraints, description, display_name`).
* `ui.groups` holds visual groups `{id, name, color, nodes, x, y, width, height}`. They do not
  affect validation or execution.
* `subgraphs` maps a definition id to `{id, name, description, category, version, interface,
  parameters, nodes, connections, requirements, ui, source}`. `interface` holds the boundary
  ports; `parameters` lists exposed inner parameters; `source` records the composite it was
  copied from. An instance is a node of type `core.subgraph` with a `subgraph` field naming the
  definition. Inside a definition, `core.group_input` and `core.group_output` stand for the
  boundary. An empty `subgraphs` is dropped on save. Schema version stays at 1: older files
  load unchanged.
* `ui.dashboard` holds the operator view: `{columns, row_height, items: [{id, node, kind, x, y,
  w, h, parameter?, label?}]}` where `kind` is `display`, `control` or `parameter`. Like groups it never affects
  validation or execution, so it was added without a schema version change.

### 6.1 Flattening

Before validation and compilation, `quanta.graph.subgraph.flatten` inlines every instance
recursively. Inner node ids become `<instance>/<inner>` (nested: `a/b/c`); Group Input and
Output are virtual and replaced by direct connections; exposed parameter values are copied to
the inner nodes. The engine never sees a subgraph, so no barrier, latency or implicit event is
added. Issues found in the flat graph are mapped back with a `path` so the editor can show
them on the collapsed node. Each instance gets its own node objects and state. A definition
that contains itself, directly or indirectly, is reported as `recursive_subgraph`.

### 6.2 Composites and trust

`CompositeStore` keeps reusable definitions as `quanta.composite` files in
`.quanta/composites/<id>@<version>.json`, with the definitions they depend on. Instantiating
copies them into the workflow's `subgraphs` (keys `id@version`), so a workflow never depends on
the store. Saving a definition that would contain itself is rejected.

`quanta.runtime.trust` fingerprints each node of an `executes_code` class (SHA-256 of type,
parameters and interface) and keeps approved fingerprints in `.quanta/trust.json`. The run
endpoint and `quanta run` refuse untrusted code unless the user approves it.

## 7. Frontend/backend communication

* REST: `GET /api/nodes`, `GET /api/types`, `GET /api/extensions`,
  `POST /api/validate`, `POST /api/check-connection`, CRUD on `/api/workflows`,
  `POST /api/compatible-nodes` (body `{type, port, side: out|in, interface?}`; node types with ports the given port can connect to, judged by the same rule as check-connection; `core.*` nodes excluded), CRUD on `/api/workflows`,
  `POST /api/runs`, `POST /api/runs/{id}/cancel`, `POST /api/runs/{id}/auto_run` (body `{node, enabled}`).
* Dynamic interfaces: `POST /api/interface` (with `on_conflict` `reject|disconnect` and
  optional `container`), `GET /api/nodes/{type}/template`.
* Trust: `POST /api/trust/check`, `POST /api/trust`. `POST /api/runs` answers 403 with
  `{detail, untrusted}` when code is untrusted.
* Subgraphs: `POST /api/subgraphs/convert`, `/expand`, `/interface`.
* Composites: `GET/POST /api/composites`, `DELETE /api/composites/{id}/{version}`,
  `POST /api/composites/{id}/instantiate`.
* WebSocket `/api/ws`: engine events, bounded previews, logs.
* The frontend builds ordinary node UIs from `GET /api/nodes`. Custom visualizations
  are not supported in this release.
* Bind to `127.0.0.1` by default.

## 8. Decisions that are hard to reverse

1. **Public SDK surface** (`Node`, `Input`, `Output`, `Parameter`, `ExtensionAPI`, the hook
   names and their sync/async freedom). Every third-party extension depends on it.
2. **Identifier scheme** (`<extension id>.<name>` for nodes and types). Saved workflows hold
   these ids forever.
3. **Workflow JSON shape and schema_version.** Migrations soften this but cannot undo it.
4. **Timing and state-boundary semantics for cycles.** Feedback workflows depend on snapshot and commit ordering.
5. **Compatibility rules**: no implicit conversion, `core.any` only as a sink. Loosening this
   later is easy; tightening it later breaks saved workflows.
6. **In-process, shared-environment extensions.** Sandboxing or per-extension environments
   later would change the performance and data-sharing model (zero-copy objects, GPU tensors).
7. **Python objects as the transport.** Values never leave the process, which rules out
   distributing nodes across machines without an explicit serialization layer.

## 9. Deferred or limited

* Result caching (`cacheable` is reserved), custom frontend components and a remote extension
  catalog are not implemented. Visual nodes stay generic instead: a node sends
  `ctx.show(kind, data, rate=)` and the editor draws a fixed set of display kinds; a control
  declares a `widget` ClassVar the editor draws from a fixed set of widget kinds. The engine
  coalesces displays to the latest per node and caps their rate (`RunOptions.display_max_rate`),
  so a fast source cannot flood the socket. Details in [VISUALIZATION.md](VISUALIZATION.md).
  The bundled extensions are listed in the [catalog](EXTENSIONS.md).
* The Python Code node is not sandboxed; trust is consent only.
* Composites are copied into workflows and are not updated automatically. There is no undo in
  the editor.
* Sync nodes running in threads cannot be forcibly interrupted.
* Read-only outputs are a convention, not enforced.
* The secrets file is plaintext on local disk.

See [SECURITY.md](../SECURITY.md) for the deployment and extension trust model.
