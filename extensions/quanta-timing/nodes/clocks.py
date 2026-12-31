"""Clock sources. A tick is an event with a ``tick`` index; it has no fixed physical duration.

* Virtual Clock and Step Clock are ``virtual`` sources: in deterministic mode every tick is
  processed to quiescence (all downstream work, including async nodes, has finished) before
  the next tick is even proposed. That is genuine simulation; ``rate`` only paces it.
* Realtime Clock and Accelerated Clock are ``realtime`` sources: they tick on the wall clock
  and do not wait for downstream work (Accelerated Clock can, with ``sync = ack``).

Control events (pause, resume, step, advance, advance_to, reset, set_rate, ack, set_speed) are
handled by ``process()`` on the event loop while ``generate()`` runs; both live on the loop, so
they share state without locks."""
from __future__ import annotations

import asyncio
import time

from quanta.sdk import EventInput, EventOutput, Node, NodeError, Output, Parameter

CAT = "Timing/Clocks"


def _number(payload, what: str) -> float | None:
    if payload is None:
        return None
    if isinstance(payload, dict):
        for k in ("time", "seconds", "value", "rate"):
            if k in payload:
                payload = payload[k]
                break
    try:
        return float(payload)
    except (TypeError, ValueError):
        raise NodeError(f"{what}: expected a number, got {payload!r}") from None


