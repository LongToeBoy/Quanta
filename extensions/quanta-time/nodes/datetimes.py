"""Wall-clock and monotonic time, date and time components, formatting and parsing.

Time zones: ``UTC``, ``local`` (the machine's zone), fixed offsets (``+02:00``, ``-0530``,
``UTC+2``) and IANA names (``Europe/Berlin``). IANA names need the operating system's zone
database or the ``tzdata`` package; on Windows without ``tzdata`` they fail with a clear error."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone, tzinfo

from quanta.sdk import Input, Node, NodeError, Output, Parameter

CAT = "Time"
_OFFSET = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)
TZ_HELP = "UTC, local, an offset such as +02:00, or an IANA name such as Europe/Berlin"


def tz_of(name: str | None) -> tzinfo | None:
    """The tzinfo for ``name``; None means the machine's local zone."""
    s = (name or "").strip()
    if s.lower() in ("", "local"):
        return None
    if s.upper() in ("UTC", "Z", "GMT"):
        return timezone.utc
    m = _OFFSET.match(s)
    if m:
        h, mins = int(m.group(2)), int(m.group(3) or 0)
        if h > 23 or mins > 59:
            raise NodeError(f"invalid UTC offset {s!r}")
        sign = -1 if m.group(1) == "-" else 1
        return timezone(sign * timedelta(hours=h, minutes=mins))
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    except ImportError:  # pragma: no cover - Python < 3.9
        raise NodeError(f"time zone {s!r}: named zones need Python's zoneinfo module") from None
    try:
        return ZoneInfo(s)
    except (ZoneInfoNotFoundError, ValueError):
        raise NodeError(f"unknown time zone {s!r}; use {TZ_HELP}. On Windows, named zones need the "
                        "tzdata package (pip install tzdata)") from None


def to_datetime(ts: float, zone: str | None) -> datetime:
    try:
        d = datetime.fromtimestamp(float(ts), timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise NodeError(f"timestamp {ts!r} is out of range: {exc}") from None
    tz = tz_of(zone)
    return d.astimezone() if tz is None else d.astimezone(tz)


def iso(d: datetime, timespec: str = "auto") -> str:
    s = d.isoformat(timespec=timespec)
    return s[:-6] + "Z" if s.endswith("+00:00") and d.utcoffset() == timedelta(0) and d.tzinfo is timezone.utc else s


def components(d: datetime) -> dict:
    off = d.utcoffset()
    return {"year": d.year, "month": d.month, "day": d.day, "hour": d.hour, "minute": d.minute,
            "second": d.second + d.microsecond / 1e6, "microsecond": d.microsecond,
            "weekday": d.weekday(), "yearday": d.timetuple().tm_yday, "week": d.isocalendar()[1],
            "utc_offset": off.total_seconds() if off is not None else 0.0, "zone": d.tzname() or "",
            "timestamp": d.timestamp(), "iso": iso(d)}


def _ts(value, what: str = "timestamp") -> float:
    if isinstance(value, bool) or value is None:
        raise NodeError(f"{what}: expected a Unix timestamp in seconds, got {value!r}")
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError):
        raise NodeError(f"{what}: expected a Unix timestamp in seconds, got {value!r}") from None


def _zone_param(default: str = "UTC") -> Parameter:
    return Parameter("string", default=default, description=TZ_HELP)


class CurrentTimestamp(Node):
    """The current wall-clock time (Unix seconds, UTC based) on each activation: at the start of
    the run, on ``@exec``, or whenever ``trigger`` receives a value. ``source = activation`` uses
    the timestamp of the value or event that caused the activation instead, which is virtual
    time in a simulation and the original time in a replay."""
    identifier = "quanta.time.now"
    display_name = "Current Timestamp"
    category = CAT
    deterministic = False
    run_in_thread = False
    inputs = {"trigger": Input("core.any", "any value: take a new timestamp", optional=True)}
    outputs = {"timestamp": Output("core.float", description="Unix seconds"),
               "iso": Output("core.string"), "ms": Output("core.int", description="Unix milliseconds")}
    parameters = {"source": Parameter("choice", default="wall", choices=("wall", "activation")),
                  "timezone": _zone_param()}

    def process(self, inputs, ctx):
        t = time.time()
        if self.parameters["source"] == "activation" and ctx.time is not None:
            t = float(ctx.time)
        return {"timestamp": t, "iso": iso(to_datetime(t, self.parameters["timezone"])), "ms": int(round(t * 1000))}


