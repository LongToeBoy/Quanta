"""quanta.time and the controllable quanta.timing clocks: deterministic virtual time with
pause, resume, step, advance, reset and rate; completion-driven stepping; accelerated realtime
ticks with acknowledgement; timestamps, components, formatting and parsing with time zones;
stopwatch, timer and scheduled events."""
import asyncio
import time
from datetime import datetime, timezone

import pytest

from conftest import wf
from nodekit import Harness, call

T = "quanta.time."
C = "quanta.timing."


def _sink(app, seen: list):
    from quanta.sdk import Input, Node, Output

    class TimeSink(Node):
        identifier = "tests.time_sink"
        display_name = "Time sink"
        category = "Test"
        run_in_thread = False
        inputs = {"value": Input("core.any")}
        outputs = {"n": Output("core.int")}

        def process(self, inputs, ctx):
            seen.append((inputs["value"], ctx.time))
            return {"n": len(seen)}

    class SlowStep(Node):
        identifier = "tests.slow_step"
        display_name = "Slow step"
        category = "Test"
        run_in_thread = False
        inputs = {"value": Input("core.any")}
        outputs = {"value": Output("core.any")}

        async def process(self, inputs, ctx):
            await asyncio.sleep(0.01)
            seen.append((inputs["value"], ctx.time))
            return {"value": inputs["value"]}

    app.nodes.register(TimeSink, owner="tests")
    app.nodes.register(SlowStep, owner="tests")


async def _until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("timeout")
        await asyncio.sleep(0.005)


