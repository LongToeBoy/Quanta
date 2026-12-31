"""quanta.controls: widgets declared by Node.widget, typed emission, initial values, set/reset
events, validation, and driving controls during a live run."""
import asyncio
import time

import pytest

from conftest import wf
from nodekit import Harness

C = "quanta.controls."
ALL = ["button", "toggle", "checkbox", "slider", "knob", "number", "text", "dropdown", "radio"]


def test_controls_declare_widgets_and_typed_outputs(app):
    kinds = set()
    for n in ALL:
        d = app.nodes.get(C + n).describe()
        assert d["category"] == "Controls" and d["description"]
        w = d["widget"]
        kinds.add(w["kind"])
        assert any(e["name"] == w["event"] for e in d["event_inputs"])
        if "parameter" in w:
            assert next(p for p in d["parameters"] if p["name"] == w["parameter"])["runtime_mutable"]
    assert kinds == {"button", "toggle", "checkbox", "slider", "knob", "number", "text", "dropdown", "radio"}
    types = {n: {o["name"]: o["type"] for o in app.nodes.get(C + n).describe()["outputs"]} for n in ALL}
    assert types["toggle"] == {"value": "core.bool"} and types["slider"] == {"value": "core.float"}
    assert types["dropdown"] == {"value": "core.string", "index": "core.int"} and types["button"] == {"count": "core.int"}
    assert app.nodes.get("quanta.demo.add").describe()["widget"] is None


def test_initial_emission_set_change_and_reset(app):
    h = Harness(app, C + "slider", value=0.5, minimum=0, maximum=10, step=0.5)
    assert h({}) == {"value": 0.5}
    assert h(event="set", payload=3.3) == {"value": 3.5}
    assert h.take() == [("changed", 3.5)]
    assert h(event="set", payload=3.4) == {}  # same value after snapping: emit = change
    assert h(event="set", payload=99) == {"value": 10.0}  # clamped
    assert h(event="set", payload="x") == {} and h.counters["rejected"] == 1
    assert h(event="reset") == {"value": 0.5} and h.node.parameters["value"] == 0.5
    quiet = Harness(app, C + "toggle", emit_initial=False, emit="always")
    assert quiet({}) == {}
    assert quiet(event="set", payload="on") == {"value": True}
    assert quiet(event="set", payload=True) == {"value": True}


def test_number_text_selection_and_button(app):
    n = Harness(app, C + "number", minimum=0, maximum=5, integer=True)
    assert n(event="set", payload="2.6") == {"value": 3.0}
    assert n(event="set", payload=7) == {} and n.counters["rejected"] == 1
    t = Harness(app, C + "text", max_length=3)
    assert t(event="set", payload=12) == {"value": "12"}
    assert t(event="set", payload="long") == {}
    d = Harness(app, C + "radio", options=["low", "mid", "high"], value="mid")
    assert d({}) == {"value": "mid", "index": 1}
    assert d(event="set", payload=2) == {"value": "high", "index": 2}
    assert d(event="set", payload="other") == {}
    bad = Harness(app, C + "dropdown", options="x, y", value="zzz")
    assert bad({}) == {"value": "x", "index": 0}
    b = Harness(app, C + "button")
    assert b(event="press") == {"count": 1} and b(event="press", payload="go") == {"count": 2}
    assert b.take() == [("pressed", 1), ("pressed", "go")]


def test_controls_drive_a_live_run(app):
    from quanta.sdk import Input, Node

    seen = []

    class Sink(Node):
        identifier = "tests.ctl_sink"
        display_name = "Sink"
        category = "Test"
        run_in_thread = False
        inputs = {"value": Input("core.float")}

        def process(self, inputs, ctx):
            seen.append(inputs["value"])

    app.nodes.register(Sink, owner="tests")
    events = []
    app.engine.listeners.append(lambda e: events.append(e) if e["type"] == "node_display" else None)
    w = wf([("s", C + "slider", {"value": 0.25}), ("k", "tests.ctl_sink", {})], [("s.value", "k.value")],
           settings={"timing": {"mode": "realtime"}})

    async def until(n):
        end = time.monotonic() + 5
        while len(seen) < n:
            assert time.monotonic() < end, seen
            await asyncio.sleep(0.005)

    async def scenario():
        run = app.prepare(w, until="cancelled")
        task = asyncio.create_task(run.execute())
        await until(1)
        run.send_event("s", "set", 0.75)
        await until(2)
        run.cancel()
        res = await task
        await run.close()
        return res
    res = asyncio.run(scenario())
    assert seen == [0.25, 0.75]
    assert [e["data"]["value"] for e in events if e["node"] == "s"] == [0.25, 0.75]
    assert res.displays["s"] == {"kind": "control", "data": {"value": 0.75}}
