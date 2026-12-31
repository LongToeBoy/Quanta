# Visualization, controls and the dashboard

QUANTA shows live data through **displays**: a node calls `ctx.show(kind, data)` with a small,
JSON-safe description of what to draw. The engine rate-limits and coalesces these messages, the
editor draws them on the node, in the Inspector and on the dashboard, and headless runs keep the
latest one per node in `RunResult.displays`. Interactive inputs (sliders, buttons, and so on) are
ordinary nodes that declare a `widget`.

Nothing here is specific to one extension. `quanta-visualization` and `quanta-controls` are
built on the same public SDK that any extension can use.

## 1. Display messages

```python
ctx.show("plot", lambda: self.build(), rate=self.parameters["refresh_hz"])
```

| Argument | Meaning |
|---|---|
| `kind` | The renderer to use (table in section 2). Unknown kinds are shown as text or JSON. |
| `data` | A JSON-safe dict, or a callable returning one. A callable is evaluated only when the message is actually sent, so expensive work (downsampling, PNG or JPEG encoding) happens at most `rate` times per second, not once per input value. |
| `rate` | Maximum messages per second for this node. `None` sends immediately. |

How the engine handles them (`backend/quanta/engine/runtime.py`, `Run._show`):

* **Coalescing.** With a `rate`, a message that arrives sooner than `1/rate` after the previous
  one replaces the pending message instead of queueing behind it. Only the latest display is
  ever sent. Each replaced message increments the node counter `display_coalesced`.
* **Global ceiling.** `RunOptions.display_max_rate` (default 60 per second per node) caps every
  requested rate. Calls without a rate are not limited, so use a rate for anything that can
  repeat quickly.
* **Last value always lands.** A trailing timer sends the pending message, and all pending
  messages are flushed when the run ends, so the final state is always shown.
* **Headless.** With no observer (CLI runs, tests), no timers are scheduled and a rated
  display's `data` callable is evaluated once, when the run ends. The latest display per node is
  stored in `RunResult.displays[node_id] = {"kind", "data"}`. `ctx.observed` tells a
  node whether anyone is watching, if it wants to skip work altogether.
* **Thread-safe.** `show` may be called from worker threads and streams; it hands over to the
  event loop.
* **Failure is contained.** If the `data` callable raises, the node gets an `error` display
  (`{"text": "display failed: ..."}`) and the run continues.

### Why these core changes were needed

| Change | Why |
|---|---|
| `rate` and coalescing in `Run._show` | A 1 kHz signal or a 60 fps camera feeding a plot would otherwise send thousands of WebSocket messages per second. The server's per-client queues (2000 messages) would fill and drop events, including state changes, and the browser would spend its time parsing JSON. Coalescing keeps the newest data and bounds traffic per node, independent of the input rate. |
| Lazy `data` callables | Building a plot (downsampling 100 000 points, encoding an image) on every input wastes CPU when only 10 to 30 frames per second are shown. |
| `RunResult.displays` | Headless runs and tests had no way to see what a workflow would show. Now the CLI, tests and embedding code can read it. |
| `ctx.observed` | Lets expensive nodes skip work when nobody watches. |
| `Node.widget` | The editor needs to know, generically, which nodes are interactive and how to draw them, without hard-coding node identifiers in the frontend. |
| `sendEvent(..., payload)` in the UI store | Widgets send their value as the payload of an event; the server route already accepted payloads. |

`show("text", {"text": ...})` without a rate behaves as before.

## 2. Display kinds

All keys are optional unless noted. `title` and `stats` (`{received, evicted, decimated}`) are
added by `quanta-visualization`; other extensions may omit them.

| Kind | Data | Drawn as |
|---|---|---|
| `plot` | `x`, `y`: axis; `series: [{name, color, mode: line, step or scatter, x[], y[], size?}]`; `stacked?`; `lines?: [{axis: "x" or "y", value, color, label}]`; `peak?: {x, y}`; `status?`, `triggers?` | Canvas plot with grid, ticks, legend, reference lines, hover read-out |
| `bars` | `x`, `y`, `edges[n+1]`, `counts[n]`, `color`, `n?`, `mean?`, `std?` | Histogram |
| `candles` | `x`, `y`, `candles: [[t, open, high, low, close, count]]`, `up_color`, `down_color`, `open?` (last candle still forming) | Candlestick chart |
| `value` | `value`, `text?`, `unit?`, `min?`, `max?`, `trend?: [numbers]` | Large number with sparkline |
| `text` | `text`, `lines?` | Text (last lines) |
| `indicator` | `state` (bool or null), `label`, `color`, `changes?` | Lamp |
| `gauge` | `value`, `text`, `min`, `max`, `unit`, `warning?`, `alarm?`, `log?`, `style: arc or bar`, `color` | Dial or bar with warning and alarm zones |
| `heatmap` | `image` (PNG data URL), `rows`, `cols`, `min`, `max`, `colormap: [16 CSS colors]`, `log`, `waterfall` | Image with colour bar |
| `image` | `src` (data URL), `width`, `height`, `source_width?`, `source_height?`, `info`, `frame?` | Image |
| `table` | `columns[]`, `rows[][]`, `total` | Table |
| `control` | `value` | Current control value |
| `error` | `text` | Red text |

