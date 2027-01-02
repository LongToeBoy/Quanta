"""quanta.state: memory, buffers with explicit policies, and change detectors."""
from __future__ import annotations

import pytest

from quanta.sdk import NodeError

from conftest import wf
from nodekit import Harness

S = "quanta.state."


def test_registered(app):
    ids = [e.cls.identifier for e in app.nodes.all() if e.owner == "quanta.state"]
    assert len(ids) >= 14 and all(app.nodes.get(i).describe()["description"] for i in ids)


def test_register(app):
    r = Harness(app, S + "register")
    assert r({"value": 1}) is None  # nothing stored yet; input changes alone do not write
    assert r({"value": 2}, event="write") == {"value": 2}
    assert r({"value": 3}, event="read") == {"value": 2}
    assert r({}, event="clear") is None
    r({}, event="write")
    assert r.counters == {"empty_write": 1}
    r = Harness(app, S + "register", initial={"mode": "idle"})
    assert r(cause="exec") == {"value": {"mode": "idle"}}


def test_previous_delay_counter_accumulator(app):
    p = Harness(app, S + "previous")
    assert p({"value": 1}) is None and p({"value": 2}) == {"value": 1}
    d = Harness(app, S + "delay", initial=[0])
    assert d({}, cause="exec") == {"value": [0]} and d({"value": 5}, cause="exec") == {"value": 5}
    c = Harness(app, S + "counter", start=10, step=5)
    assert [c(cause="exec")["count"] for _ in range(3)] == [10, 15, 20]
    assert c(event="reset") == {"count": 10}
    a = Harness(app, S + "accumulator")
    assert [a({"value": v})["total"] for v in (1, 2, 3)] == [1, 3, 6] and type(a({"value": 0})["total"]) is int
    assert a(event="reset") == {"total": 0}
    with pytest.raises(NodeError):
        a({"value": "1"})
    with pytest.raises(NodeError):
        Harness(app, S + "accumulator", initial="x")


def test_instances_are_independent(app):
    a, b = Harness(app, S + "fifo"), Harness(app, S + "fifo")
    a({"value": 1})
    assert b(event="pop") == {"size": 0} and a(event="pop") == {"value": 1, "size": 0}


@pytest.mark.parametrize("kind,first", [("fifo", "a"), ("lifo", "c")])
def test_queue_and_stack_order(app, kind, first):
    q = Harness(app, S + kind)
    for v in "abc":
        q({"value": v})
    assert q(event="pop")["value"] == first
    assert q(event="clear") == {"size": 0} and q.counters == {"cleared": 2}


@pytest.mark.parametrize("kind", ["fifo", "lifo"])
def test_overflow_policies(app, kind):
    q = Harness(app, S + kind, capacity=2)  # drop_oldest
    for v in (1, 2, 3):
        q({"value": v})
    assert q.take() == [("overflow", 1)] and q.counters == {"dropped": 1}
    assert sorted([q(event="pop")["value"], q(event="pop")["value"]]) == [2, 3]
    q = Harness(app, S + kind, capacity=2, overflow="drop_newest")
    for v in (1, 2, 3):
        q({"value": v})
    assert q.take() == [("overflow", 3)]
    assert sorted([q(event="pop")["value"], q(event="pop")["value"]]) == [1, 2]
    q = Harness(app, S + kind, capacity=1, overflow="error")
    q({"value": 1})
    with pytest.raises(NodeError, match="full"):
        q({"value": 2})


def test_underflow_policies(app):
    q = Harness(app, S + "fifo")
    assert q(event="pop") == {"size": 0} and q.take() == [("empty", None)] and q.counters == {"underflow": 1}
    q = Harness(app, S + "fifo", underflow="error")
    with pytest.raises(NodeError, match="empty"):
        q(event="pop")


def test_rolling_buffer(app):
    b = Harness(app, S + "rolling_buffer", capacity=3)
    outs = [b({"value": v}) for v in range(5)]
    assert outs[-1] == {"window": [2, 3, 4], "size": 3, "full": True} and b.counters == {"overwritten": 2}
    published = outs[-1]["window"]
    b({"value": 9})
    assert published == [2, 3, 4]  # a published window never changes afterwards
    b = Harness(app, S + "rolling_buffer", capacity=2, emit="when_full")
    assert "window" not in b({"value": 1}) and b({"value": 2})["window"] == [1, 2]
    b = Harness(app, S + "rolling_buffer", capacity=2, emit="on_read")
    assert "window" not in b({"value": 1}) and b(event="read")["window"] == [1]
    assert b(event="clear")["size"] == 0


