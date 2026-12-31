# QUANTA user guide

Start the backend and build the UI as described in the [README](../README.md). Open `http://127.0.0.1:8765` in a browser. The palette is on the left, the canvas in the center, and the inspector on the right. Open **Log** below the canvas for recent messages.

## Build a workflow

1. Click **New**. Search the palette, then drag a node onto the canvas or double-click a node in the palette. Drag empty canvas to pan, scroll to zoom, or use the canvas controls and minimap.
2. Add two **Constant** nodes, an **Add** node and a **Display** node. Drag `value` from the constants to `a` and `b` on Add. Connect `result` to Display's `value`. Inputs accept one data connection each. Delete a selected node or connection with Delete or Backspace.
3. Select each Constant and set its value in the inspector, for example `2` and `3`. With default Add settings, the output is `5`. Select Display or open the log to inspect the result after **Run**.
4. Set a file name in the toolbar and click **Save**. The default save directory is `workflows/`, configurable with `quanta serve --workflows PATH`. Use **Open workflow** to reopen a saved graph. Save bundled examples under new names to leave the originals intact. A workflow records extension requirements but does not contain or install extension code.

The backend checks the graph as you edit. The toolbar shows errors and warnings; the inspector lists issues when no node is selected. Fix errors before starting a run. If a node type is missing, check the extension inventory before editing the graph. Warnings, such as event cycles, may be intentional, but you should understand their impact.

## Control execution

Round sockets carry data. Orange diamonds are declared event ports; purple diamonds are engine control ports. Use a node's **timing** button to expose hidden control ports. Connected control ports stay visible.

- Connect a clock's `tick` to `@exec` to execute on that clock. Data inputs must have values when the event arrives; an early trigger can be counted as **not ready**.
- Connect `A.@done` to `B.@exec` to execute B after A publishes. A separate data wire is still needed if B reads A's output.
- Connect `@publish` only if you want a separate event to release a held result. By default, successful activations publish immediately.
- Under **Timing** in the inspector, override automatic execution or the busy policy only when you need different behavior. See [execution timing](TIMING.md) for the rules.

Click **Run**. By default the engine chooses an execution mode from the workflow and its sources. The toolbar lets you override the mode, keep an idle run alive with **Until: cancelled**, or cap activations with **Max**. An infinite realtime source already keeps the run alive. Use **Cancel** to stop; synchronous workers must cooperate and may delay shutdown. To trigger a node manually during a run, select it and use **Send event** in the inspector. Edit parameters labeled **live** to change them in the active run; other edits affect the next run.

The inspector shows node state, execution count, durations, available previews, latched input metadata and counters such as drops or clock-domain crossings. Use these to tell whether a node is waiting, missing data, or receiving triggers faster than it can process them.

## Live displays, controls and the dashboard

Visualization nodes (Visualization category) draw on the node while the workflow runs: plots,
oscilloscope, spectrum, histogram, heatmap, gauges, lamps, tables and more. Click `+` on a node
to enlarge its display. Control nodes (Controls category) draw a slider, knob, button, switch,
text box or list on the node; while a run is active a change is sent to the node at once, and
otherwise it changes the saved value.

**Dashboard** in the toolbar switches to an operator view with the items you pinned (right-click
a node, or use the Inspector). Click **Edit layout** to move and resize them. The layout is saved
in the workflow. Details: [VISUALIZATION.md](VISUALIZATION.md).

## Bundled examples

Open these files from **Open workflow**:

| Workflow | What to look for |
| --- | --- |
| `demo-arithmetic.json` | Automatic dataflow computes `(2 + 3) * 4` and displays `20.0`. |
| `demo-realtime-random.json` | A realtime clock drives a seeded random source. Change the generator's live bounds or the clock rate while it runs, then click **Cancel**. |
| `demo-completion-chain.json` | A publication sends `@done` to a downstream `@exec`. Compare the separate data and event wires. |
| `demo-barrier-sync.json` | Two virtual clocks feed an Event AND, which waits for a tick from each before triggering the sum. |
| `demo-feedback.json` | A Delay holds the previous result across four virtual ticks. Display logs `1.5`, `3.0`, `4.5`, then `6.0`. |
| `example-http-price-feed.json` | A **Price Feed** subgraph: a String builds a URL, a realtime clock triggers an HTTP request, Python Code extracts `price`, and Display shows it. Point the URL at a server that returns JSON with a `price` field; otherwise each request is counted as a failure. The code must be trusted before it runs. |

## Python Code node

**Python Code** (Programming category) runs your own function on every activation. Its code
must define `process`; `setup` and `teardown` are optional:

