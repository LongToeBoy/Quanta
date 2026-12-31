"""Buffers with explicit capacity, overflow and underflow policies. Nothing is discarded without
a policy saying so, and every discarded item is counted (visible in the runtime inspector).

Values are stored by reference, not copied (QUANTA values are read-only by convention). Published
lists are new lists, so a consumer never sees a buffer change under it."""
from __future__ import annotations

import time as _time
from collections import deque

from quanta.sdk import EventInput, EventOutput, Input, Node, NodeError, Output, Parameter, TypeVar

from .common import Fresh

T = {"T": TypeVar(description="the type of the buffered values")}
CAPACITY = Parameter("int", default=100, minimum=1, maximum=1_000_000, description="maximum number of items")


def _now(ctx, port: str = "value") -> float:
    """The data's time (virtual in simulated runs), else the activation's, else the wall clock."""
    m = ctx.meta(port)
    if m is not None and m.time is not None:
        return m.time
    if ctx.time is not None:
        return ctx.time
    return _time.monotonic()


class _Store(Fresh, Node):
    """Shared logic of FIFO Queue and LIFO Stack. A new value is pushed before an event of the
    same activation is handled (so a same-tick push and pop never lose the pushed value)."""
    type_vars = T
    inputs = {"value": Input("$T", "each new value is pushed", optional=True)}
    outputs = {"value": Output("$T", "the popped item"), "size": Output("core.int")}
    event_inputs = {"pop": EventInput(), "clear": EventInput()}
    event_outputs = {"overflow": EventOutput("an item was dropped (payload: the dropped item)"),
                     "empty": EventOutput("pop on an empty buffer (underflow)")}
    parameters = {
        "capacity": CAPACITY,
        "overflow": Parameter("choice", default="drop_oldest", choices=["drop_oldest", "drop_newest", "error"],
                              description="when full: drop the oldest item, ignore the new one, or fail"),
        "underflow": Parameter("choice", default="ignore", choices=["ignore", "error"],
                               description="pop on empty: fire 'empty' and publish nothing, or fail"),
    }
    auto = "any_new"
    stateful = True
    run_in_thread = False
    _lifo = False

    def reset(self):
        self._items: deque = deque()
        self._reset_fresh()

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else None
        out = self._push(inputs["value"], ctx) if self._fresh(inputs, ctx) else None
        if port in ("pop", "clear"):
            return self._event(port, ctx)
        return out

    def _event(self, port, ctx):
        p = self.parameters
        if port == "clear":
            n = len(self._items)
            self._items.clear()
            if n:
                ctx.count("cleared", n)
            return {"size": 0}
        if port == "pop":
            if not self._items:
                if p["underflow"] == "error":
                    raise NodeError("pop on an empty buffer")
                ctx.count("underflow")
                ctx.fire("empty")
                return {"size": 0}
            v = self._items.pop() if self._lifo else self._items.popleft()
            return {"value": v, "size": len(self._items)}

    def _push(self, value, ctx):
        p = self.parameters
        if len(self._items) >= p["capacity"]:
            if p["overflow"] == "error":
                raise NodeError(f"buffer full ({p['capacity']} items)")
            ctx.count("dropped")
            if p["overflow"] == "drop_newest":
                ctx.fire("overflow", value)
                return {"size": len(self._items)}
            # drop_oldest: the item that would be popped last in a stack, first in a queue
            ctx.fire("overflow", self._items.popleft())
        self._items.append(value)
        return {"size": len(self._items)}


class FifoQueue(_Store):
    """First in, first out. Each new ``value`` is pushed; ``pop`` publishes the oldest item."""
    identifier = "quanta.state.fifo"
    display_name = "FIFO Queue"
    category = "State/Buffers"


class LifoStack(_Store):
    """Last in, first out. Each new ``value`` is pushed; ``pop`` publishes the newest item.
    ``drop_oldest`` drops the bottom of the stack."""
    identifier = "quanta.state.lifo"
    display_name = "LIFO Stack"
    category = "State/Buffers"
    _lifo = True


