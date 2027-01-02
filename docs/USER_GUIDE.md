# QUANTA user guide

Start the backend and build the UI as described in the [README](../README.md). Open `http://127.0.0.1:8765` in a browser. The palette is on the left, the canvas in the center, and the inspector on the right. Open **Log** below the canvas for recent messages.

## Build a workflow

1. Click **New**. Palette categories start collapsed; click one to open it, or search, which opens every category with a match. Drag a node onto the canvas or double-click a node in the palette. Drag empty canvas to pan, scroll to zoom, or use the canvas controls and minimap.
2. Add two **Constant** nodes, an **Add** node and a **Display** node. Drag `value` from the constants to `a` and `b` on Add. Connect `result` to Display's `value`. Inputs accept one data connection each. Delete a selected node or connection with Delete or Backspace.
3. Select each Constant and set its value in the inspector, for example `2` and `3`. With default Add settings, the output is `5`. Select Display or open the log to inspect the result after **Run**.
4. Set a file name in the toolbar and click **Save** (or use **File → Save**, Ctrl+S). The default save directory is `workflows/`, configurable with `quanta serve --workflows PATH`. Use **Open workflow** to reopen a saved graph. Save bundled examples under new names to leave the originals intact. A workflow records extension requirements but does not contain or install extension code.

The backend checks the graph as you edit. The toolbar shows errors and warnings; the inspector lists issues when no node is selected. Fix errors before starting a run. If a node type is missing, check the extension inventory before editing the graph. Warnings, such as event cycles, may be intentional, but you should understand their impact.

### Drag to empty space and rewire

Drag from an output, or from an input with no connection, and release on empty canvas: a menu lists the nodes that have a compatible port (nodes hidden in the palette are left out). Type to search by name, category or extension, use the arrow keys and Enter, or click. When a node has several compatible ports, pick one from the rows under it. The new node is placed at the release point and connected. Escape or a click elsewhere closes the menu without adding anything.

Dragging from a data input that already has a connection picks up that connection's end; its source stays. Release on another compatible input to move the connection there (a connection already on that input is replaced), on empty canvas to remove it, or press Escape to put it back. Releasing anywhere else, or on a port that does not fit, also puts it back. Event inputs accept several connections, so dragging from one always starts a new connection. There is no undo yet.

## Menu bar

The menu bar above the toolbar holds the editor's commands. **File** creates, opens and saves workflows (**Save as** asks for a new file name) and opens **Extensions**. **Edit** cuts, copies, pastes, deletes and selects all. **View** switches between the editor and the dashboard, fits or zooms the canvas, shows the log and customizes the palette. **Help** opens this guide, the keyboard shortcuts and the backend version. The toolbar keeps its buttons, including **Run** and **Cancel**.

Use the arrow keys to move through the menus, Enter or Space to choose, and Escape or a click elsewhere to close them.

## Copy and paste

Select nodes and press Ctrl+C (Cmd+C on macOS), Ctrl+X to cut, and Ctrl+V to paste, or use the **Edit** menu. A copy includes the selected nodes with their parameters, ports, titles, disabled state and automatic-execution switch, and only the connections whose two ends are both selected. Groups whose members are all selected come along; selecting a group's frame copies its members. Group Input and Group Output are not copied.

The pasted nodes keep their relative positions, get new ids, and become the selection. In the same graph, each paste lands one step further from the original; after a cut, the first paste goes back to the original place. In another workflow or subgraph, the first paste is centered in the view. A copied subgraph node brings its definition: an identical definition already in the workflow is reused, and a different one with the same id is added under a new id. The clipboard also works across browser tabs. There is no undo; delete pasted nodes to remove them.

## Customize the palette

Choose **View → Node Palette → Customize** to choose which categories, sub-categories, extensions and node types the palette shows. The palette shows how many node types are hidden; click that note to change the settings. **Restore default palette visibility** shows everything again. The settings are stored in this browser and only affect the palette: extensions stay enabled, and workflows that use hidden node types open and run as before. **Expand all categories** and **Collapse all categories** open or close the palette's categories for this browser session.

## Control execution

Round sockets carry data. Orange diamonds are declared event ports; purple diamonds are engine control ports. Use a node's **timing** button to expose hidden control ports. Connected control ports stay visible.

- Connect a clock's `tick` to `@exec` to execute on that clock. Data inputs must have values when the event arrives; an early trigger can be counted as **not ready**.
- Connect `A.@done` to `B.@exec` to execute B after A publishes. A separate data wire is still needed if B reads A's output.
- Connect `@publish` only if you want a separate event to release a held result. By default, successful activations publish immediately.
- The power switch in the upper-right corner of each node header turns its automatic execution on (green) or off (grey). Off stops the node from starting by itself, nothing more: it still runs when fresh data arrives from a node upstream (so a chain of Off nodes fed by a clock runs completely) and on `@exec`, `@publish` and event inputs. A node that is asked to run (switched On, or sent `@exec`) but cannot get a required input reports a dependency error naming the missing input and its source, unless the upstream node is still running. Every node starts off: nodes you add from the palette, and nodes in workflows that do not set the switch. Pasted nodes keep the copied setting. If every node on the canvas is off when you press Run, a dialog tells you that nothing will run (you can still choose Run anyway). During a run a click changes the switch at once, and turning it on runs the node if it has unconsumed data; the change is also kept in the workflow.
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

