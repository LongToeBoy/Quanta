"""quanta.logic: boolean logic, comparison, data selection and event routing/synchronization."""
from __future__ import annotations

import pytest

from quanta.sdk import NodeError

from conftest import wf
from nodekit import Harness, call

L = "quanta.logic."


def test_registered(app):
    ids = [e.cls.identifier for e in app.nodes.all() if e.owner == "quanta.logic"]
    assert len(ids) >= 20 and all(app.nodes.get(i).describe()["description"] for i in ids)


def test_boolean_and_compare(app):
    assert call(app, L + "and", {"a": True, "b": False}) == {"result": False}
    assert call(app, L + "or", {"a": True, "b": False}) == {"result": True}
    assert call(app, L + "xor", {"a": True, "b": True}) == {"result": False}
    assert call(app, L + "not", {"value": False}) == {"result": True}
    with pytest.raises(NodeError):
        call(app, L + "and", {"a": 1, "b": True})  # no truthiness: a bool is required
    assert call(app, L + "equal", {"a": 0.1 + 0.2, "b": 0.3}) == {"result": False}
    assert call(app, L + "equal", {"a": 0.1 + 0.2, "b": 0.3}, tolerance=1e-9) == {"result": True}
    assert call(app, L + "not_equal", {"a": "x", "b": "y"}) == {"result": True}
    assert call(app, L + "equal", {"a": [1, 2], "b": [1, 2]}) == {"result": True}
    assert call(app, L + "greater", {"a": 2, "b": 1.5}) == {"result": True}
    assert call(app, L + "less_equal", {"a": "a", "b": "b"}) == {"result": True}
    with pytest.raises(NodeError):
        call(app, L + "less", {"a": 1, "b": "2"})


def test_select_switch_mux_demux(app):
    assert call(app, L + "select", {"condition": True, "if_true": 1, "if_false": 2}) == {"value": 1}
    assert call(app, L + "switch", {"value": 5, "condition": False}) == {"false": 5}
    assert call(app, L + "switch", {"value": 5}) == {"true": 5}
    assert call(app, L + "mux", {"in0": "a", "in1": "b", "index": 1}) == {"value": "b"}
    assert call(app, L + "mux", {"in0": "a", "in1": "b"}, index=0) == {"value": "a"}
    assert call(app, L + "demux", {"value": 9, "index": 1}) == {"out1": 9}
    for bad in (2, -1, True, 1.0):
        with pytest.raises(NodeError):
            call(app, L + "mux", {"in0": "a", "in1": "b", "index": bad})
    with pytest.raises(NodeError):
        call(app, L + "demux", {"value": 9, "index": 5})


def test_switch_runs_only_the_chosen_branch(app):
    w = wf([("v", "constant", {"value": 1.0}), ("c", L + "bool_constant", {"value": False}), ("s", L + "switch"),
            ("t", "display"), ("f", "display")],
           [("v.value", "s.value"), ("c.value", "s.condition"), ("s.true", "t.value"), ("s.false", "f.value")])
    res = app.run_sync(w)
    assert res.status == "completed"
    assert res.nodes["f"].executions == 1 and res.nodes["t"].executions == 0


def test_gate_and_router(app):
    g = Harness(app, L + "gate")
    g({}, event="in", payload=1)
    g({"open": False}, event="in", payload=2)
    assert g.take() == [("out", 1)] and g.counters == {"blocked": 1}
    r = Harness(app, L + "router")
    r({"route": 1}, event="in", payload="x")
    r({"route": 7}, event="in", payload="y")
    assert r.take() == [("out1", "x")] and r.counters == {"unrouted": 1}


def test_event_and_is_a_barrier(app):
    b = Harness(app, L + "event_and")
    b(event="a", payload=1, tick=3, domain="clk")
    b(event="a", payload=2, tick=3, domain="clk")  # replaces, counted
    assert b.take() == []
    b(event="b", payload=3, tick=3, domain="clk")
    assert b.take() == [("out", {"a": 2, "b": 3})] and b.counters == {"extra": 1}
    assert b.fired_kw[-1]["tick"] == 3 and b.fired_kw[-1]["domain"] == "clk"
    b(event="b", payload=4, tick=4)
    b(event="a", payload=5, tick=5)
    assert b.take() == [("out", {"a": 5, "b": 4})] and b.fired_kw[-1]["tick"] is None


def test_event_or_counter_debounce(app):
    o = Harness(app, L + "event_or")
    assert o(event="b", payload=1) == {"source": "b"} and o.take() == [("out", 1)]
    c = Harness(app, L + "event_counter", limit=2)
    assert [c(event="in")["count"] for _ in range(3)] == [1, 2, 3]
    assert c.take() == [("limit", 2)]
    assert c(event="reset") == {"count": 0}
    d = Harness(app, L + "debounce", interval=1.0)
    for t in (0.0, 0.5, 1.2, 3.0):
        d(event="in", payload=t, event_time=t)
    assert d.take() == [("out", 0.0), ("out", 3.0)]  # 1.2 is within 1 s of 0.5 (leading)
    d = Harness(app, L + "debounce", interval=1.0, mode="throttle")
    for t in (0.0, 0.5, 1.2, 1.9, 2.3):
        d(event="in", payload=t, event_time=t)
    assert d.take() == [("out", 0.0), ("out", 1.2), ("out", 2.3)] and d.counters == {"suppressed": 2}


def test_dynamic_ports_validate(app):
    w = wf([("m", L + "mux", {}, {"interface": [
        {"id": "index", "name": "index", "kind": "data", "direction": "in", "type": "core.int", "optional": True},
        {"id": "x", "name": "x", "kind": "data", "direction": "in", "type": "$T"},
        {"id": "y", "name": "y", "kind": "data", "direction": "in", "type": "$T"},
        {"id": "z", "name": "z", "kind": "data", "direction": "in", "type": "$T"}]}),
        ("i", "quanta.math.int_constant"), ("j", "quanta.math.int_constant", {"value": 2})],
        [("i.value", "m.x"), ("j.value", "m.y"), ("j.value", "m.z"), ("j.value", "m.index")])
    rep = app.validate(w)
    assert rep.ok, rep.to_dict()
    assert rep.port_types["m"]["out:value"] == "core.int"
    res = app.run_sync(w)
    assert res.outputs["m"]["value"] == 2