class RollingBuffer(Fresh, Node):
    """Rolling (ring) buffer: keeps the last ``capacity`` values, oldest first. When full, each new
    value overwrites the oldest one, counted as ``overwritten``; this is the buffer's documented
    retention policy. ``emit`` chooses when the window is published: after every value, only once
    the buffer is full, or only on ``read``."""
    identifier = "quanta.state.rolling_buffer"
    display_name = "Rolling (Ring) Buffer"
    category = "State/Buffers"
    type_vars = T
    inputs = {"value": Input("$T", optional=True)}
    outputs = {"window": Output("core.list", "the buffered values, oldest first"),
               "size": Output("core.int"), "full": Output("core.bool")}
    event_inputs = {"read": EventInput(), "clear": EventInput()}
    parameters = {"capacity": CAPACITY,
                  "emit": Parameter("choice", default="every", choices=["every", "when_full", "on_read"])}
    auto = "any_new"
    stateful = True
    run_in_thread = False

    def reset(self):
        self._buf: deque = deque(maxlen=self.parameters["capacity"])
        self._reset_fresh()

    def _out(self):
        return {"window": list(self._buf), "size": len(self._buf), "full": len(self._buf) == self._buf.maxlen}

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else None
        fresh = self._fresh(inputs, ctx)
        if fresh:
            self._append(inputs["value"], ctx)
        if port == "clear":
            self._buf.clear()
            return self._out()
        if port == "read" or ctx.cause == "exec":
            return self._out()
        if not fresh:
            return None
        emit = self.parameters["emit"]
        if emit == "every" or (emit == "when_full" and len(self._buf) == self._buf.maxlen):
            return self._out()
        return {"size": len(self._buf), "full": len(self._buf) == self._buf.maxlen}

    def _append(self, value, ctx):
        if len(self._buf) == self._buf.maxlen:
            ctx.count("overwritten")
        self._buf.append(value)


class BatchCollector(Fresh, Node):
    """Collects values into batches of ``size`` and publishes each full batch as a list, then
    starts an empty one (batches never overlap; nothing is dropped). ``flush`` publishes a
    partial batch early (nothing when empty)."""
    identifier = "quanta.state.batch"
    display_name = "Batch Collector"
    category = "State/Buffers"
    type_vars = T
    inputs = {"value": Input("$T", optional=True)}
    outputs = {"batch": Output("core.list"), "pending": Output("core.int")}
    event_inputs = {"flush": EventInput()}
    parameters = {"size": Parameter("int", default=10, minimum=1, maximum=1_000_000)}
    auto = "any_new"
    stateful = True
    run_in_thread = False

    def reset(self):
        self._items: list = []
        self._reset_fresh()

    def process(self, inputs, ctx):
        fresh = self._fresh(inputs, ctx)
        if fresh:
            self._items.append(inputs["value"])
        if ctx.event is not None and ctx.event.port == "flush":
            if not self._items:
                return {"pending": 0}
            batch, self._items = self._items, []
            return {"batch": batch, "pending": 0}
        if not fresh:
            return None
        if len(self._items) >= self.parameters["size"]:
            batch, self._items = self._items, []
            return {"batch": batch, "pending": 0}
        return {"pending": len(self._items)}


class RateLimiter(Node):
    """Passes at most one value per ``interval`` seconds; values arriving sooner are dropped and
    counted as ``dropped``. Time is the value's timestamp (virtual in simulated runs), else the
    wall clock."""
    identifier = "quanta.state.rate_limiter"
    display_name = "Rate Limiter"
    category = "State/Buffers"
    type_vars = T
    inputs = {"value": Input("$T")}
    outputs = {"value": Output("$T")}
    parameters = {"interval": Parameter("float", default=1.0, minimum=0.0, unit="s", runtime_mutable=True)}
    stateful = True
    run_in_thread = False

    def reset(self):
        self._last = None

    def process(self, inputs, ctx):
        now = _now(ctx)
        if self._last is not None and now - self._last < self.parameters["interval"]:
            ctx.count("dropped")
            return None
        self._last = now
        return {"value": inputs["value"]}


BUFFER_NODES = [FifoQueue, LifoStack, RollingBuffer, BatchCollector, RateLimiter]
