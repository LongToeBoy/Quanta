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
| 3. Web interface (Vue 3 + Vue Flow) | editor, palette, inspector, timing controls, run controls done |
| 4. Extension management (Git install, enable/disable UI) | discovery/loading done; install not started |
| 5. Runtime observability over WebSocket | done: live states, stats, displays, logs |
| 6. Continuous execution | done: realtime clocks, run until cancelled, live parameters, manual events |

## Setup (Windows, PowerShell)

```powershell
uv venv --python 3.13 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[server,dev]"
cd frontend; npm install; npm run build; cd ..
```

## Web interface

```powershell
.venv\Scripts\quanta.exe serve            # http://127.0.0.1:8765, serves frontend\dist
```

For frontend development, run `quanta serve` and, in a second shell, `cd frontend; npm run dev`
(Vite on http://localhost:5173 with hot reload; `/api` is proxied to port 8765).

The server binds to 127.0.0.1 and refuses browser requests from non-local origins. Binding to
another address with `--host` prints a warning: anyone who can reach the port can run
workflows, and workflows run extension code.

In the editor:
* Round handles are data ports, colored by type. Diamonds are events: orange for declared
  event ports (for example a clock `tick`), purple for the engine control ports `@exec`,
  `@publish`, `@done` and `@error`.
* Control ports stay hidden until you click **timing** on a node, so simple graphs stay clean.
  Connected control ports are always shown.
* The Inspector edits parameters (those marked *live* can change during a run) and, under
  **Timing**, the node's automatic execution and busy policy. While a run is active it shows
  rate, latency, queue depth, dropped, not ready, superseded, domain crossings, custom counters
  and the latched inputs with their metadata, and can send an event to any trigger port.
* Validation runs on the backend after every edit. The toolbar shows the issue count; with no
  node selected, the Inspector lists the issues.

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
* Sync nodes run in worker threads and cannot be forcibly interrupted on cancel. The engine
  waits for the thread to return before it finishes the run and calls `teardown()`, so a
  long-running sync node should check `context.cancelled`.
* Treating outputs as read-only is a convention; nothing enforces it.
* Caching is not implemented (the `cacheable` flag is reserved).
* The secrets file (`.quanta/secrets.json`) is plaintext; environment variables
  (`QUANTA_SECRET_<NAME>`) are the preferred alternative.
