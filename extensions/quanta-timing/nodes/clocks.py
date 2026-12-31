"""Clock sources. A tick is an event with a ``tick`` index; it has no fixed physical duration."""
from __future__ import annotations

import asyncio
import time

from quanta.sdk import EventOutput, Node, Output, Parameter


class VirtualClock(Node):
    """Ticks in virtual time: tick i happens at ``start + i * interval`` (virtual seconds).
    Deterministic; runs as fast as the workflow can process it."""
    identifier = "quanta.timing.virtual_clock"
    display_name = "Virtual Clock"
    category = "Timing/Clocks"
    outputs = {"index": Output("core.int"), "time": Output("core.float")}
    event_outputs = {"tick": EventOutput("one event per tick")}
    parameters = {
        "count": Parameter("int", default=10, minimum=0, description="number of ticks (0 = unbounded)"),
        "interval": Parameter("float", default=1.0, minimum=0.0, unit="s", description="virtual seconds per tick"),
        "start": Parameter("float", default=0.0, unit="s"),
    }
    time_domain = "virtual"

    async def generate(self, ctx):
        n, i = self.parameters["count"], 0
        while n == 0 or i < n:
            t = self.parameters["start"] + i * self.parameters["interval"]
            await ctx.emit({"index": i, "time": t}, {"tick": i}, time=t, tick=i)
            i += 1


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


CLOCK_NODES = [VirtualClock, RealtimeClock, ManualTrigger]
