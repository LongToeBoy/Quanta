"""Holding values over time."""
from __future__ import annotations

from quanta.sdk import EventInput, Input, Node, NodeError, Output, Parameter, TypeVar

from .common import Fresh

T = {"T": TypeVar(description="the type of the held value")}
NUM = {"T": TypeVar("core.number", description="int or float")}
NOTHING = None  # a json parameter of null means "no initial value"


def initial_value(node):
    """The ``initial`` parameter converted to the node's resolved ``$T`` (int <-> float when the
    value allows it), so a numeric default never trips the output type check."""
    v = node.parameters["initial"]
    t = node.type_bindings.get("T")
    if v is NOTHING or isinstance(v, bool):
        return v
    if t == "core.int" and isinstance(v, float):
        if v.is_integer():
            return int(v)
        raise NodeError(f"parameter 'initial' is {v!r}, which is not a whole number, but this node holds core.int values")
    if t == "core.float" and isinstance(v, int):
        return float(v)
    return v


class Register(Node):
    """Stores the latched ``value`` when ``write`` fires and publishes it. ``read`` and ``@exec``
    re-publish the stored value; ``clear`` restores ``initial``. Later changes of the input do not
    affect the stored value until the next ``write``. Nothing is published while it holds no
    value (``initial`` null)."""
    identifier = "quanta.state.register"
    display_name = "Register"
    category = "State/Memory"
    type_vars = T
    inputs = {"value": Input("$T", optional=True)}
    outputs = {"value": Output("$T")}
    event_inputs = {"write": EventInput(), "read": EventInput(), "clear": EventInput()}
    parameters = {"initial": Parameter("json", default=None, description="value before the first write (null = none)")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._v = initial_value(self)

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else None
        if port == "write":
            if "value" not in inputs:
                ctx.count("empty_write")
                return
            self._v = inputs["value"]
        elif port == "clear":
            self._v = initial_value(self)
        if self._v is NOTHING:
            return
        return {"value": self._v}


class SampleHold(Node):
    """Sample and Hold: each ``@exec`` (or ``sample`` event) publishes the input's current value;
    between samples the output keeps the last one. Input arrivals alone never activate it."""
    identifier = "quanta.state.sample_hold"
    display_name = "Sample and Hold"
    category = "State/Memory"
    aliases = ("quanta.timing.sample",)
    type_vars = T
    inputs = {"value": Input("$T")}
    outputs = {"value": Output("$T")}
    event_inputs = {"sample": EventInput()}
    auto = "never"
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": inputs["value"]}


class Previous(Node):
    """Previous Value: on each new input, publishes the input before it. The first input publishes
    ``initial`` (or nothing when it is null)."""
    identifier = "quanta.state.previous"
    display_name = "Previous Value"
    category = "State/Memory"
    type_vars = T
    inputs = {"value": Input("$T")}
    outputs = {"value": Output("$T")}
    parameters = {"initial": Parameter("json", default=None, description="published for the first input (null = nothing)")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._prev = initial_value(self)

    def process(self, inputs, ctx):
        out, self._prev = self._prev, inputs["value"]
        return None if out is NOTHING else {"value": out}


class Delay(Node):
    """Clocked unit delay. Each ``@exec`` publishes the value latched at that moment (the input's
    previous publication), or ``initial`` before the first one. Its input never causes an
    activation, so it is a state boundary and may close feedback loops."""
    identifier = "quanta.state.delay"
    display_name = "Delay"
    category = "State/Memory"
    aliases = ("quanta.demo.delay",)
    type_vars = T
    inputs = {"value": Input("$T", optional=True)}
    outputs = {"value": Output("$T")}
    parameters = {"initial": Parameter("json", default=0.0, description="published before the input has a value")}
    auto = "never"
    state_boundary = True
    run_in_thread = False

    def process(self, inputs, ctx):
        if "value" in inputs:
            return {"value": inputs["value"]}
        initial = initial_value(self)
        return None if initial is NOTHING else {"value": initial}


class Counter(Node):
    """Publishes start, start + step, ... on successive activations. ``reset`` (event) restarts at
    ``start`` and publishes it."""
    identifier = "quanta.state.counter"
    display_name = "Counter"
    category = "State/Memory"
    aliases = ("quanta.demo.counter",)
    outputs = {"count": Output("core.int")}
    event_inputs = {"reset": EventInput()}
    parameters = {"start": Parameter("int", default=0), "step": Parameter("int", default=1)}
    auto = "once"
    stateful = True
    deterministic = False
    run_in_thread = False

    def reset(self):
        self._n = self.parameters["start"]

    def process(self, inputs, ctx):
        if ctx.event is not None and ctx.event.port == "reset":
            self._n = self.parameters["start"]
        value = self._n
        self._n += self.parameters["step"]
        return {"count": value}


class Accumulator(Fresh, Node):
    """Running sum of the input values, published after each one. ``reset`` (event) sets the total
    back to ``initial``; a value arriving in the same activation is added after the reset. Integer
    inputs keep an integer total."""
    identifier = "quanta.state.accumulator"
    display_name = "Accumulator (Resettable)"
    category = "State/Memory"
    type_vars = NUM
    inputs = {"value": Input("$T", optional=True)}
    outputs = {"total": Output("$T")}
    event_inputs = {"reset": EventInput()}
    parameters = {"initial": Parameter("json", default=0, description="starting total (a number)")}
    auto = "any_new"
    stateful = True
    run_in_thread = False

    def _initial(self):
        v = self.parameters["initial"]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise NodeError("initial must be a number")
        return v

    def reset(self):
        self._total = self._initial()
        self._reset_fresh()

    def process(self, inputs, ctx):
        fresh = self._fresh(inputs, ctx)
        if ctx.event is not None and ctx.event.port == "reset":
            self._total = self._initial()
            if not fresh:
                return {"total": self._total}
        if not fresh:
            return None
        v = inputs["value"]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise NodeError(f"value must be a number, got {type(v).__name__}")
        self._total += v
        return {"total": self._total}


MEMORY_NODES = [Register, SampleHold, Previous, Delay, Counter, Accumulator]
