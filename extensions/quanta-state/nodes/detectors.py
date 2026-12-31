"""Detecting changes in a stream of values. The first value only initializes the detector
(there is nothing to compare it with), unless stated otherwise."""
from __future__ import annotations

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter, TypeVar

T = {"T": TypeVar(description="the type of the watched value")}


class ChangeDetector(Node):
    """Fires ``changed`` (payload: the new value) and publishes the value when it differs from
    the last published one. With ``tolerance`` > 0, numbers must move by more than that. The
    first value is published (and fires) when ``emit_first`` is set."""
    identifier = "quanta.state.change_detector"
    display_name = "Change Detector"
    category = "State/Detectors"
    type_vars = T
    inputs = {"value": Input("$T")}
    outputs = {"value": Output("$T")}
    event_outputs = {"changed": EventOutput()}
    parameters = {"tolerance": Parameter("float", default=0.0, minimum=0.0, runtime_mutable=True),
                  "emit_first": Parameter("bool", default=True)}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._has = False
        self._last = None

    def process(self, inputs, ctx):
        v = inputs["value"]
        if not self._has:
            self._has, self._last = True, v
            if self.parameters["emit_first"]:
                ctx.fire("changed", v)
                return {"value": v}
            return None
        tol = self.parameters["tolerance"]
        num = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (v, self._last))
        changed = abs(v - self._last) > tol if (tol and num) else v != self._last
        if not changed:
            ctx.count("unchanged")
            return None
        self._last = v
        ctx.fire("changed", v)
        return {"value": v}


class ThresholdDetector(Node):
    """Compares a number with ``threshold`` using hysteresis: the state becomes high above
    threshold + hysteresis and low below threshold - hysteresis, so noise near the threshold
    does not chatter. Publishes ``above`` on every value and fires ``rising`` / ``falling`` when
    the state flips. The first value sets the state without firing."""
    identifier = "quanta.state.threshold"
    display_name = "Threshold Detector"
    category = "State/Detectors"
    inputs = {"value": Input("core.number")}
    outputs = {"above": Output("core.bool")}
    event_outputs = {"rising": EventOutput(), "falling": EventOutput()}
    parameters = {"threshold": Parameter("float", default=0.0, runtime_mutable=True),
                  "hysteresis": Parameter("float", default=0.0, minimum=0.0, runtime_mutable=True)}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._state = None

    def process(self, inputs, ctx):
        v = inputs["value"]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise NodeError(f"value must be a number, got {type(v).__name__}")
        th, h = self.parameters["threshold"], self.parameters["hysteresis"]
        if self._state is None:
            self._state = v > th
        elif not self._state and v > th + h:
            self._state = True
            ctx.fire("rising", v)
        elif self._state and v < th - h:
            self._state = False
            ctx.fire("falling", v)
        return {"above": self._state}


class EdgeDetector(Node):
    """Rising and falling edge detector for a boolean: fires ``rising`` on false -> true and
    ``falling`` on true -> false. The first value fires nothing unless ``initial`` says what the
    signal was before it."""
    identifier = "quanta.state.edge"
    display_name = "Edge Detector (Rising/Falling)"
    category = "State/Detectors"
    inputs = {"value": Input("core.bool")}
    event_outputs = {"rising": EventOutput(), "falling": EventOutput()}
    parameters = {"initial": Parameter("choice", default="unknown", choices=["unknown", "false", "true"],
                                       description="the signal before the first value")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._prev = {"unknown": None, "false": False, "true": True}[self.parameters["initial"]]

    def process(self, inputs, ctx):
        v = inputs["value"]
        if not isinstance(v, bool):
            raise NodeError("value must be a bool")
        if self._prev is False and v:
            ctx.fire("rising")
        elif self._prev is True and not v:
            ctx.fire("falling")
        self._prev = v


DETECTOR_NODES = [ChangeDetector, ThresholdDetector, EdgeDetector]
