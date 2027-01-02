# Extensions reference (agent)

Human contract: [../EXTENSION_DEVELOPMENT.md](../EXTENSION_DEVELOPMENT.md) (sections: 2 layout/manifest, 3 registration, 4 node reference, 5 lifecycle, 6 timing, 8 examples, 12 testing, 14 SDK surface, 16 generics). Node catalog: [../EXTENSIONS.md](../EXTENSIONS.md) (generated; grep by node id).

## Layout (uniform)

```
extensions/quanta-<name>/
  quanta.toml        [extension] id, name, version, quanta=">=0.1,<0.2", entry="__init__:register",
                     python_dependencies=[...], requires={"quanta.other"=">=0.1"}, capabilities=[...]
  __init__.py        def register(api): api.register_nodes(*LIST); api.register_type(TypeDef(...))
  nodes/*.py         Node subclasses (import only `quanta.sdk`), a module-level list of classes
  README.md          optional (present for hardware/ML/market extensions)
```

Directory -> id: `quanta-<x>` -> `quanta.<x>`, except `quanta-market-data` -> `quanta.marketdata`, `quanta-market-features` -> `quanta.features`. Read the id from `quanta.toml`; it is the prefix of every node identifier. Local, untracked: `extensions/quanta-random` (ignored by the allowlist in `.gitignore`).

Extensions with empty `python_dependencies`: binary, collections, code, controls, demo, files, logic, math, process, recording, sqlite, state, string, time, timing, usb (pyusb/hidapi are optional inside usb). Extensions needing packages: see the table in docs/EXTENSIONS.md (column "Python dependencies") or `python_dependencies` in each `quanta.toml`.

## Adding a node

1. Class in `extensions/quanta-<x>/nodes/<file>.py`: `identifier = "<ext id>.<name>"` (must start with the extension id), `display_name`, `category` ("A/B" nests in the palette), `inputs`/`outputs` (`Input("core.float")`), optional `event_inputs`/`event_outputs`, `parameters` (`Parameter("float", default=..., runtime_mutable=True)`), `process(self, inputs, ctx)` returning `{port: value}`. Omit a key instead of returning `None`. Sources implement `async def generate(self, ctx)` and `await ctx.emit(...)`. `run_in_thread = False` for cheap sync nodes.
2. Append to the module's list and make sure `register` unpacks it.
3. Renamed node? keep the old id in `aliases = (...)`.
4. Test in `tests/test_<x>_extension.py` (see testing.md); update the extension's README/docs/EXTENSIONS.md and CHANGELOG.
5. Generic number nodes: `TypeVar` from `quanta.sdk` (see `extensions/quanta-math/nodes/arithmetic.py`).

## Types, events, resources

- Custom type: `api.register_type(TypeDef(id="<ext>.<name>", display_name=..., parent=..., validator=..., preview=..., metadata=...))`; implicit-convert rule only through `api.register_compatibility(src, dst)`; preview via `api.register_preview`. Use `resource_type` / `Resource` (`sdk/resources.py`) for handles that need ownership and close.
- Custom events: `EventOutput`/`EventInput` ports, `ctx.fire(port, payload)`; `Event` in `types/values.py`.
- Displays: `ctx.show(kind, data, rate=)`; fixed set of kinds drawn by `VizView.vue` (docs/VISUALIZATION.md).

## Loading and installation (code)

| Concern | File / symbol |
|---|---|
| Manifest parse | `extensions/manifest.py: Manifest`, `ManifestError` |
| Discovery, dependency checks, statuses (`missing_dependency`, disabled...), load order | `extensions/loader.py: ExtensionManager (discover, load_all, refresh, unload, dependents, versions)`, `missing_python_deps`, `ExtensionRecord` |
| `register(api)` object | `extensions/api.py: ExtensionAPI` |
| Install plan / approval / jobs / enable / disable / uninstall / dependency install / package removal | `extensions/service.py: ExtensionService` (`plan`, `install`, `install_dependencies`, `enable`, `disable`, `uninstall`, `retry`, `inventory`) |
| Lock file | `extensions/lockfile.py`; pip/uv package ops `extensions/packages.py`; Git/dir sources `extensions/sources.py`; system prerequisites `extensions/system.py` |
| REST | `server/app.py` `/api/extensions*`, `/api/packages/*`; UI `frontend/src/components/Extensions.vue` |
| CLI | `quanta ext plan|install|enable|disable|uninstall|lock|packages`, `quanta extensions` |

Rules: an extension with a missing dependency gets a status and is skipped; others still load. Extensions are in-process and unsandboxed; installs need explicit approval (`ApprovalRequired`). Tests: `tests/test_extensions.py`, `tests/test_extension_manager.py`, `tests/test_release_extension_safety.py`, `tests/test_documented_sdk.py` (docs examples must run), `tests/test_resources.py`.

## New extension checklist

1. Create the dir and files above. 2. Add `!/extensions/quanta-<name>/` to `.gitignore`. 3. `git status` must show the files. 4. Add tests and docs/EXTENSIONS.md section. 5. `requires` must name only extension ids that exist.