class MonotonicTime(Node):
    """Monotonic clock readings for measuring durations: ``seconds`` never jumps when the wall
    clock is adjusted (it has no meaning across reboots), ``perf`` is the highest-resolution
    counter, ``elapsed`` counts from this node's first activation in the run."""
    identifier = "quanta.time.monotonic"
    display_name = "Monotonic Time"
    category = CAT
    deterministic = False
    stateful = True
    run_in_thread = False
    inputs = {"trigger": Input("core.any", "any value: take a new reading", optional=True)}
    outputs = {"seconds": Output("core.float"), "perf": Output("core.float"),
               "ns": Output("core.int", description="monotonic nanoseconds"),
               "elapsed": Output("core.float", description="seconds since the first activation")}

    def reset(self):
        self._t0 = None

    def process(self, inputs, ctx):
        ns = time.monotonic_ns()
        if self._t0 is None:
            self._t0 = ns
        return {"seconds": ns / 1e9, "perf": time.perf_counter(), "ns": ns, "elapsed": (ns - self._t0) / 1e9}


class DateTime(Node):
    """Calendar components of a timestamp in a time zone (year, month, day, hour, minute,
    second with fraction, weekday 0 = Monday, day of year, ISO week, UTC offset), or, with
    ``components`` connected, the timestamp of the given components (missing ones default to
    the start of the period: month 1, day 1, 00:00:00). Without either input: now."""
    identifier = "quanta.time.datetime"
    display_name = "DateTime"
    category = CAT
    deterministic = False  # only when it reads the current time; with an input it is pure
    run_in_thread = False
    inputs = {"timestamp": Input("core.number", "Unix seconds", optional=True),
              "components": Input("core.dict", "year, month, day, hour, minute, second", optional=True)}
    outputs = {"timestamp": Output("core.float"), "iso": Output("core.string"),
               "components": Output("core.dict"), "year": Output("core.int"), "month": Output("core.int"),
               "day": Output("core.int"), "hour": Output("core.int"), "minute": Output("core.int"),
               "second": Output("core.float"), "weekday": Output("core.int", description="0 = Monday")}
    parameters = {"timezone": _zone_param()}

    def process(self, inputs, ctx):
        zone = self.parameters["timezone"]
        comp = inputs.get("components")
        if comp is not None:
            d = self._build(comp, zone)
        else:
            ts = inputs.get("timestamp")
            d = to_datetime(time.time() if ts is None else _ts(ts), zone)
        c = components(d)
        return {"timestamp": c["timestamp"], "iso": c["iso"], "components": c,
                **{k: c[k] for k in ("year", "month", "day", "hour", "minute", "second", "weekday")}}

    @staticmethod
    def _build(comp: dict, zone: str) -> datetime:
        if not isinstance(comp, dict) or "year" not in comp:
            raise NodeError("components: expected a dictionary with at least 'year'")
        try:
            sec = float(comp.get("second", 0))
            whole = int(sec)
            micro = int(comp.get("microsecond", round((sec - whole) * 1e6)))
            d = datetime(int(comp["year"]), int(comp.get("month", 1)), int(comp.get("day", 1)),
                         int(comp.get("hour", 0)), int(comp.get("minute", 0)), whole, min(micro, 999999))
        except (TypeError, ValueError) as exc:
            raise NodeError(f"components: {exc}") from None
        tz = tz_of(comp.get("timezone", zone))
        return d.astimezone() if tz is None else d.replace(tzinfo=tz)


