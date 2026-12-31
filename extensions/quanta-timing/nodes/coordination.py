"""Event coordination built from ordinary nodes: the engine itself has no such policies."""
from __future__ import annotations

from quanta.sdk import EventInput, EventOutput, Input, Node, Output, Parameter


class Divider(Node):
    """Fires ``out`` on every n-th ``in`` event (a derived clock with its own tick index)."""
    identifier = "quanta.timing.divider"
    display_name = "Clock Divider"
    category = "Timing/Events"
    event_inputs = {"in": EventInput()}
    event_outputs = {"out": EventOutput()}
    parameters = {"n": Parameter("int", default=2, minimum=1), "domain": Parameter("string", default="")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._seen = 0
        self._ticks = 0

    def process(self, inputs, ctx):
        self._seen += 1
        if self._seen % self.parameters["n"] == 0:
            ctx.fire("out", ctx.event.payload, tick=self._ticks, domain=self.parameters["domain"] or ctx.node_id)
            self._ticks += 1


class Barrier(Node):
    """Fires ``out`` once both ``a`` and ``b`` have arrived since the last firing.
    Extra arrivals on the same input before the other one are counted as ``extra``."""
    identifier = "quanta.timing.barrier"
    display_name = "Barrier"
    category = "Timing/Events"
    event_inputs = {"a": EventInput(), "b": EventInput()}
    event_outputs = {"out": EventOutput()}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._got = {}

    def process(self, inputs, ctx):
        port = ctx.event.port
        if port in self._got:
            ctx.count("extra")
        self._got[port] = ctx.event
        if len(self._got) == 2:
            a, b = self._got["a"], self._got["b"]
            same = (a.domain, a.tick) == (b.domain, b.tick)
            ctx.fire("out", {"a": a.payload, "b": b.payload},
                     domain=a.domain if same else None, tick=a.tick if same else None)
            self._got = {}


class Gate(Node):
    """Forwards ``in`` events to ``out`` while open. ``open`` (data) overrides the parameter."""
    identifier = "quanta.timing.gate"
    display_name = "Gate"
    category = "Timing/Events"
    inputs = {"open": Input("core.bool", optional=True)}
    event_inputs = {"in": EventInput()}
    event_outputs = {"out": EventOutput()}
    parameters = {"open": Parameter("bool", default=True, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        if inputs.get("open", self.parameters["open"]):
            ctx.fire("out", ctx.event.payload)
        else:
            ctx.count("blocked")


class EventCounter(Node):
    """Counts ``in`` events; publishes the count and fires ``out`` when ``limit`` is reached."""
    identifier = "quanta.timing.event_counter"
    display_name = "Event Counter"
    category = "Timing/Events"
    event_inputs = {"in": EventInput(), "reset": EventInput()}
    outputs = {"count": Output("core.int")}
    event_outputs = {"limit": EventOutput("fired once when count reaches the limit")}
    parameters = {"limit": Parameter("int", default=0, minimum=0, description="0 = no limit")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._n = 0

    def process(self, inputs, ctx):
        if ctx.event.port == "reset":
            self._n = 0
        else:
            self._n += 1
            if self._n == self.parameters["limit"]:
                ctx.fire("limit", self._n)
        return {"count": self._n}


class Sample(Node):
    """Sample-and-hold: publishes the latched input each time @exec fires."""
    identifier = "quanta.timing.sample"
    display_name = "Sample"
    category = "Timing/Data"
    inputs = {"value": Input("core.any")}
    outputs = {"value": Output("core.any")}
    auto = "never"
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": inputs["value"]}


# Barrier, Gate, EventCounter and Sample moved to quanta-logic and quanta-state,
# which register the old identifiers as aliases.
COORDINATION_NODES = [Divider]
