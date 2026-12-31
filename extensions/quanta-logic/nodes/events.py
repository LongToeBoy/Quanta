"""Event routing and synchronization.

Synchronization semantics (no node synchronizes implicitly; each node only sees its own inputs):

* Event AND keeps, per input, the latest event since its last firing. It fires once every input
  has one, then forgets them all. A second arrival on an input that already has one replaces it
  and is counted as ``extra``. The output carries the tick and clock domain of the inputs when
  they all agree, else none.
* Event OR fires once per arriving event, in arrival order; nothing is merged or held.
* Gate, Router, Counter and Debounce act on each event independently, in arrival order.
"""
from __future__ import annotations

import time as _time

from quanta.sdk import EventInput, EventOutput, Input, Node, NodeError, Output, Parameter


class Gate(Node):
    """Conditional Event Gate: forwards ``in`` events to ``out`` while the condition is true.
    The ``open`` data input, when connected, overrides the ``open`` parameter. Blocked events are
    counted as ``blocked``."""
    identifier = "quanta.logic.gate"
    display_name = "Conditional Event Gate"
    category = "Logic/Events"
    aliases = ("quanta.timing.gate",)
    inputs = {"open": Input("core.bool", "the condition", optional=True)}
    event_inputs = {"in": EventInput()}
    event_outputs = {"out": EventOutput()}
    parameters = {"open": Parameter("bool", default=True, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        if ctx.event is None or ctx.event.port != "in":
            return
        if inputs.get("open", self.parameters["open"]):
            ctx.fire("out", ctx.event.payload)
        else:
            ctx.count("blocked")


class Router(Node):
    """Event Router: fires the arriving event on the output selected by ``route`` (0-based; data
    input or parameter). Add outputs in the port editor. An out-of-range route drops the event
    and counts it as ``unrouted``."""
    identifier = "quanta.logic.router"
    display_name = "Event Router"
    category = "Logic/Events"
    dynamic_interface = {"event_outputs": True}
    inputs = {"route": Input("core.int", optional=True)}
    event_inputs = {"in": EventInput()}
    event_outputs = {"out0": EventOutput(), "out1": EventOutput()}
    parameters = {"route": Parameter("int", default=0, minimum=0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        if ctx.event is None or ctx.event.port != "in":
            return
        r = inputs.get("route", self.parameters["route"])
        outs = list(self.event_outputs)
        if isinstance(r, bool) or not isinstance(r, int) or not 0 <= r < len(outs):
            ctx.count("unrouted")
            return
        ctx.fire(outs[r], ctx.event.payload)


class EventAnd(Node):
    """Fires ``out`` once every event input has received an event since the last firing (a
    barrier). The payload is a dict: input name -> that input's latest payload. Add inputs in the
    port editor."""
    identifier = "quanta.logic.event_and"
    display_name = "Event AND"
    category = "Logic/Events"
    aliases = ("quanta.timing.barrier",)
    dynamic_interface = {"event_inputs": True}
    event_inputs = {"a": EventInput(), "b": EventInput()}
    event_outputs = {"out": EventOutput()}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._got = {}

    def process(self, inputs, ctx):
        ev = ctx.event
        if ev is None or ev.port not in self.event_inputs:
            return
        if ev.port in self._got:
            ctx.count("extra")
        self._got[ev.port] = ev
        if len(self._got) == len(self.event_inputs):
            evs = [self._got[p] for p in self.event_inputs]
            same = len({(e.domain, e.tick) for e in evs}) == 1
            ctx.fire("out", {p: self._got[p].payload for p in self.event_inputs},
                     domain=evs[0].domain if same else None, tick=evs[0].tick if same else None)
            self._got = {}


class EventOr(Node):
    """Fires ``out`` for every event on any input, with the same payload. ``source`` publishes the
    name of the input it came from, before the event is delivered."""
    identifier = "quanta.logic.event_or"
    display_name = "Event OR"
    category = "Logic/Events"
    dynamic_interface = {"event_inputs": True}
    event_inputs = {"a": EventInput(), "b": EventInput()}
    outputs = {"source": Output("core.string")}
    event_outputs = {"out": EventOutput()}
    run_in_thread = False

    def process(self, inputs, ctx):
        ev = ctx.event
        if ev is None or ev.port not in self.event_inputs:
            return
        ctx.fire("out", ev.payload)
        return {"source": ev.port}


class EventCounter(Node):
    """Counts ``in`` events and publishes the count; ``reset`` sets it to 0. Fires ``limit`` once,
    when the count reaches the limit (0 = no limit)."""
    identifier = "quanta.logic.event_counter"
    display_name = "Event Counter"
    category = "Logic/Events"
    aliases = ("quanta.timing.event_counter",)
    event_inputs = {"in": EventInput(), "reset": EventInput()}
    outputs = {"count": Output("core.int")}
    event_outputs = {"limit": EventOutput("fired once when count reaches the limit")}
    parameters = {"limit": Parameter("int", default=0, minimum=0, description="0 = no limit")}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._n = 0

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else None
        if port == "reset":
            self._n = 0
        elif port == "in":
            self._n += 1
            if self._n == self.parameters["limit"]:
                ctx.fire("limit", self._n)
        return {"count": self._n}


class Debounce(Node):
    """Suppresses bursts of events.

    * ``leading``: forwards an event only if no event (forwarded or not) arrived during the
      previous ``interval``; a continuous burst yields one event, at its start.
    * ``throttle``: forwards at most one event per ``interval``, measured from the last
      forwarded one.

    Time is the event's time (virtual in deterministic and simulated runs), or the monotonic wall
    clock when the event has none. Suppressed events are counted as ``suppressed``. A trailing
    debounce (fire after a quiet period) needs a timer and is not provided here."""
    identifier = "quanta.logic.debounce"
    display_name = "Event Debounce"
    category = "Logic/Events"
    event_inputs = {"in": EventInput()}
    event_outputs = {"out": EventOutput()}
    parameters = {"interval": Parameter("float", default=0.1, minimum=0.0, unit="s", runtime_mutable=True),
                  "mode": Parameter("choice", default="leading", choices=["leading", "throttle"])}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._last_seen = None
        self._last_sent = None

    def process(self, inputs, ctx):
        if ctx.event is None or ctx.event.port != "in":
            return
        now = ctx.event.time if ctx.event.time is not None else ctx.time
        if now is None:
            now = _time.monotonic()
        iv = self.parameters["interval"]
        ref = self._last_seen if self.parameters["mode"] == "leading" else self._last_sent
        self._last_seen = now
        if ref is not None and now - ref < iv:
            ctx.count("suppressed")
            return
        self._last_sent = now
        ctx.fire("out", ctx.event.payload)


EVENT_NODES = [Gate, Router, EventAnd, EventOr, EventCounter, Debounce]