class DateTimeFormat(Node):
    """Formats a timestamp as text: ``iso`` (ISO 8601, ``Z`` for UTC), ``unix`` (seconds),
    ``unix_ms`` or a strftime pattern such as ``%Y-%m-%d %H:%M:%S`` in ``timezone``."""
    identifier = "quanta.time.format"
    display_name = "DateTime Format"
    category = CAT
    run_in_thread = False
    inputs = {"timestamp": Input("core.number", "Unix seconds")}
    outputs = {"text": Output("core.string")}
    parameters = {"format": Parameter("string", default="iso", description="iso, unix, unix_ms or a strftime pattern"),
                  "timezone": _zone_param(),
                  "timespec": Parameter("choice", default="auto",
                                        choices=("auto", "seconds", "milliseconds", "microseconds"))}

    def process(self, inputs, ctx):
        ts, p = _ts(inputs["timestamp"]), self.parameters
        fmt = p["format"].strip()
        if fmt == "unix":
            return {"text": repr(ts)}
        if fmt == "unix_ms":
            return {"text": str(int(round(ts * 1000)))}
        d = to_datetime(ts, p["timezone"])
        if fmt in ("", "iso"):
            return {"text": iso(d, p["timespec"])}
        try:
            return {"text": d.strftime(fmt)}
        except ValueError as exc:
            raise NodeError(f"format {fmt!r}: {exc}") from None


class DateTimeParse(Node):
    """Parses text into a Unix timestamp: ``iso`` (ISO 8601, with ``Z`` or an offset),
    ``unix``, ``unix_ms`` or a strptime pattern. Text without an offset is read in
    ``timezone``. Invalid text fails the node, or with ``on_error = invalid`` sets ``valid``
    to false and ``timestamp`` to null."""
    identifier = "quanta.time.parse"
    display_name = "DateTime Parse"
    category = CAT
    run_in_thread = False
    inputs = {"text": Input("core.string")}
    outputs = {"timestamp": Output("core.float"), "iso": Output("core.string"), "valid": Output("core.bool"),
               "components": Output("core.dict")}
    parameters = {"format": Parameter("string", default="iso", description="iso, unix, unix_ms or a strptime pattern"),
                  "timezone": _zone_param(),
                  "on_error": Parameter("choice", default="error", choices=("error", "invalid"))}

    def process(self, inputs, ctx):
        p = self.parameters
        try:
            d = parse(inputs["text"], p["format"], p["timezone"])
        except NodeError:
            if p["on_error"] == "error":
                raise
            ctx.count("invalid")
            return {"timestamp": None, "iso": None, "valid": False, "components": None}
        c = components(d)
        return {"timestamp": c["timestamp"], "iso": c["iso"], "valid": True, "components": c}


def parse(text, fmt: str = "iso", zone: str = "UTC") -> datetime:
    if not isinstance(text, str):
        raise NodeError(f"expected text, got {type(text).__name__}")
    s, fmt = text.strip(), (fmt or "iso").strip()
    try:
        if fmt in ("unix", "unix_ms"):
            v = float(s) / (1000.0 if fmt == "unix_ms" else 1.0)
            return datetime.fromtimestamp(v, timezone.utc)
        if fmt == "iso":
            d = datetime.fromisoformat(s[:-1] + "+00:00" if s[-1:] in ("Z", "z") else s)
        else:
            d = datetime.strptime(s, fmt)
    except (ValueError, OverflowError, OSError, IndexError) as exc:
        raise NodeError(f"cannot parse {text!r} as {fmt}: {exc}") from None
    if d.tzinfo is None:
        tz = tz_of(zone)
        d = d.astimezone() if tz is None else d.replace(tzinfo=tz)
    return d


DATETIME_NODES = [CurrentTimestamp, MonotonicTime, DateTime, DateTimeFormat, DateTimeParse]
