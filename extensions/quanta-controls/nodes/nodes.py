"""Interactive controls: nodes whose value is set by a person, through the widget the editor and
the dashboard draw on the node (``Node.widget``), and emitted through ordinary typed ports.

Every control keeps its current value in the runtime-mutable ``value`` parameter (so a saved
workflow starts from the last value set in the editor) and accepts:

* event ``set`` (payload: the new value): validate, store, and emit when it changed (``emit =
  change``) or on every set (``emit = always``). Invalid payloads are rejected (counter
  ``rejected``) and nothing is emitted.
* event ``reset``: back to the value the run started with.
* run start: emit the starting value when ``emit_initial`` is on (the default), so downstream
  nodes have a value before anyone touches the control.

Changing ``value`` with ``set_parameter`` during a run only changes what the next emission
uses; send ``set`` to emit now. The UI widgets send ``set``."""
from __future__ import annotations

import math
from typing import Any

from quanta.sdk import EventInput, EventOutput, Node, Output, Parameter
from quanta.sdk.ports import ParameterError


class Rejected(ValueError):
    pass


class ControlNode(Node):
    category = "Controls"
    stateful = True
    deterministic = False  # values come from outside the workflow
    run_in_thread = False
    auto = "once"
    value_type = "core.any"
    event_inputs = {"set": EventInput("payload: the new value"), "reset": EventInput("back to the starting value")}
    event_outputs = {"changed": EventOutput("payload: the new value")}

    @staticmethod
    def base_params(value: Parameter) -> dict[str, Parameter]:
        return {"value": value,
                "label": Parameter("string", default="", description="shown on the widget (default: node title)"),
                "emit_initial": Parameter("bool", default=True, description="emit the value when the run starts"),
                "emit": Parameter("choice", default="change", choices=("change", "always"),
                                  description="change = only when a set changes the value")}

    def reset(self) -> None:
        self.initial = self.parameters["value"]
        self.current = self.initial

    def coerce(self, v: Any) -> Any:
        """Validate and normalise a new value (override); raise Rejected to refuse it."""
        try:
            return type(self).parameters["value"].validate(v)
        except ParameterError as exc:
            raise Rejected(str(exc)) from None

    def outputs_for(self, v: Any) -> dict:
        return {"value": v}

    def show(self, ctx) -> None:
        ctx.show("control", {"value": self.current})

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else None
        if port is None:  # run start
            self.show(ctx)
            return self.outputs_for(self.current) if self.parameters["emit_initial"] else {}
        if port == "reset":
            new = self.initial
        else:
            try:
                new = self.coerce(ctx.event.payload)
            except Rejected as exc:
                ctx.count("rejected")
                ctx.log(f"rejected {ctx.event.payload!r}: {exc}", "warning")
                return {}
        if new == self.current and self.parameters["emit"] == "change":
            return {}
        self.current = new
        self.parameters["value"] = new  # what describe()/set_parameter see
        ctx.count("changes")
        ctx.fire("changed", new)
        self.show(ctx)
        return self.outputs_for(new)


class PushButton(ControlNode):
    """A momentary button: every press fires ``pressed`` and emits the press count."""
    identifier = "quanta.controls.button"
    display_name = "Push Button"
    widget = {"kind": "button", "event": "press"}
    auto = "never"
    event_inputs = {"press": EventInput("a press (payload is passed on)")}
    event_outputs = {"pressed": EventOutput("payload: the press payload, or the count")}
    outputs = {"count": Output("core.int", "presses in this run")}
    parameters = {"label": Parameter("string", default="Press"),
                  "color": Parameter("string", default="")}

    def reset(self) -> None:
        self.count = 0

    def process(self, inputs, ctx):
        self.count += 1
        payload = ctx.event.payload if ctx.event is not None else None
        ctx.fire("pressed", payload if payload is not None else self.count)
        ctx.show("control", {"value": self.count})
        return {"count": self.count}


class ToggleSwitch(ControlNode):
    """An on/off switch emitting a bool."""
    identifier = "quanta.controls.toggle"
    display_name = "Toggle Switch"
    widget = {"kind": "toggle", "parameter": "value", "event": "set"}
    outputs = {"value": Output("core.bool")}
    parameters = {**ControlNode.base_params(Parameter("bool", default=False, runtime_mutable=True)),
                  "on_label": Parameter("string", default="on"), "off_label": Parameter("string", default="off")}

    def coerce(self, v):
        if isinstance(v, str) and v.lower() in ("true", "false", "on", "off", "1", "0"):
            return v.lower() in ("true", "on", "1")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v in (0, 1):
            return bool(v)
        return super().coerce(v)


class Checkbox(ToggleSwitch):
    """A checkbox emitting a bool (a Toggle Switch drawn as a checkbox)."""
    identifier = "quanta.controls.checkbox"
    display_name = "Checkbox"
    widget = {"kind": "checkbox", "parameter": "value", "event": "set"}


