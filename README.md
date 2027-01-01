# QUANTA

**Quantitative Universal Architecture for Node-based Task Automation**

QUANTA is a domain-agnostic visual dataflow programming environment. Build a graph in the browser, connect typed data ports, and decide separately when each node runs and when its results become visible. Extend it with Python, or run the same saved workflow headlessly.

**Status:** `v0.1.0-alpha` release candidate. The editor, runtime and extension manager are implemented. The public SDK may change before a stable release. See the [changelog](CHANGELOG.md) and [known limitations](#known-limitations).

> **Screenshot placeholder:** Add a capture of the Arithmetic workflow in the editor, with its runtime inspector visible, before or after the first release. No screenshot is currently shipped.

## How it fits together

| Term | Meaning |
| --- | --- |
| **Core** | The execution engine, workflow format, type system, and extension infrastructure. |
| **Extension** (or module) | An independently installable collection of reusable functionality, typically nodes and sometimes types. |
| **Node** | An individual computational component. A workflow can contain multiple instances of the same node. |
| **Workflow** | A saved graph of node instances, configuration, and connections. Workflows compose extensions; they do not contain or install extension code. |

Data connections carry native Python objects without serialization between nodes. Separate event connections can trigger execution or publication, chain work on completion, or drive nodes from independent clocks. A workflow can mix synchronous and asynchronous nodes, run to completion or keep running until cancelled, and report node states, timing counters, logs, and previews live in the browser. The extension manager reviews dependency changes before installing into the shared environment.

## Install and run

Prerequisites: **Python 3.11+** (3.13 recommended), a recent **[uv](https://docs.astral.sh/uv/getting-started/installation/)** with lockfile support, **Node.js 22.13+ in the 22.x line or 24+** with **npm 10+**, and **Git** to clone or install Git-sourced extensions. Node and npm are needed to build the browser UI, not for headless execution. Windows is the locally tested platform; Linux and macOS commands are provided below, with CI checks configured but no claim of manual desktop verification there.

Clone after the repository is public, or use an extracted source archive. Run commands from the project root so the bundled extensions and workflows are discovered.

```sh
git clone https://github.com/LongToeBoy/QUANTA.git
cd QUANTA
uv sync --locked --python 3.13 --extra server
npm --prefix frontend ci
npm --prefix frontend run build
uv run --no-sync quanta serve
```

These commands also work in Windows PowerShell. If PowerShell blocks `npm.ps1`, use `npm.cmd` instead of `npm`. For an existing environment without uv, you can install the backend with `python -m pip install -e ".[server]"` inside a virtual environment and start with `python -m quanta serve`. This pip route does not use the lockfile. The extension manager still needs uv to install Python dependencies.

## Quick start

1. Open [http://127.0.0.1:8765](http://127.0.0.1:8765) and select **demo-arithmetic** from **Open workflow**.
2. Click **Run**. Constants feed arithmetic nodes; Display shows `20.0` for `(2 + 3) * 4`. Select a node to inspect its parameters and latest run stats.
3. Change a Constant's value and rerun. Save under a new name if you want to keep the bundled example unchanged.

Run the same graph without a browser:

```sh
uv run --no-sync quanta validate workflows/demo-arithmetic.json
uv run --no-sync quanta run workflows/demo-arithmetic.json
```

The [user guide](docs/USER_GUIDE.md) walks through timing ports, the other examples, and extension installation.

## Write a node

Create a directory named `example-scale` outside the checkout with these two files:

**`quanta.toml`**

```toml
[extension]
id = "example.scale"
name = "Example Scale"
version = "1.0.0"
quanta = ">=0.1,<0.2"
```

**`__init__.py`**

```python
from quanta.sdk import Input, Node, Output, Parameter


class Scale(Node):
    identifier = "example.scale.multiply"
    display_name = "Scale"
    inputs = {"x": Input("core.float")}
    outputs = {"y": Output("core.float")}
    parameters = {"factor": Parameter("float", default=2.0)}

    def process(self, inputs, ctx):
        return {"y": inputs["x"] * self.parameters["factor"]}


def register(api):
    api.register_node(Scale)
```

In the editor, open **Extensions → Install**, point to the directory, and review the plan. Approve only code you trust. The [extension development reference](docs/EXTENSION_DEVELOPMENT.md) covers the full manifest, timing, custom types, dependency declarations, and tested examples.

## Examples

`workflows/` contains small demos and seven end-to-end examples that run on simulated devices, so no hardware is needed: hardware telemetry over serial (A), audio spectrum (B), web monitoring with alerts (C), a local web service (D), recording and analysis (E), an interactive dashboard (F) and a step-by-step historical simulation (G). The [user guide](docs/USER_GUIDE.md#bundled-examples) says what each one shows; `tests/test_integration_examples.py` runs them all.

## Documentation and contributing

- [User guide](docs/USER_GUIDE.md): build, inspect, save and run workflows.
- [Execution timing](docs/TIMING.md): triggers, clocks, ordering, feedback and cancellation.
- [Visualization and dashboard](docs/VISUALIZATION.md): display kinds, controls, dashboard layout.
- [Extension development](docs/EXTENSION_DEVELOPMENT.md): public Python SDK and distribution.
- [Extension catalog](docs/EXTENSIONS.md): every bundled extension, its nodes, types, dependencies and what was tested.
- [Market data, features and PyTorch](docs/MARKET.md) and [PyTorch and devices](docs/TORCH.md): four optional extensions, data contracts, math, examples, hardware verification status.
- [Architecture](docs/ARCHITECTURE.md): internal boundaries and design decisions.
- [Contributing](CONTRIBUTING.md): setup, testing and pull requests.
- [Security](SECURITY.md): local trust model and vulnerability reporting.

## Known limitations

- Extensions execute arbitrary Python with your permissions. The API is unauthenticated; keep it on its default loopback address. QUANTA is not designed for untrusted users or production multi-user deployment.
- Extensions share the host's Python environment. Conflicting requirements can block installation. Changes to already imported packages or code may require restarting, and package changes are not rolled back if a later step fails.
- System prerequisites are checked, not installed. Cancelling a synchronous thread cannot forcibly stop it. Deterministic scheduling does not make random code or external I/O reproducible.
- Distributed execution, custom frontend extensions, and node result caching are not implemented.
- CUDA, ROCm, MPS and XPU support in `quanta-torch` is implemented but unverified on real hardware; the market examples use synthetic data and no real dataset was inspected (docs/MARKET.md).
- Hardware nodes (serial, USB and HID, audio, cameras) were tested against simulated devices only; see the manual test steps in the [user guide](docs/USER_GUIDE.md#manual-tests-with-real-hardware).
- Plots have no zoom or pan, and the dashboard is a single page per workflow.

## License

Released under the [MIT License](LICENSE).
