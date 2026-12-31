# QUANTA controls

Interactive inputs for workflows: each node draws a widget on the editor canvas and on the
dashboard and emits its value through ordinary typed ports, so workflows with controls still
run headless (the value comes from the saved parameter).

| Node | Identifier | Output | Widget |
|---|---|---|---|
| Push Button | `quanta.controls.button` | `count` (int), event `pressed` | button |
| Toggle Switch | `quanta.controls.toggle` | `value` (bool) | switch with on and off labels |
| Checkbox | `quanta.controls.checkbox` | `value` (bool) | checkbox |
| Slider | `quanta.controls.slider` | `value` (float) | slider with minimum, maximum, step and unit |
| Knob | `quanta.controls.knob` | `value` (float) | rotary knob (drag up or down, Shift for fine steps, or scroll) |
| Numerical Input | `quanta.controls.number` | `value` (float) | number box; optional limits (out-of-range values are rejected) and integer mode |
| Text Input | `quanta.controls.text` | `value` (string) | text box or multi-line text |
| Dropdown | `quanta.controls.dropdown` | `value` (string), `index` (int) | list of `options` |
| Radio Selection | `quanta.controls.radio` | `value` (string), `index` (int) | radio buttons for `options` |

## Behaviour

* While a run is active, changing the widget sends the value to the node's `set` event and also
  saves it in the workflow. With no run, the widget only edits the saved `value`.
* `emit_initial` (default on) emits the value when the run starts. `emit = change` emits only
  when the value changes; `always` emits on every set.
* Every node fires `changed` with the new value, and accepts `set` (payload: the value) and
  `reset` (back to the value the run started with) from other nodes.
* Invalid values (wrong type, outside the limits of Numerical Input, longer than `max_length`, not one of the options) are
  rejected with a warning and counted in `rejected`. Sliders and knobs clamp and snap to `step`.
* `live` (Slider, Knob, Text Input) sends while dragging or typing, throttled to about 20 changes
  per second; otherwise only the final value is sent.

The widget is declared with `Node.widget`; any extension can declare one. See
[docs/VISUALIZATION.md](../../docs/VISUALIZATION.md#3-controls).