The `example-*` workflows below run on simulated devices, so they work without hardware. For
the web examples, start the local test server first: `python tests/http_server.py 8000`.
Workflows with Python Code need trust before they run.

| Workflow | What to look for |
| --- | --- |
| `example-a-hardware-telemetry.json` | Serial Open on `sim://telemetry` receives `aa55`-framed packets, Struct Unpack decodes sequence, time and value, a line plot and rolling mean follow it, and every second the buffered window is POSTed to `/echo`. Put a real port name (`COM3`, `/dev/ttyUSB0`) in Serial Open to use a device. |
| `example-b-signal-processing.json` | A 1 kHz synthetic microphone at 8 kHz goes through Hann window, FFT and Magnitude (dB); the spectrum shows its peak at 1000 Hz next to an oscilloscope. Clear the device to use the default microphone. |
| `example-c-monitoring.json` | Each second a URL is fetched, Python Code checks the price against 103.5, and a Gate lets the notification POST through only for alerts. The indicator and table show each check. |
| `example-d-web-service.json` | An HTTP Listener on `127.0.0.1:8080` with a Python handler: open `http://127.0.0.1:8080/hello?name=ada`, `/add?a=2&b=3` or `/stats`; unknown paths answer 404 and bad numbers 400. |
| `example-e-record.json` | A virtual clock produces a 10-second signal and Recorder writes it to `recordings/example-sensor`. Run this before the next two. |
| `example-e-analysis.json` | Replays that recording as fast as possible: rolling mean, threshold crossings with hysteresis, an event counter, a multi-channel plot and a histogram. The result is the same on every run. |
| `example-f-interactive.json` | Open **Dashboard**: frequency and amplitude sliders, an on/off toggle and the clock rate change a live sine wave, gauge and lamp while it runs. |
| `example-g-historical-simulation.json` | A Step Clock replays the recording one step at a time; each step is integrated and recorded to `recordings/example-simulation`, and the recorder's completion steps the clock again. |
| `example-market-inspection.json` | Bundled synthetic Parquet → Schema Adapter → Candle Validator → Symbol Filter → Candle Player → candlestick plot, one candle per clock tick. Run from the repository root. |
| `example-market-features.json` | Close, log return, EW volatility, volatility-normalized return and relative volume stacked in a fixed order; metadata, validation and preview. |
| `example-market-training-data.json` | Features → 32-candle windows → targets (5 and 30 candles, normalized) → chronological split with purge/embargo → leakage validation → arrays → tensors → DataLoader; shapes, counts and ranges are shown. |
| `example-torch-verification.json` | Synthetic regression on the CPU (or a device you select): loss falls, checkpoint saves and restores exactly. |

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

If an installed extension shows unmet dependencies because Python packages are missing, open **Extensions → Installed** and click **Install missing dependencies** on its row. QUANTA lists the packages, which come only from that extension's manifest, and installs them after you confirm. Progress appears in the dialog. When it finishes, QUANTA loads the extension, or shows **Restart needed** if a package already in use was changed; restart the backend in that case. If the installation fails, the dialog explains in plain language whether `uv` is missing, the network is unavailable, or the packages conflict with those QUANTA or other extensions need. Nothing is changed on a conflict. **Details** shows the raw installer log. System prerequisites and missing extensions are not installed this way.

Installed files and lock metadata are stored in `.quanta/`. Use a dedicated Python environment. Read the [security policy](../SECURITY.md) before installing extensions or sharing files.

## Manual tests with real hardware

The hardware extensions were tested against simulated devices only. To check a real device,
run the matching example after changing one parameter, and compare with these expectations:

1. **Serial.** Connect a board that sends 14-byte frames `aa 55 <u32 sequence> <f32 time> <f32
   value>` (little endian), or adapt Receive Stream's `frame_size` and `header` and Struct
   Unpack's `format` to your protocol. Set Serial Open's `port` (Serial List shows the names)
   and `baudrate` in `example-a`. Expect `sequence` to rise by one per frame and the
   `resync_bytes` counter to stay at 0; unplug the cable and Receive Stream should end or fail
   instead of hanging.
2. **USB and HID.** Install `pyusb` (with a libusb backend) or `hidapi`. USB Discover and HID
   Discover should list the device with vendor and product ids; open it by those ids and read
   one report. On Linux, access needs udev rules; QUANTA never detaches drivers unless you set
   `detach_kernel_driver`.
3. **Audio.** In `example-b`, clear Microphone Input's `device` (default microphone) and set
   `sample_rate` to a rate the device supports (often 48000). Whistle or play a tone: the
   spectrum peak should follow it, and `dropped_blocks` should stay at 0. Speaker Output can
   play the same blocks back.
4. **Camera.** Camera List shows the devices; Camera Open with the first one and Camera Capture into an
   Image Preview should show live frames; watch `dropped_frames` at the chosen resolution.

Report the device, operating system and any counter that is not 0 together with the workflow.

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
