"""Measuring and scheduling: Stopwatch, Timer and Scheduled Event.

Stopwatch and Timer measure durations on the monotonic clock (immune to wall-clock changes);
Stopwatch can measure virtual time instead (``clock = event``). Scheduled Event fires at
wall-clock times (an interval aligned to the clock, an absolute time, or daily in a zone)."""
from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import date, datetime, timedelta

from quanta.sdk import EventInput, EventOutput, Node, NodeError, Output, Parameter

from .datetimes import TZ_HELP, iso, parse, to_datetime, tz_of

CAT = "Time"


def _seconds(payload, default: float, what: str) -> float:
    if payload is None or payload == "":
        return default
    if isinstance(payload, dict):
        payload = payload.get("delay", payload.get("seconds", payload.get("value")))
    try:
        v = float(payload)
    except (TypeError, ValueError):
        raise NodeError(f"{what}: expected seconds, got {payload!r}") from None
    if v < 0 or math.isnan(v):
        raise NodeError(f"{what}: seconds must be 0 or more")
    return v


class Stopwatch(Node):
    """Measures elapsed time between ``start`` and ``stop``, with ``lap`` splits. ``read``
    publishes the current values without changing anything, ``reset`` clears to zero (and
    keeps running if it was). ``start`` after ``stop`` continues accumulating. With
    ``clock = monotonic`` it measures wall seconds on the monotonic clock; with ``clock = event``
    it measures the timestamps of the incoming events, which is virtual time in a simulation."""
    identifier = "quanta.time.stopwatch"
    display_name = "Stopwatch"
    category = CAT
    auto = "once"  # runs at the start for autostart, then on events
    stateful = True
    deterministic = False
    run_in_thread = False
    event_inputs = {"start": EventInput(), "stop": EventInput(), "lap": EventInput(),
                    "reset": EventInput(), "read": EventInput("publish the current values")}
    outputs = {"elapsed": Output("core.float", description="seconds"),
               "lap": Output("core.float", description="the last lap"), "laps": Output("core.list"),
               "running": Output("core.bool")}
    event_outputs = {"lapped": EventOutput("payload: the lap in seconds"),
                     "stopped": EventOutput("payload: the elapsed seconds")}
    parameters = {"clock": Parameter("choice", default="monotonic", choices=("monotonic", "event")),
                  "autostart": Parameter("bool", default=False),
                  "max_laps": Parameter("int", default=1000, minimum=1, description="laps kept in the list")}

    def reset(self):
        self._acc = 0.0       # seconds accumulated before the current run segment
        self._since = None    # clock reading when the current segment started
        self._lap_from = 0.0  # elapsed at the last lap
        self._laps: list[float] = []

    def _now(self, ctx) -> float:
        if self.parameters["clock"] == "monotonic":
            return time.monotonic()
        if ctx.time is None:
            raise NodeError("clock = event: the activation has no timestamp")
        return float(ctx.time)

    def _elapsed(self, now: float) -> float:
        return self._acc + (now - self._since if self._since is not None else 0.0)

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else ("start" if self.parameters["autostart"] else "read")
        now = self._now(ctx) if (port != "read" or self._since is not None) else 0.0
        if port == "start":
            if self._since is None:
                self._since = now
        elif port == "stop":
            if self._since is not None:
                self._acc, self._since = self._elapsed(now), None
                ctx.fire("stopped", self._acc)
        elif port == "lap":
            el = self._elapsed(now)
            lap, self._lap_from = el - self._lap_from, el
            self._laps = (self._laps + [lap])[-self.parameters["max_laps"]:]
            ctx.fire("lapped", lap)
        elif port == "reset":
            self._acc, self._lap_from, self._laps = 0.0, 0.0, []
            if self._since is not None:
                self._since = now
        el = self._elapsed(now)
        return {"elapsed": el, "lap": self._laps[-1] if self._laps else 0.0, "laps": list(self._laps),
                "running": self._since is not None}


class Timer(Node):
    """Fires ``fired`` ``delay`` seconds after ``start`` (the payload may give another delay).
    ``repeat`` fires that many times, ``delay`` apart, without drift (0 = until cancelled).
    ``cancel`` stops it (firing ``cancelled``); ``start`` while running restarts the countdown
    (``if_running = restart``) or is ignored. ``autostart`` starts it when the run starts.
    Delays are measured on the monotonic clock and wait asynchronously."""
    identifier = "quanta.time.timer"
    display_name = "Timer"
    category = CAT
    auto = "once"
    streaming = True
    stateful = True
    deterministic = False
    run_in_thread = False
    event_inputs = {"start": EventInput("payload: optional delay in seconds"), "cancel": EventInput()}
    outputs = {"count": Output("core.int", description="firings since the last start"),
               "running": Output("core.bool")}
    event_outputs = {"fired": EventOutput("payload: the firing index"),
                     "cancelled": EventOutput("payload: firings before the cancel")}
    parameters = {"delay": Parameter("float", default=1.0, minimum=0.0, unit="s", runtime_mutable=True),
                  "repeat": Parameter("int", default=1, minimum=0, description="firings per start; 0 = until cancelled"),
                  "if_running": Parameter("choice", default="restart", choices=("restart", "ignore")),
                  "autostart": Parameter("bool", default=False)}

    def setup(self, ctx):
        self._stream = None
        self._fired = 0

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    def _running(self) -> bool:
        return self._stream is not None and self._stream.running

    def process(self, inputs, ctx):
        p = self.parameters
        port = ctx.event.port if ctx.event is not None else ("start" if p["autostart"] else "")
        if port == "cancel":
            if self._running():
                self._stream.cancel()
                ctx.fire("cancelled", self._fired)
            self._stream = None
            return {"count": self._fired, "running": False}
        if port != "start":
            return {"count": self._fired, "running": self._running()}
        if self._running():
            if p["if_running"] == "ignore":
                ctx.count("ignored_starts")
                return {"count": self._fired, "running": True}
            self._stream.cancel()
            ctx.count("restarts")
        delay = _seconds(ctx.event.payload if ctx.event is not None else None, p["delay"], "start")
        repeat = p["repeat"]
        self._fired = 0

        async def body(stream):
            t0 = time.monotonic()
            i = 0
            while not repeat or i < repeat:
                wait = t0 + (i + 1) * delay - time.monotonic()
                await asyncio.sleep(max(0.0, wait))
                self._fired = i + 1
                await stream.emit({"count": i + 1, "running": not repeat or i + 1 < repeat}, {"fired": i})
                i += 1
                if delay == 0 and not repeat:
                    await asyncio.sleep(0)  # never spin the loop

        self._stream = ctx.stream(body)
        return {"count": 0, "running": True}