class Slider(ControlNode):
    """A number between ``minimum`` and ``maximum`` in steps of ``step``. Values set outside the
    range are clamped. ``live`` sends while dragging (about 20 per second), otherwise on release."""
    identifier = "quanta.controls.slider"
    display_name = "Slider"
    widget = {"kind": "slider", "parameter": "value", "event": "set"}
    outputs = {"value": Output("core.float")}
    parameters = {**ControlNode.base_params(Parameter("float", default=0.0, runtime_mutable=True)),
                  "minimum": Parameter("float", default=0.0), "maximum": Parameter("float", default=1.0),
                  "step": Parameter("float", default=0.01, minimum=0.0, description="0: continuous"),
                  "unit": Parameter("string", default=""),
                  "live": Parameter("bool", default=True, description="send while dragging")}

    def coerce(self, v):
        v = super().coerce(v)
        p = self.parameters
        if not math.isfinite(v):
            raise Rejected("not a finite number")
        lo, hi = min(p["minimum"], p["maximum"]), max(p["minimum"], p["maximum"])
        if p["step"]:
            v = lo + round((v - lo) / p["step"]) * p["step"]
            v = round(v, 12)
        return min(hi, max(lo, v))


class Knob(Slider):
    """A rotary knob: a Slider drawn as a dial."""
    identifier = "quanta.controls.knob"
    display_name = "Knob"
    widget = {"kind": "knob", "parameter": "value", "event": "set"}


class NumericalInput(ControlNode):
    """A typed number, emitted when submitted (Enter or leaving the field). Optional limits reject
    values outside them; ``integer`` rounds to whole numbers."""
    identifier = "quanta.controls.number"
    display_name = "Numerical Input"
    widget = {"kind": "number", "parameter": "value", "event": "set"}
    outputs = {"value": Output("core.float")}
    parameters = {**ControlNode.base_params(Parameter("float", default=0.0, runtime_mutable=True)),
                  "minimum": Parameter("float", default=None), "maximum": Parameter("float", default=None),
                  "step": Parameter("float", default=None, minimum=0.0, description="spinner step"),
                  "integer": Parameter("bool", default=False), "unit": Parameter("string", default="")}

    def coerce(self, v):
        if isinstance(v, str):
            try:
                v = float(v.strip())
            except ValueError:
                raise Rejected("not a number") from None
        v = float(super().coerce(v))
        p = self.parameters
        if not math.isfinite(v):
            raise Rejected("not a finite number")
        if p["integer"]:
            v = float(round(v))
        if (p["minimum"] is not None and v < p["minimum"]) or (p["maximum"] is not None and v > p["maximum"]):
            raise Rejected(f"outside {p['minimum']}..{p['maximum']}")
        return v


class TextInput(ControlNode):
    """A line (or block) of text, emitted on Enter / leaving the field, or while typing (``live``)."""
    identifier = "quanta.controls.text"
    display_name = "Text Input"
    widget = {"kind": "text", "parameter": "value", "event": "set"}
    outputs = {"value": Output("core.string")}
    parameters = {**ControlNode.base_params(Parameter("string", default="", runtime_mutable=True)),
                  "placeholder": Parameter("string", default=""),
                  "multiline": Parameter("bool", default=False),
                  "live": Parameter("bool", default=False, description="send while typing"),
                  "max_length": Parameter("int", default=10000, minimum=1)}

    def coerce(self, v):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        v = super().coerce(v)
        if len(v) > self.parameters["max_length"]:
            raise Rejected(f"longer than {self.parameters['max_length']} characters")
        return v


class Dropdown(ControlNode):
    """One of ``options``; emits the option and its index."""
    identifier = "quanta.controls.dropdown"
    display_name = "Dropdown"
    widget = {"kind": "dropdown", "parameter": "value", "event": "set", "options": "options"}
    outputs = {"value": Output("core.string"), "index": Output("core.int")}
    parameters = {**ControlNode.base_params(Parameter("string", default="a", runtime_mutable=True)),
                  "options": Parameter("json", default=["a", "b", "c"], description="a list of strings")}

    def options(self) -> list[str]:
        o = self.parameters["options"]
        if isinstance(o, str):
            o = [s.strip() for s in o.split(",") if s.strip()]
        return [str(x) for x in (o or [])]

    def reset(self) -> None:
        super().reset()
        opts = self.options()
        if opts and self.current not in opts:
            self.current = self.initial = opts[0]

    def coerce(self, v):
        opts = self.options()
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < len(opts):
            return opts[v]
        v = str(v)
        if v not in opts:
            raise Rejected(f"not one of {opts}")
        return v

    def outputs_for(self, v):
        opts = self.options()
        return {"value": v, "index": opts.index(v) if v in opts else -1}


class RadioSelection(Dropdown):
    """One of ``options`` as radio buttons (a Dropdown drawn as a list)."""
    identifier = "quanta.controls.radio"
    display_name = "Radio Selection"
    widget = {"kind": "radio", "parameter": "value", "event": "set", "options": "options"}


CONTROL_NODES = (PushButton, ToggleSwitch, Checkbox, Slider, Knob, NumericalInput, TextInput, Dropdown,
                 RadioSelection)