class VirtualClock(Node):
    """Ticks in virtual (simulated) time, independent of the wall clock. Tick ``index`` happens at
    virtual ``time``, starting at ``start`` and advancing by ``interval`` per tick.

    In deterministic mode (the default when all sources are virtual) each tick and everything it
    causes downstream finish before the next tick: completion is guaranteed, however fast the
    clock is. ``rate`` 0 runs as fast as that allows; a positive ``rate`` paces ticks at that many
    virtual seconds per wall second (1 = real time, 10 = ten times faster).

    ``mode = free`` ticks on its own; ``step`` emits the first tick (with ``autostart``) and then
    one tick per ``step`` event, for example from the last node's ``@done`` (completion-driven).
    Control events: ``pause`` and ``resume`` (free mode), ``step`` (one tick, also while paused),
    ``advance`` (payload: virtual seconds; the next tick comes that much after the last one),
    ``advance_to`` (payload: a virtual timestamp, not before the last tick), ``reset`` (back to
    index 0 at ``start``) and ``set_rate``. A paused or waiting clock keeps virtual time standing
    still and does not hold other virtual sources back. In realtime mode, or with
    ``until = cancelled``, it keeps the run alive (end it with ``count``, ``idle_timeout`` or by
    stopping the run); in a deterministic run that waits for quiescence, the run ends when every
    source waits and nothing else is pending."""
    identifier = "quanta.timing.virtual_clock"
    display_name = "Virtual Clock"
    category = CAT
    time_domain = "virtual"
    run_in_thread = False
    outputs = {"index": Output("core.int"), "time": Output("core.float", description="virtual seconds")}
    event_inputs = {"pause": EventInput(), "resume": EventInput(), "step": EventInput("emit one tick"),
                    "advance": EventInput("payload: virtual seconds to the next tick"),
                    "advance_to": EventInput("payload: virtual time of the next tick"),
                    "reset": EventInput("back to index 0 at start"),
                    "set_rate": EventInput("payload: virtual seconds per wall second; 0 = unpaced")}
    event_outputs = {"tick": EventOutput("one event per tick"),
                     "state": EventOutput("payload: running, index, time and rate after a control event")}
    parameters = {
        "count": Parameter("int", default=10, minimum=0, description="number of ticks (0 = unbounded)"),
        "interval": Parameter("float", default=1.0, minimum=0.0, unit="s", description="virtual seconds per tick"),
        "start": Parameter("float", default=0.0, unit="s"),
        "mode": Parameter("choice", default="free", choices=("free", "step")),
        "autostart": Parameter("bool", default=True, description="free: start running; step: emit the first tick"),
        "rate": Parameter("float", default=0.0, minimum=0.0, runtime_mutable=True,
                          description="virtual seconds per wall second; 0 = as fast as possible"),
        "idle_timeout": Parameter("float", default=0.0, minimum=0.0, unit="s",
                                  description="end after this many wall seconds paused or waiting; 0 = never"),
    }
    # ----- shared state between generate() and process() -----
    def _init_state(self) -> None:
        p = self.parameters
        self._running = p["mode"] == "free" and p["autostart"]
        self._steps = 1 if p["mode"] == "step" and p["autostart"] else 0
        self._next: float | None = None   # virtual time of the next tick, when set explicitly
        self._reset = False
        self._index, self._time = 0, p["start"]
        self._last: float | None = None   # virtual time of the last tick
        self._rate = p["rate"]
        self._wake = asyncio.Event()

    def state(self) -> dict:
        return {"running": self._running, "index": self._index, "time": self._time, "rate": self._rate,
                "last": self._last}

    def setup(self, ctx):
        self._wake = None

    def process(self, inputs, ctx):
        if self._wake is None:  # an event before the source started
            self._init_state()
        port = ctx.event.port if ctx.event is not None else "step"
        payload = ctx.event.payload if ctx.event is not None else None
        if port == "pause":
            self._running = False
        elif port == "resume":
            self._running = True
        elif port == "step":
            self._steps += 1
        elif port == "advance":
            dt = _number(payload, "advance")
            dt = self.parameters["interval"] if dt is None else dt
            if dt < 0:
                raise NodeError("advance: virtual time cannot go backwards")
            self._next, self._steps = (self._last if self._last is not None else self._time) + dt, self._steps + 1
        elif port == "advance_to":
            t = _number(payload, "advance_to")
            if t is None:
                raise NodeError("advance_to: the payload must be a virtual timestamp")
            if self._last is not None and t < self._last:
                raise NodeError(f"advance_to: {t} is before the last tick at {self._last}")
            self._next, self._steps = t, self._steps + 1
        elif port == "reset":
            self._reset = True
            self._steps = 1 if self.parameters["mode"] == "step" and self.parameters["autostart"] else 0
        elif port == "set_rate":
            r = _number(payload, "set_rate")
            if r is None or r < 0:
                raise NodeError("set_rate: expected a rate of 0 or more")
            self._rate = r
        self._wake.set()
        ctx.fire("state", self.state())
        return {}

    def _due(self) -> bool:
        return self._reset or self._steps > 0 or self._running

    async def generate(self, ctx):
        if self._wake is None:
            self._init_state()
        p = self.parameters
        wall_last = None
        while not ctx.cancelled:
            idle = p["idle_timeout"] or None
            while not self._due():
                self._wake.clear()
                # wait_for: in deterministic mode a paused clock does not hold other sources back
                if not await ctx.wait_for(self._wake, idle):
                    ctx.count("idle_timeouts")
                    return
            if self._reset:
                self._reset = False
                self._index, self._time, self._last, self._next = 0, p["start"], None, None
                wall_last = None
                if not self._due():
                    continue
            if p["count"] and self._index >= p["count"]:
                return
            stepped = self._steps > 0
            t = self._next if self._next is not None else self._time
            rate = self._rate
            if rate > 0 and not stepped and wall_last is not None and self._last is not None:
                delay = wall_last + (t - self._last) / rate - time.monotonic()
                if delay > 0:  # paced; a control event (pause, step, rate) interrupts the wait
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), delay)
                        continue  # re-evaluate after the control event
                    except asyncio.TimeoutError:
                        pass
            if stepped:
                self._steps -= 1
            self._next = None
            i = self._index
            await ctx.emit({"index": i, "time": t}, {"tick": i}, time=t, tick=i)
            wall_last = time.monotonic()
            self._last, self._index, self._time = t, i + 1, t + p["interval"]