_HMS = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}(?:\.\d+)?))?$")


class ScheduledEvent(Node):
    """Fires at wall-clock times: ``interval`` (every ``interval`` seconds; ``align`` puts the
    firings on multiples of the interval, e.g. on the minute), ``at`` (once at an ISO date and
    time) or ``daily`` (every day at ``at`` = HH:MM[:SS] in ``timezone``, following daylight
    saving changes). Firings late by more than ``tolerance`` (the computer slept, the clock
    jumped) are skipped and counted as ``missed`` unless ``late = fire``. A realtime source."""
    identifier = "quanta.time.schedule"
    display_name = "Scheduled Event"
    category = CAT
    time_domain = "realtime"
    deterministic = False
    run_in_thread = False
    outputs = {"index": Output("core.int"), "timestamp": Output("core.float", description="scheduled Unix time"),
               "iso": Output("core.string"), "late": Output("core.float", description="seconds after the scheduled time")}
    event_outputs = {"fired": EventOutput("payload: the firing index")}
    parameters = {"mode": Parameter("choice", default="interval", choices=("interval", "at", "daily")),
                  "interval": Parameter("float", default=60.0, minimum=0.001, unit="s"),
                  "align": Parameter("bool", default=True, description="interval: fire on multiples of the interval"),
                  "at": Parameter("string", default="", description="at: ISO date and time; daily: HH:MM[:SS]"),
                  "timezone": Parameter("string", default="local", description=TZ_HELP),
                  "count": Parameter("int", default=0, minimum=0, description="0 = unbounded (at: always 1)"),
                  "late": Parameter("choice", default="skip", choices=("skip", "fire")),
                  "tolerance": Parameter("float", default=1.0, minimum=0.0, unit="s")}

    def _first(self, now: float) -> float:
        p = self.parameters
        if p["mode"] == "interval":
            iv = p["interval"]
            return math.floor(now / iv) * iv + iv if p["align"] else now + iv
        if p["mode"] == "at":
            if not p["at"].strip():
                raise NodeError("mode at: set 'at' to an ISO date and time")
            return parse(p["at"], "iso", p["timezone"]).timestamp()
        return self._daily(now)

    def _daily(self, after: float) -> float:
        p = self.parameters
        m = _HMS.match(p["at"].strip())
        if not m:
            raise NodeError(f"mode daily: 'at' must be HH:MM or HH:MM:SS, got {p['at']!r}")
        h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3) or 0)
        if h > 23 or mi > 59 or s >= 60:
            raise NodeError(f"mode daily: invalid time {p['at']!r}")
        tz = tz_of(p["timezone"])
        day: date = to_datetime(after, p["timezone"]).date()
        for k in range(0, 3):
            d = datetime(day.year, day.month, day.day, h, mi, int(s), int(round((s % 1) * 1e6))) + timedelta(days=k)
            ts = (d.astimezone() if tz is None else d.replace(tzinfo=tz)).timestamp()
            if ts > after:
                return ts
        raise NodeError("mode daily: no next time found")  # pragma: no cover

    def _next(self, due: float) -> float:
        p = self.parameters
        return due + p["interval"] if p["mode"] == "interval" else self._daily(due)

    async def generate(self, ctx):
        p = self.parameters
        count = 1 if p["mode"] == "at" else p["count"]
        due, i = self._first(time.time()), 0
        while (not count or i < count) and not ctx.cancelled:
            while not ctx.cancelled:  # short sleeps follow wall-clock changes and cancellation
                left = due - time.time()
                if left <= 0:
                    break
                await asyncio.sleep(min(left, 0.5))
            if ctx.cancelled:
                return
            late = time.time() - due
            if late > p["tolerance"] and p["late"] == "skip":
                ctx.count("missed")
                if p["mode"] == "at":
                    return
                due = self._next(due)
                while due < time.time() - p["tolerance"]:  # skip every missed firing at once
                    ctx.count("missed")
                    due = self._next(due)
                continue
            await ctx.emit({"index": i, "timestamp": due, "iso": iso(to_datetime(due, p["timezone"])), "late": max(0.0, late)},
                           {"fired": i}, time=due, tick=i)
            i += 1
            due = self._next(due)


MEASURE_NODES = [Stopwatch, Timer, ScheduledEvent]
