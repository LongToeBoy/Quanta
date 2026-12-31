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

## Bundled examples

Open these files from **Open workflow**:

| Workflow | What to look for |
| --- | --- |
| `demo-arithmetic.json` | Automatic dataflow computes `(2 + 3) * 4` and displays `20.0`. |
| `demo-realtime-random.json` | A realtime clock drives a seeded random source. Change the generator's live bounds or the clock rate while it runs, then click **Cancel**. |
| `demo-completion-chain.json` | A publication sends `@done` to a downstream `@exec`. Compare the separate data and event wires. |
| `demo-barrier-sync.json` | Two virtual clocks feed a Barrier, which waits for a tick from each before triggering the sum. |
| `demo-feedback.json` | A Delay holds the previous result across four virtual ticks. Display logs `1.5`, `3.0`, `4.5`, then `6.0`. |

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
