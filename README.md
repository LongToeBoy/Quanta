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
| 4. Extension management (dependency resolution, local and Git install, enable/disable UI) | done |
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

## Installing extensions

In the web UI, click **Extensions** in the toolbar:
* **Installed** lists every extension with its version, location, status, dependency checks,
  compatibility, load error and traceback, and the available actions.
* **Install** takes a local directory or a Git URL (with an optional ref and subdirectory) and
  shows the installation plan before anything changes. The plan lists required and optional
  extensions, Python packages (satisfied, missing, incompatible), the package changes uv would
  make, missing system prerequisites with installation instructions, conflicts, and whether a
  restart is needed. **Approve and install** runs the installation and streams its progress.
* **Packages** lists packages that QUANTA installed for extensions and that nothing needs any
  more. Removing them is a separate step.

From the command line:

```powershell
.venv\Scripts\python.exe -m quanta ext plan C:\src\my-ext              # show the plan only
.venv\Scripts\python.exe -m quanta ext install https://host/repo.git --ref v1.2 --subdir my-ext
.venv\Scripts\python.exe -m quanta ext install C:\src\my-ext --editable # load in place
.venv\Scripts\python.exe -m quanta ext disable my.ext --cascade          # also its dependents
.venv\Scripts\python.exe -m quanta ext enable my.ext
.venv\Scripts\python.exe -m quanta ext uninstall my.ext                  # keeps Python packages
.venv\Scripts\python.exe -m quanta ext packages [--remove NAME ...]
.venv\Scripts\python.exe -m quanta ext lock > extensions.lock.json
```

`install` asks for confirmation unless `--yes` is given. Python packages are installed with
[uv](https://docs.astral.sh/uv/) into the interpreter QUANTA runs on. uv must be on PATH, or
`QUANTA_UV` must point to it. Git installs need `git` on PATH. QUANTA never installs
system-level software. Installed extensions live in `.quanta\extensions`, and
`.quanta\extensions.lock.json` records their versions, sources, Git commits and resolved
packages.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

## Writing an extension

```
extensions/my-ext/
    quanta.toml      # manifest, below
    __init__.py      # def register(api): api.register_nodes(...); api.register_type(...)
```

```toml
[extension]
id = "my.ext"
name = "My extension"
version = "1.0.0"
quanta = ">=0.1,<0.2"
python = ">=3.11"
python_dependencies = ["numpy>=1.26", "pywin32 ; sys_platform == 'win32'"]
requires = { "my.base" = ">=1.2" }
optional_requires = { "my.plots" = ">=0.3" }

[extension.sources]                       # where to fetch required extensions
"my.base" = { git = "https://example.com/my-base.git", ref = "v1.2.0" }

[[extension.system_dependencies]]         # checked and reported, never installed
name = "FFmpeg"
kind = "executable"                       # executable | library | env | file
check = "ffmpeg"
optional = false
url = "https://ffmpeg.org/download.html"
install = { windows = "winget install Gyan.FFmpeg", linux = "sudo apt install ffmpeg", macos = "brew install ffmpeg" }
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
* All extensions share one Python environment, so they must agree on package versions. The
  installer refuses conflicting plans rather than isolating them.
* Python modules cannot be unloaded. Upgrading an extension or a package that is already
  imported takes effect after a backend restart, and the UI says so. Package changes are not
  rolled back when a later installation step fails; the error lists them.
* Sync nodes run in worker threads and cannot be forcibly interrupted on cancel. The engine
  waits for the thread to return before it finishes the run and calls `teardown()`, so a
  long-running sync node should check `context.cancelled`.
* Treating outputs as read-only is a convention; nothing enforces it.
* Caching is not implemented (the `cacheable` flag is reserved).
* The secrets file (`.quanta/secrets.json`) is plaintext; environment variables
  (`QUANTA_SECRET_<NAME>`) are the preferred alternative.