def test_batch_and_rate_limiter(app):
    b = Harness(app, S + "batch", size=2)
    assert b({"value": 1}) == {"pending": 1}
    assert b({"value": 2}) == {"batch": [1, 2], "pending": 0}
    assert b(event="flush") == {"pending": 0}
    b({"value": 3})
    assert b(event="flush") == {"batch": [3], "pending": 0}
    r = Harness(app, S + "rate_limiter", interval=1.0)
    got = [r({"value": t}, metas={"value": t}) for t in (0.0, 0.4, 1.0, 1.5, 2.2)]
    assert [g["value"] for g in got if g] == [0.0, 1.0, 2.2] and r.counters == {"dropped": 2}


def test_detectors(app):
    c = Harness(app, S + "change_detector", tolerance=0.5)
    outs = [c({"value": v}) for v in (1.0, 1.2, 1.6, 1.7)]
    assert [o and o["value"] for o in outs] == [1.0, None, 1.6, None]
    assert [p for p, _ in c.take()] == ["changed", "changed"] and c.counters == {"unchanged": 2}
    c = Harness(app, S + "change_detector", emit_first=False)
    assert c({"value": "a"}) is None and c({"value": "b"}) == {"value": "b"}
    t = Harness(app, S + "threshold", threshold=10.0, hysteresis=1.0)
    above = [t({"value": v})["above"] for v in (5, 10.5, 11.5, 10, 9.5, 8.9)]
    assert above == [False, False, True, True, True, False]
    assert t.take() == [("rising", 11.5), ("falling", 8.9)]
    with pytest.raises(NodeError):
        t({"value": "x"})
    e = Harness(app, S + "edge")
    for v in (True, False, False, True):
        e({"value": v})
    assert [p for p, _ in e.take()] == ["falling", "rising"]
    e = Harness(app, S + "edge", initial="false")
    e({"value": True})
    assert [p for p, _ in e.take()] == ["rising"]


def test_fifo_in_a_clocked_workflow(app):
    """Values pushed every tick, popped every second tick by a divider: nothing lost or reordered."""
    w = wf([("clk", "quanta.timing.virtual_clock", {"count": 6}), ("n", S + "counter"),
            ("q", S + "fifo"), ("div", "quanta.timing.divider", {"factor": 2}), ("show", "display")],
           [("clk.tick", "n.@exec"), ("n.count", "q.value"), ("clk.tick", "div.in"), ("div.out", "q.pop"),
            ("q.value", "show.value")], settings={"timing": {"mode": "deterministic"}})
    rep = app.validate(w)
    assert rep.ok, rep.to_dict()
    res = app.run_sync(w, trace=True, retain_all=True)
    assert res.status == "completed", res.reason
    popped = [e[6] for e in res.trace if e[0] == "publish" and e[2] == "q" and e[3] == "value"]
    assert [int(v) for v in popped] == [0, 1, 2]  # a same-tick push is never lost behind the pop


def test_value_and_event_in_one_activation(app):
    from quanta.types.values import Meta
    a = Harness(app, S + "accumulator")
    a({"value": 2}, metas={"value": Meta(seq=1)})
    assert a({"value": 5}, event="reset", metas={"value": Meta(seq=2)}) == {"total": 5}  # reset, then add
    assert a({"value": 5}, event="reset", metas={"value": Meta(seq=2)}) == {"total": 0}  # not new again
    q = Harness(app, S + "fifo")
    assert q({"value": "x"}, event="pop", metas={"value": Meta(seq=1)}) == {"value": "x", "size": 0}


def test_initial_follows_the_resolved_type(app):
    """The numeric default of Delay (0.0) must not break an int-typed loop; a fractional one says why."""
    from quanta.sdk import NodeError as NE
    res = app.run_sync(wf([("k", "quanta.timing.virtual_clock", {"count": 4}, {"auto_run": False}),
                           ("one", "quanta.math.int_constant", {"value": 1}), ("add", "quanta.math.add", {}, {"auto_run": False}),
                           ("d", S + "delay", {}, {"auto_run": False})],
                          [("one.value", "add.b"), ("k.tick", "add.@exec"), ("k.tick", "d.@exec"),
                           ("add.result", "d.value"), ("d.value", "add.a")]), mode="deterministic", retain_all=True)
    assert res.status == "completed" and res.nodes["d"].failures == 0
    assert res.output("add", "result") >= 1 and isinstance(res.output("add", "result"), int)
    def held(initial, t):
        h = Harness(app, S + "delay", initial=initial)
        h.node.__class__ = h.node.__class__.bind({"T": t})
        return h
    d = held(2.0, "core.int")
    assert d(cause="exec") == {"value": 2} and type(d(cause="exec")["value"]) is int
    assert type(held(2, "core.float")(cause="exec")["value"]) is float
    with pytest.raises(NE, match="not a whole number"):
        held(0.5, "core.int")(cause="exec")
