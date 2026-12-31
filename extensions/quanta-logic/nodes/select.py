"""Choosing between data values. All generic: ``$T`` is the type of the routed values."""
from __future__ import annotations

from quanta.sdk import Input, Node, NodeError, Output, Parameter, TypeVar

T = {"T": TypeVar(description="the type of the routed values")}


def _index(inputs, params, n: int) -> int:
    i = inputs.get("index", params["index"])
    if isinstance(i, bool) or not isinstance(i, int):
        raise NodeError(f"index must be an integer, got {type(i).__name__}")
    if not 0 <= i < n:
        raise NodeError(f"index {i} is out of range (0..{n - 1})")
    return i


class Select(Node):
    """Publishes ``if_true`` or ``if_false`` depending on ``condition``. Activates when any input
    is new (and all have a value), so a changed condition re-selects."""
    identifier = "quanta.logic.select"
    display_name = "Conditional Select"
    category = "Logic/Select"
    type_vars = T
    inputs = {"condition": Input("core.bool"), "if_true": Input("$T"), "if_false": Input("$T")}
    outputs = {"value": Output("$T")}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        c = inputs["condition"]
        if not isinstance(c, bool):
            raise NodeError("condition must be a bool")
        return {"value": inputs["if_true"] if c else inputs["if_false"]}


class Switch(Node):
    """Routes ``value`` to the ``true`` or the ``false`` output; the other output is not published,
    so only the chosen branch runs downstream. ``condition`` (data) overrides the parameter.
    Activates on each new ``value``."""
    identifier = "quanta.logic.switch"
    display_name = "Data Switch"
    category = "Logic/Select"
    type_vars = T
    inputs = {"value": Input("$T"), "condition": Input("core.bool", optional=True)}
    outputs = {"true": Output("$T"), "false": Output("$T")}
    parameters = {"condition": Parameter("bool", default=True, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        c = inputs.get("condition", self.parameters["condition"])
        if not isinstance(c, bool):
            raise NodeError("condition must be a bool")
        return {"true" if c else "false": inputs["value"]}


class Multiplexer(Node):
    """Publishes the input selected by ``index`` (0-based). Add inputs in the port editor; all
    are ``$T``. Activates when any input is new and every input has a value."""
    identifier = "quanta.logic.mux"
    display_name = "Multiplexer"
    category = "Logic/Select"
    type_vars = T
    dynamic_interface = {"inputs": True}
    inputs = {"index": Input("core.int", optional=True), "in0": Input("$T"), "in1": Input("$T")}
    outputs = {"value": Output("$T")}
    parameters = {"index": Parameter("int", default=0, minimum=0, runtime_mutable=True)}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        choices = [p for p in self.inputs if p != "index"]
        if not choices:
            raise NodeError("no inputs to select from")
        return {"value": inputs[choices[_index(inputs, self.parameters, len(choices))]]}


class Demultiplexer(Node):
    """Publishes ``value`` on the output selected by ``index`` (0-based) only. Add outputs in the
    port editor. An index out of range fails the activation."""
    identifier = "quanta.logic.demux"
    display_name = "Demultiplexer"
    category = "Logic/Select"
    type_vars = T
    dynamic_interface = {"outputs": True}
    inputs = {"value": Input("$T"), "index": Input("core.int", optional=True)}
    outputs = {"out0": Output("$T"), "out1": Output("$T")}
    parameters = {"index": Parameter("int", default=0, minimum=0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        outs = list(self.outputs)
        if not outs:
            raise NodeError("no outputs to route to")
        return {outs[_index(inputs, self.parameters, len(outs))]: inputs["value"]}


SELECT_NODES = [Select, Switch, Multiplexer, Demultiplexer]