```python
def setup(state, ctx):            # once per run, before the first activation
    state["n"] = 0

def process(ctx, state, *, price, scale=None):   # may be async def
    state["n"] += 1
    return {"result": price * (scale or 1)}

def teardown(state, ctx):         # once per run, after the last activation
    pass
```

- Inputs arrive as keyword arguments named after the input ports. Missing optional inputs are
  `None`. Names that are Python keywords, `ctx` or `state` get a trailing `_`.
- Return a dict keyed by output port, or `None`. Values are checked against the output types.
- `state` is a dict for this node instance. It persists across activations and starts empty
  in every run. Fire event outputs with `ctx.fire("name", payload)`.
- Add, remove, rename or retype ports in the inspector while the workflow is stopped. A rename
  keeps its connections. Removing or retyping a connected port lists the affected connections;
  choose **Apply and disconnect** to proceed. **Generate template** writes starter code that
  matches the current ports.
- Errors in your code appear in the node log with a traceback pointing at your code's lines.

**The code is not sandboxed.** It can read and write files, use the network and do anything
your account can do. When you run a workflow that contains code you have not trusted, the
editor lists the code and asks you to trust it. Trust covers the exact node type, parameters
and ports; any edit requires trusting it again. Trust is stored in `.quanta/trust.json`.
Headless, `quanta run` refuses untrusted code with exit code 3; review the file and add
`--trust` to run it.

## Groups

Select nodes, right-click and choose **Group**. A group is a colored frame stored in
`ui.groups`. Drag its header to move it with its members, drag the corner to resize, and use
the inspector to rename it, change its color or ungroup. Groups have no effect on execution.

## Subgraphs

Select nodes, right-click and choose **Convert to Subgraph**. The selection becomes one node;
connections that crossed the selection become its ports. Double-click the node (or use
**Open subgraph**) to edit its contents. The breadcrumbs above the canvas show where you are;
click one to go back. Inside, **Group Input** and **Group Output** stand for the node's ports.

With a subgraph open and nothing selected, the inspector edits its name, description,
category, version, ports and exposed parameters. An exposed parameter is an inner node's
parameter shown on the subgraph node, so each instance can set its own value. Right-click a
subgraph node and choose **Expand subgraph** to put its contents back inline. Subgraphs can be
nested. A subgraph node shows the combined state, executions and failures of its contents.

Subgraphs are flattened before a run, so they change neither results nor timing. Data and
declared event ports can cross the boundary; engine control ports (`@exec`, `@done`,
`@publish`) cannot.

## Composites

Right-click a subgraph node and choose **Save as composite**, then give an id and a version.
Composites are stored in `.quanta/composites/<id>@<version>.json` and listed in the
**Composites** section of the palette. Dragging one in copies its definition into the
workflow under `id@version`, so the workflow stays self-contained and does not change when you
save a newer version. Delete a composite with the x in the palette. A composite that contains
itself is rejected.

## Install or manage extensions

1. Open **Extensions → Install**. Enter a local directory containing `quanta.toml`, or a Git URL (optionally a ref and subdirectory). Use a linked install only for a trusted local development folder.
2. Read the plan. It shows required extensions, Python changes, conflicts, system checks and relevant restart warnings. QUANTA installs Python packages from wheels and does not build from source. If a required wheel is unavailable for your platform, install the dependency yourself from a trusted source in the same Python environment, then replan. QUANTA does not install system tools. Missing required system prerequisites can leave an installed extension unloaded; supply the prerequisite yourself and retry.
3. Click **Approve and install** only if you trust the source and dependencies. Follow the job log. Check **Installed** for load errors, and restart the backend if requested.
4. Disable an extension to remove its registrations without removing packages. QUANTA checks dependents before disabling or uninstalling. The **Packages** tab separately offers manager-installed packages it does not find in another installed extension's requirements. Review the plan before removal. **Export lock file** records versions and sources for inspection and reproduction; it is not an automatic restore command.

Installed files and lock metadata are stored in `.quanta/`. Use a dedicated Python environment. Read the [security policy](../SECURITY.md) before installing extensions or sharing files.

## Run without the editor

```sh
uv run --no-sync quanta nodes
uv run --no-sync quanta extensions
uv run --no-sync quanta validate workflows/demo-arithmetic.json
uv run --no-sync quanta run workflows/demo-arithmetic.json --json
uv run --no-sync quanta run workflows/demo-feedback.json --mode deterministic
uv run --no-sync quanta run my-workflow.json --until cancelled
```

Stop a continuous CLI run with Ctrl+C. `quanta run --help` lists run options. For extension administration, use `quanta ext --help`; `quanta ext plan DIRECTORY` reviews a source and `quanta ext install DIRECTORY` requests approval.