class RealtimeClock(Node):
    """Ticks on the wall clock at ``rate`` Hz. When processing falls behind, ``missed`` decides:
    ``skip`` drops the missed ticks (counted as missed_ticks), ``catch_up`` emits them late."""
    identifier = "quanta.timing.realtime_clock"
    display_name = "Realtime Clock"
    category = "Timing/Clocks"
    outputs = {"index": Output("core.int"), "time": Output("core.float")}
    event_outputs = {"tick": EventOutput("one event per tick")}
    parameters = {
        "rate": Parameter("float", default=10.0, minimum=0.001, unit="Hz", runtime_mutable=True),
        "count": Parameter("int", default=0, minimum=0, description="number of ticks (0 = until cancelled)"),
        "missed": Parameter("choice", default="skip", choices=("skip", "catch_up")),
    }
    time_domain = "realtime"

    async def generate(self, ctx):
        n, i = self.parameters["count"], 0
        t0 = time.monotonic()
        wall0 = time.time()
        due = 0.0
        while (n == 0 or i < n) and not ctx.cancelled:
            delay = t0 + due - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            await ctx.emit({"index": i, "time": wall0 + due}, {"tick": i}, time=wall0 + due, tick=i)
            i += 1
            period = 1.0 / self.parameters["rate"]
            due += period
            behind = time.monotonic() - (t0 + due)
            if behind > period and self.parameters["missed"] == "skip":
                skipped = int(behind // period)
                ctx.count("missed_ticks", skipped)
                due += skipped * period
                i += skipped


class ManualTrigger(Node):
    """Fires ``fired`` each time it receives an event on @exec, e.g. from the UI button
    (``run.send_event(node, "@exec")``). Keep the run alive with until='cancelled'."""
    identifier = "quanta.timing.manual_trigger"
    display_name = "Manual Trigger"
    category = "Timing/Clocks"
    outputs = {"count": Output("core.int")}
    event_outputs = {"fired": EventOutput()}
    auto = "never"
    stateful = True
    run_in_thread = False

    def reset(self):
        self._n = 0

    def process(self, inputs, ctx):
        self._n += 1
        ctx.fire("fired", ctx.event.payload if ctx.event else None, tick=self._n - 1, domain=ctx.node_id)
        return {"count": self._n}


class StepClock(VirtualClock):
    """A Virtual Clock that advances only when told to: the first tick is emitted at the start,
    then one tick per ``step`` event. Wire the ``@done`` of the last node of a chain to ``step``
    to advance exactly when the previous tick's work has completed, in deterministic and in
    realtime mode alike (asynchronous nodes included). ``advance`` and ``advance_to`` set the
    virtual time of the next tick."""
    identifier = "quanta.timing.step_clock"
    display_name = "Step Clock"
    parameters = {**VirtualClock.parameters,
                  "count": Parameter("int", default=0, minimum=0, description="number of ticks (0 = unbounded)"),
                  "mode": Parameter("choice", default="step", choices=("free", "step"))}


class AcceleratedClock(Node):
    """Realtime ticks carrying accelerated virtual timestamps: tick ``index`` has virtual ``time``
    ``start + index * interval`` and is emitted after ``index * interval / speed`` wall seconds.

    This is fast event generation, not simulation: the clock does not wait for downstream work,
    so slow or asynchronous nodes see ticks pile up (their busy policy decides) or, with
    ``missed = skip``, ticks are skipped and counted as ``missed_ticks``. With ``sync = ack``
    each tick after the first waits for an ``ack`` event (for example the last node's
    ``@done``) up to ``ack_timeout`` wall seconds, counted as ``ack_timeouts``. For guaranteed
    completion use Virtual Clock or Step Clock in deterministic mode. ``start_now`` starts the
    virtual time at the current wall-clock time (an accelerated wall clock)."""
    identifier = "quanta.timing.accelerated_clock"
    display_name = "Accelerated Clock"
    category = CAT
    time_domain = "realtime"
    run_in_thread = False
    outputs = {"index": Output("core.int"), "time": Output("core.float", description="virtual seconds"),
               "wall": Output("core.float", description="wall-clock Unix time of emission")}
    event_inputs = {"pause": EventInput(), "resume": EventInput(), "ack": EventInput("the previous tick is done"),
                    "set_speed": EventInput("payload: the new speed factor")}
    event_outputs = {"tick": EventOutput("one event per tick")}
    parameters = {
        "interval": Parameter("float", default=1.0, minimum=1e-6, unit="s", description="virtual seconds per tick"),
        "speed": Parameter("float", default=10.0, minimum=1e-6, maximum=1e6, runtime_mutable=True,
                           description="virtual seconds per wall second"),
        "count": Parameter("int", default=0, minimum=0, description="0 = until the run stops"),
        "start": Parameter("float", default=0.0, unit="s"),
        "start_now": Parameter("bool", default=False),
        "missed": Parameter("choice", default="catch_up", choices=("skip", "catch_up")),
        "sync": Parameter("choice", default="none", choices=("none", "ack")),
        "ack_timeout": Parameter("float", default=5.0, minimum=0.0, unit="s"),
    }

    def setup(self, ctx):
        self._wake = asyncio.Event()
        self._paused = False
        self._acks = 0
        self._speed = None

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else ""
        if port == "pause":
            self._paused = True
        elif port == "resume":
            self._paused = False
        elif port == "ack":
            self._acks += 1
        elif port == "set_speed":
            s = _number(ctx.event.payload, "set_speed")
            if s is None or s <= 0:
                raise NodeError("set_speed: expected a positive speed")
            self._speed = s
        self._wake.set()
        return {}

    async def _wait(self, timeout: float | None) -> bool:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def generate(self, ctx):
        p = self.parameters
        n, i = p["count"], 0
        v0 = time.time() if p["start_now"] else p["start"]
        anchor_wall, anchor_virtual = time.monotonic(), 0.0   # virtual offset (index * interval) at anchor
        speed = p["speed"]
        while (n == 0 or i < n) and not ctx.cancelled:
            if self._speed is not None or p["speed"] != speed:  # re-anchor so the change applies from now
                speed_new = self._speed if self._speed is not None else p["speed"]
                self._speed = None
                anchor_virtual = i * p["interval"]
                anchor_wall, speed = time.monotonic(), speed_new
            while self._paused and not ctx.cancelled:
                await self._wait(0.2)
                anchor_virtual, anchor_wall = i * p["interval"], time.monotonic()
            if p["sync"] == "ack" and i > 0:
                deadline = time.monotonic() + p["ack_timeout"]
                while self._acks <= 0 and not ctx.cancelled:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        ctx.count("ack_timeouts")
                        break
                    await self._wait(left)
                self._acks = max(0, self._acks - 1)
                if time.monotonic() > anchor_wall + (i * p["interval"] - anchor_virtual) / speed:
                    anchor_wall, anchor_virtual = time.monotonic(), i * p["interval"]  # late ack: go on from now
            due = anchor_wall + (i * p["interval"] - anchor_virtual) / speed
            delay = due - time.monotonic()
            if delay > 0:
                if await self._wait(delay):
                    continue  # a control event arrived: re-evaluate
            elif p["missed"] == "skip" and -delay > p["interval"] / speed:
                skipped = int(-delay // (p["interval"] / speed))
                ctx.count("missed_ticks", skipped)
                i += skipped
                if n and i >= n:
                    break
            t = v0 + i * p["interval"]
            await ctx.emit({"index": i, "time": t, "wall": time.time()}, {"tick": i}, time=t, tick=i)
            i += 1


CLOCK_NODES = [VirtualClock, RealtimeClock, ManualTrigger, StepClock, AcceleratedClock]