def test_virtual_clock_defaults_are_unchanged(app):
    seen = []
    _sink(app, seen)
    w = wf([("c", C + "virtual_clock", {}), ("s", "tests.time_sink", {})], [("c.time", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed" and res.mode == "deterministic", res
    assert [v for v, _ in seen] == [float(i) for i in range(10)] and [t for _, t in seen] == [v for v, _ in seen]


def test_step_clock_advances_on_completion(app):
    """Each tick passes an async node; its @done steps the clock: no tick overtakes the work."""
    seen = []
    _sink(app, seen)
    w = wf([("c", C + "step_clock", {"count": 5, "interval": 0.5}), ("d", "tests.slow_step", {})],
           [("c.index", "d.value"), ("d.@done", "c.step")])
    assert app.validate(w).ok, app.validate(w).issues
    res = app.run_sync(w)
    assert res.status == "completed", res
    assert seen == [(i, i * 0.5) for i in range(5)]


def test_virtual_clock_controls(app):
    seen = []
    _sink(app, seen)
    w = wf([("c", C + "virtual_clock", {"count": 0, "interval": 1.0, "autostart": False}),
            ("s", "tests.time_sink", {})], [("c.time", "s.value")])

    async def scenario():
        run = app.prepare(w, until="cancelled")
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.05)
        assert seen == []  # not started: virtual time stands still
        run.send_event("c", "step")
        await _until(lambda: len(seen) == 1)
        run.send_event("c", "step")
        await _until(lambda: len(seen) == 2)
        run.send_event("c", "advance", 5)          # next tick 5 virtual seconds after the last
        await _until(lambda: len(seen) == 3)
        run.send_event("c", "advance_to", 100.0)
        await _until(lambda: len(seen) == 4)
        run.send_event("c", "set_rate", 50.0)      # 50 virtual s per wall s: 20 ms per tick
        run.send_event("c", "resume")
        await _until(lambda: len(seen) >= 7)
        run.send_event("c", "pause")
        await asyncio.sleep(0.1)
        n = len(seen)
        await asyncio.sleep(0.1)
        assert len(seen) == n  # paused
        run.send_event("c", "reset")
        run.send_event("c", "step")
        await _until(lambda: len(seen) == n + 1)
        run.cancel()
        res = await task
        await run.close()
        return res, n

    res, n = asyncio.run(scenario())
    times = [v for v, _ in seen]
    assert times[:4] == [0.0, 1.0, 6.0, 100.0]
    assert times[4:n] == [101.0 + i for i in range(n - 4)]
    assert times[n] == 0.0  # after reset


def test_virtual_clock_rate_paces_and_rejects_bad_controls(app):
    w = wf([("c", C + "virtual_clock", {"count": 4, "interval": 1.0, "rate": 40.0})], [])
    t0 = time.monotonic()
    assert app.run_sync(w).status == "completed"
    assert time.monotonic() - t0 >= 3 / 40 * 0.8
    h = Harness(app, C + "virtual_clock")
    with pytest.raises(Exception, match="backwards"):
        h(event="advance", payload=-1)
    with pytest.raises(Exception, match="expected a number"):
        h(event="set_rate", payload="fast")


def test_accelerated_clock_speed_and_ack(app):
    seen = []
    _sink(app, seen)
    w = wf([("c", C + "accelerated_clock", {"count": 5, "interval": 1.0, "speed": 100.0}),
            ("s", "tests.time_sink", {})], [("c.time", "s.value")])
    t0 = time.monotonic()
    res = app.run_sync(w)
    assert res.status == "completed" and res.mode == "realtime"
    assert [v for v, _ in seen] == [0.0, 1.0, 2.0, 3.0, 4.0] and time.monotonic() - t0 >= 0.03
    seen.clear()
    w = wf([("c", C + "accelerated_clock", {"count": 6, "speed": 1e5, "sync": "ack", "ack_timeout": 2.0}),
            ("d", "tests.slow_step", {})], [("c.index", "d.value"), ("d.@done", "c.ack")])
    res = app.run_sync(w)
    assert res.status == "completed" and [v for v, _ in seen] == list(range(6))
    assert res.nodes["c"].counters.get("ack_timeouts", 0) == 0


def test_timestamps_and_monotonic(app):
    out = call(app, T + "now", timezone="+02:00")
    assert abs(out["timestamp"] - time.time()) < 2 and out["iso"].endswith("+02:00")
    h = Harness(app, T + "now", source="activation")
    assert h({}, time=1234.5)["timestamp"] == 1234.5  # virtual or replayed time
    m = Harness(app, T + "monotonic")
    a = m({})
    b = m({})
    assert b["ns"] >= a["ns"] and a["elapsed"] == 0.0 and b["elapsed"] >= 0.0


def test_datetime_components_format_and_parse(app):
    ts = datetime(2024, 3, 9, 13, 45, 30, 250000, tzinfo=timezone.utc).timestamp()
    c = call(app, T + "datetime", {"timestamp": ts}, timezone="UTC")
    assert (c["year"], c["month"], c["day"], c["hour"], c["minute"], c["second"], c["weekday"]) == \
        (2024, 3, 9, 13, 45, 30.25, 5)
    assert c["iso"] == "2024-03-09T13:45:30.250000Z" and c["components"]["yearday"] == 69
    c = call(app, T + "datetime", {"timestamp": ts}, timezone="-05:30")
    assert c["hour"] == 8 and c["minute"] == 15 and c["components"]["utc_offset"] == -19800
    back = call(app, T + "datetime", {"components": {"year": 2024, "month": 3, "day": 9, "hour": 13, "minute": 45,
                                                       "second": 30.25}}, timezone="UTC")
    assert back["timestamp"] == ts
    assert call(app, T + "format", {"timestamp": ts}, format="%Y/%m/%d %H:%M", timezone="UTC+1")["text"] == "2024/03/09 14:45"
    assert call(app, T + "format", {"timestamp": ts}, timespec="seconds")["text"] == "2024-03-09T13:45:30Z"
    assert call(app, T + "format", {"timestamp": ts}, format="unix_ms")["text"] == str(int(ts * 1000))
    for text, fmt, zone in (("2024-03-09T13:45:30.25Z", "iso", "UTC"), ("2024-03-09T15:45:30.25+02:00", "iso", "UTC"),
                            ("2024-03-09 14:45:30.25", "iso", "+01:00"), ("09.03.2024 13:45:30.250000", "%d.%m.%Y %H:%M:%S.%f", "UTC"),
                            (str(ts), "unix", "UTC"), (str(int(ts * 1000)), "unix_ms", "UTC")):
        out = call(app, T + "parse", {"text": text}, format=fmt, timezone=zone)
        assert out["valid"] and abs(out["timestamp"] - ts) < 1e-3, (text, out)
    with pytest.raises(Exception, match="cannot parse"):
        call(app, T + "parse", {"text": "yesterday"})
    h = Harness(app, T + "parse", on_error="invalid")
    assert h({"text": "yesterday"})["valid"] is False and h.counters["invalid"] == 1
    with pytest.raises(Exception, match="time zone"):
        call(app, T + "format", {"timestamp": ts}, timezone="Not/AZone")


def test_named_zone_or_clear_error(app):
    try:
        out = call(app, T + "datetime", {"timestamp": 1719835200.0}, timezone="Europe/Berlin")  # 2024-07-01 12:00Z
    except Exception as exc:
        assert "tzdata" in str(exc)
    else:
        assert out["hour"] == 14  # summer time


def test_stopwatch_in_virtual_time(app):
    h = Harness(app, T + "stopwatch", clock="event")
    ctl = lambda port, t: h(event=port, time=t)
    assert ctl("start", 10.0)["running"] is True
    assert ctl("lap", 12.5)["lap"] == 2.5 and ("lapped", 2.5) in h.fired
    out = ctl("stop", 15.0)
    assert out["elapsed"] == 5.0 and out["laps"] == [2.5] and not out["running"] and ("stopped", 5.0) in h.fired
    assert ctl("read", 99.0)["elapsed"] == 5.0  # stopped: no time passes
    ctl("start", 20.0)
    assert ctl("stop", 21.0)["elapsed"] == 6.0  # accumulates
    assert ctl("reset", 22.0)["elapsed"] == 0.0
    m = Harness(app, T + "stopwatch", autostart=True)
    m({}, cause="start")
    time.sleep(0.02)
    assert m(event="read")["elapsed"] >= 0.015


def test_timer_fires_repeats_and_cancels(app):
    seen = []
    _sink(app, seen)
    w = wf([("t", T + "timer", {"delay": 0.03, "repeat": 3, "autostart": True}), ("s", "tests.time_sink", {})],
           [("t.count", "s.value")])
    t0 = time.monotonic()
    res = app.run_sync(w)
    assert res.status == "completed", res
    assert [v for v, _ in seen if v] == [1, 2, 3] and time.monotonic() - t0 >= 0.08
    seen.clear()
    w = wf([("t", T + "timer", {"delay": 10.0, "repeat": 1}), ("s", "tests.time_sink", {})], [("t.count", "s.value")])

    async def scenario():
        run = app.prepare(w, until="cancelled")
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.05)
        run.send_event("t", "start", 0.05)  # payload overrides the delay
        await asyncio.sleep(0.01)
        run.send_event("t", "start", 0.05)  # restart
        await _until(lambda: 1 in [v for v, _ in seen])
        run.send_event("t", "start")        # 10 s ...
        await asyncio.sleep(0.02)
        run.send_event("t", "cancel")       # ... cancelled
        await asyncio.sleep(0.05)
        run.cancel()
        res = await task
        await run.close()
        return res

    res = asyncio.run(scenario())
    assert res.nodes["t"].counters.get("restarts") == 1
    assert [v for v, _ in seen].count(1) == 1


def test_scheduled_event(app):
    seen = []
    _sink(app, seen)
    w = wf([("e", T + "schedule", {"mode": "interval", "interval": 0.05, "count": 2, "timezone": "UTC"}),
            ("s", "tests.time_sink", {})], [("e.timestamp", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed" and len(seen) == 2
    for ts, t in seen:
        assert abs(ts / 0.05 - round(ts / 0.05)) < 1e-3 and t == ts  # aligned; the event carries the scheduled time
    seen.clear()
    past = datetime.fromtimestamp(time.time() - 3600, timezone.utc).isoformat()
    w = wf([("e", T + "schedule", {"mode": "at", "at": past}), ("s", "tests.time_sink", {})], [("e.index", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed" and seen == [] and res.nodes["e"].counters["missed"] == 1
    h = Harness(app, T + "schedule", mode="daily", at="06:30", timezone="+01:00")
    noon = datetime(2024, 5, 1, 12, 0, tzinfo=timezone.utc).timestamp()
    assert h.node._daily(noon) == datetime(2024, 5, 2, 5, 30, tzinfo=timezone.utc).timestamp()
    with pytest.raises(Exception, match="HH:MM"):
        Harness(app, T + "schedule", mode="daily", at="noon").node._daily(noon)


def test_waiting_source_does_not_block_other_sources(app):
    """Deterministic merge: a paused Virtual Clock waits (SourceContext.wait_for) without
    holding back another virtual source; the run ends quiescent once only waiting sources remain."""
    seen = []
    _sink(app, seen)
    w = wf([("paused", C + "virtual_clock", {"count": 0, "autostart": False}),
            ("c", C + "virtual_clock", {"count": 4}), ("s", "tests.time_sink", {})], [("c.index", "s.value")])
    res = app.run_sync(w)
    assert res.status == "completed" and res.mode == "deterministic", res
    assert [v for v, _ in seen] == [0, 1, 2, 3]
    seen.clear()
    w = wf([("c", C + "step_clock", {"count": 0}), ("s", "tests.time_sink", {})], [("c.index", "s.value")])
    res = app.run_sync(w)  # first tick, then nothing can step it: quiescent instead of hanging
    assert res.status == "completed" and [v for v, _ in seen] == [0]
