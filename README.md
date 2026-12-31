# QUANTA

A domain-agnostic visual dataflow programming environment. The core provides infrastructure
(SDK, types, graph model, execution engine, extension system). Installable extensions provide
the functionality.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and the decisions that are hard
to reverse, and [docs/TIMING.md](docs/TIMING.md) for execution timing (triggers, clocks, busy
policies, deterministic replay).

## Status

| Milestone | State |
|---|---|
| 1. Core contracts (SDK, types, manifest, workflow schema) | done |
| 2. Execution engine (validation, event-driven timing, lifecycle, errors, headless CLI) | done |
| 3. Web interface (Vue 3 + Vue Flow) | not started |
| 4. Extension management (Git install, enable/disable UI) | discovery/loading done; install not started |
| 5. Runtime observability over WebSocket | engine events done; transport not started |
| 6. Continuous execution | engine done (realtime clocks, until cancelled); UI controls not started |

## Setup (Windows, PowerShell)

```powershell
uv venv --python 3.13 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
```

## Headless usage

```powershell
.venv\Scripts\python.exe -m quanta nodes                       # registered node definitions
.venv\Scripts\python.exe -m quanta extensions                  # extension load status and errors
.venv\Scripts\python.exe -m quanta validate workflows\demo-arithmetic.json
.venv\Scripts\python.exe -m quanta run workflows\demo-arithmetic.json
.venv\Scripts\python.exe -m quanta run workflows\demo-feedback.json   # clocked feedback loop
.venv\Scripts\python.exe -m quanta run my.json --until cancelled        # continuous; Ctrl+C stops
```

Extensions are loaded from `./extensions` by default. Override with `-e DIR` (repeatable) or
`QUANTA_EXTENSIONS` (a path list).

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

## Writing an extension

```
extensions/my-ext/
    quanta.toml      # [extension] id = "my.ext", name, version, quanta = ">=0.1,<0.2", ...
    __init__.py      # def register(api): api.register_nodes(...); api.register_type(...)
```

```python
from quanta.sdk import Node, Input, Output, Parameter

class Scale(Node):
    identifier = "my.ext.scale"          # must start with your extension id
    inputs = {"x": Input("core.float")}
    outputs = {"y": Output("core.float")}
    parameters = {"k": Parameter("float", default=2.0)}

    def process(self, inputs, context):  # may also be `async def`
        return {"y": inputs["x"] * self.parameters["k"]}

def register(api):
    api.register_node(Scale)
```

`extensions/quanta-demo` and `extensions/quanta-timing` (clocks, divider, barrier, gate, event
counter, sample) are complete examples that use nothing beyond the public SDK.

## Known limitations

* Extensions run as unsandboxed Python in the QUANTA process. Install only extensions you trust.
* Sync nodes run in worker threads and cannot be forcibly interrupted on cancel; they should
  check `context.cancelled`. After a cancel, such a thread may still be running when
  `teardown()` is called, so teardown should tolerate that.
* Treating outputs as read-only is a convention; nothing enforces it.
* Caching is not implemented (the `cacheable` flag is reserved).
* The secrets file (`.quanta/secrets.json`) is plaintext; environment variables
  (`QUANTA_SECRET_<NAME>`) are the preferred alternative.