An **axis** is `{label, unit, log, min, max, time?}`. `min` and `max` are `null` for automatic
scaling. `time: true` marks timestamps; values that look like wall-clock seconds (above 1e8) are
labelled as time of day.

Keep display data bounded: send at most a few thousand points (`decimate` keeps minima and
maxima per bucket so peaks survive) and images scaled to the shown size.

## 3. Controls

A node becomes interactive by declaring a widget:

```python
class Slider(Node):
    widget = {"kind": "slider", "parameter": "value", "event": "set"}
    event_inputs = {"set": EventInput("payload: the new value")}
    parameters = {"value": Parameter("float", default=0.0, runtime_mutable=True), ...}
```

| Key | Meaning |
|---|---|
| `kind` | `button`, `toggle`, `checkbox`, `slider`, `knob`, `number`, `text`, `dropdown` or `radio`. |
| `parameter` | The parameter that holds the value. The widget edits it when no run is active, so the value is saved with the workflow. |
| `event` | The event input the widget sends to while a run is active (payload = the new value). |
| `options` | For `dropdown` and `radio`: the parameter that holds the list of choices. |

The widget reads the other presentation parameters by name when they exist: `label`,
`minimum`, `maximum`, `step`, `unit`, `live` (send while dragging or typing, throttled to about
20 per second), `integer`, `placeholder`, `multiline`, `max_length`, `on_label`, `off_label`,
`color`. During a run the widget shows the value the node reports with `show("control",
{"value": ...})`, so a value the node rejected or clamped is what you see.

Controls are ordinary nodes with ordinary typed outputs, so the same workflow runs headless:
the value comes from the saved parameter, and `set` events can come from any other node.

## 4. Dashboard

The **Dashboard** button in the toolbar switches the window from the editor to an operator
view. The run keeps going; both views stay loaded.

* Pin items with **Add to dashboard** on the dashboard, **Pin ...** in the Inspector, or the
  node's right-click menu. A node offers its display, its control widget, and each of its
  runtime-mutable parameters.
* **Edit layout** shows move handles (drag the header) and resize handles (bottom-right
  corner). Double-click a title to rename it. `+` enlarges a display.
* Failed nodes and the latest warnings and errors are listed at the top; click a node to open
  it in the editor.

The layout is part of the workflow file, so it is saved, shared and versioned with it, and it
never affects execution:

```json
"ui": {"dashboard": {"columns": 12, "row_height": 56, "items": [
  {"id": "d1", "node": "plot", "kind": "display", "x": 0, "y": 0, "w": 6, "h": 4},
  {"id": "d2", "node": "gain", "kind": "control", "x": 6, "y": 0, "w": 3, "h": 1},
  {"id": "d3", "node": "clock", "kind": "parameter", "parameter": "rate", "x": 6, "y": 1, "w": 3, "h": 1, "label": "Rate"}
]}}
```

`node` is the runtime node id; a node inside a subgraph uses its flattened id
(`subgraph/inner`). Items whose node was deleted stay in the layout and are shown as missing.
Parameters of nodes inside subgraphs change only for the running instance, because their saved
values belong to the shared subgraph definition.

## 5. Performance notes

| Situation | What bounds the cost |
|---|---|
| Fast numeric streams | `history` ring (fixed numpy array), `max_points` min/max downsampling, `refresh_hz` coalescing |
| Video into Image Preview | Frames are only scaled and encoded when a display is due, at most `refresh_hz` per second |
| Heatmap or waterfall | Shrunk to `max_size` before PNG encoding |
| Many displays | Each node is limited independently; `display_max_rate` caps every requested rate |
| Hidden browser tab | Canvas drawing uses `requestAnimationFrame`, which the browser pauses |
