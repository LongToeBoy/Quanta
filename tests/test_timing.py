"""Timing contracts from docs/TIMING.md: triggers, publication, busy policies, metadata, determinism."""
import asyncio
import time

import pytest

from quanta.graph.model import Workflow
from quanta.sdk import EventInput, EventOutput, Input, Node, Output

from conftest import wf

CLOCK = "quanta.timing.virtual_clock"
T = "quanta.timing."
MODES = ["deterministic", "realtime"]


def recorder(app, name, inputs=None, event_inputs=None, auto=None):
    seen = []

    class Rec(Node):
        identifier = f"quanta.demo.test_{name}"
        run_in_thread = False

        def process(self, inp, ctx):
            seen.append({"in": dict(inp), "tick": ctx.tick, "domain": ctx.domain, "time": ctx.time,
                         "cause": ctx.cause, "port": ctx.event.port if ctx.event else None,
                         "metas": {p: ctx.meta(p) for p in inp}})

    Rec.inputs = inputs or {}
    Rec.event_inputs = event_inputs or {}
    Rec.auto = auto
    app.nodes.register(Rec, owner="quanta.demo")
    return seen


@pytest.mark.parametrize("mode", MODES)
def test_data_is_published_before_completion_event(app, mode):
    seen = recorder(app, "rec", {"x": Input("core.int")})
    w = wf([("k", CLOCK, {"count": 3}), ("p", "counter"), ("q", "test_rec")],
           [("k.tick", "p.@exec"), ("p.@done", "q.@exec"), ("p.count", "q.x")])
    res = app.run_sync(w, mode=mode)
    assert res.status == "completed"
    assert [s["in"]["x"] for s in seen] == [0, 1, 2]
    assert [s["cause"] for s in seen] == ["exec"] * 3


def test_same_tick_nodes_do_not_see_partial_state(app):
    seen = recorder(app, "rec", {"x": Input("core.int", optional=True)})
    w = wf([("k", CLOCK, {"count": 3}), ("a", "counter"), ("b", "test_rec")],
           [("k.tick", "a.@exec"), ("k.tick", "b.@exec"), ("a.count", "b.x")])
    app.run_sync(w)
    assert [s["in"].get("x") for s in seen] == [None, 0, 1]  # each tick sees the previous tick's value


def test_auto_policies(app):
    any_seen = recorder(app, "any", {"a": Input("core.int"), "b": Input("core.int")}, auto="any_new")
    all_seen = recorder(app, "all", {"a": Input("core.int"), "b": Input("core.int")})
    w = wf([("k", CLOCK, {"count": 3}), ("fast", "counter"), ("one", "counter"),
            ("x", "test_any"), ("y", "test_all")],
           [("k.tick", "fast.@exec"), ("fast.count", "x.a"), ("one.count", "x.b"),
            ("fast.count", "y.a"), ("one.count", "y.b")])
    app.run_sync(w)
    assert [s["in"]["a"] for s in any_seen] == [0, 1, 2]  # any new input, the stale one is reused
    assert [s["in"]["a"] for s in all_seen] == [0]  # 'one' never publishes again


def test_publish_trigger_holds_latest_result(app):
    seen = recorder(app, "rec", {"x": Input("core.int")})
    w = wf([("k", CLOCK, {"count": 5}), ("c", "counter"), ("div", T + "divider", {"n": 2}), ("r", "test_rec")],
           [("k.tick", "c.@exec"), ("k.tick", "div.in"), ("div.out", "c.@publish"), ("c.count", "r.x")])
    res = app.run_sync(w)
    assert [s["in"]["x"] for s in seen] == [1, 3]
    assert res.nodes["c"].superseded == 3 and res.nodes["c"].executions == 5  # 2 published, 3 never


def test_not_ready_is_counted_not_waited(app):
    recorder(app, "rec", {"x": Input("core.float")})
    w = wf([("k", CLOCK, {"count": 4}), ("never", "delay"), ("r", "test_rec")],
           [("k.tick", "r.@exec"), ("never.value", "r.x")])
    res = app.run_sync(w)
    assert res.nodes["r"].not_ready == 4 and res.nodes["r"].executions == 0
    # an @exec that cannot get its input, with nothing upstream to produce it, is a dependency error (not a silent skip)
    assert res.nodes["r"].failures == 4 and "missing required input 'x' (from never.value)" in str(res.nodes["r"].error)


def _busy_wf(policy: dict):
    return wf([("k", CLOCK, {"count": 10}), ("w", "wait", {"seconds": 0.05}, {"timing": policy})],
              [("k.tick", "w.@exec")])


@pytest.mark.parametrize("policy,execs,dropped", [({"busy": "drop"}, 1, 9), ({"busy": "latest"}, 2, 8)])
def test_busy_drop_and_latest_realtime(app, policy, execs, dropped):
    res = app.run_sync(_busy_wf(policy), mode="realtime")
    assert (res.nodes["w"].executions, res.nodes["w"].dropped) == (execs, dropped)


def test_busy_queue_backpressure_realtime(app):
    res = app.run_sync(_busy_wf({"busy": "queue", "queue_size": 3}), mode="realtime")
    st = res.nodes["w"]
    assert st.executions == 10 and st.dropped == 0 and st.queue_max == 3


def test_busy_parallel_realtime(app):
    t0 = time.perf_counter()
    res = app.run_sync(_busy_wf({"busy": "parallel", "max_parallel": 10}), mode="realtime")
    assert res.nodes["w"].executions == 10 and time.perf_counter() - t0 < 0.4


def test_parallel_rejected_for_stateful(app):
    w = wf([("c", "counter", {}, {"timing": {"busy": "parallel"}})], [])
    assert "invalid_timing" in app.validate(w).codes()


def test_busy_policies_deterministic(app):
    # one delta cycle delivers three triggers at once to the same node
    w = lambda p: wf([("k", CLOCK, {"count": 1}), ("w", "counter", {}, {"timing": p})],
                     [("k.tick", "w.@exec"), ("k.@done", "w.@exec"), ("k.tick", "w.@exec")])
    assert app.run_sync(w({"busy": "drop"})).nodes["w"].executions == 2  # tick pair: 1 runs; @done later
    assert app.run_sync(w({"busy": "queue"})).nodes["w"].executions == 3


def two_clock_wf():
    return wf([("ka", CLOCK, {"count": 3, "interval": 1.0}), ("kb", CLOCK, {"count": 5, "interval": 0.4}),
               ("ca", "counter"), ("cb", "counter"), ("fa", "to_float"), ("fb", "to_float"), ("sum", "add"),
               ("bar", T + "barrier"), ("n", T + "event_counter")],
              [("ka.tick", "ca.@exec"), ("kb.tick", "cb.@exec"), ("ca.count", "fa.value"), ("cb.count", "fb.value"),
               ("fa.value", "sum.a"), ("fb.value", "sum.b"), ("ka.tick", "bar.a"), ("kb.tick", "bar.b"),
               ("bar.out", "n.in")])


def test_deterministic_replay_is_reproducible(app):
    r1 = app.run_sync(two_clock_wf(), trace=True, retain_all=True)
    r2 = app.run_sync(two_clock_wf(), trace=True, retain_all=True)
    assert r1.status == "completed" and r1.trace and r1.trace == r2.trace
    assert r1.outputs == r2.outputs
    assert r1.nodes["sum"].domain_crossings > 0  # inputs from two different clock domains


def test_multiple_clock_domains_merge_in_time_order(app):
    seen = recorder(app, "rec", event_inputs={"a": EventInput(), "b": EventInput()})
    w = wf([("ka", CLOCK, {"count": 3, "interval": 1.0}), ("kb", CLOCK, {"count": 5, "interval": 0.4}),
            ("r", "test_rec")], [("ka.tick", "r.a"), ("kb.tick", "r.b")])
    app.run_sync(w)
    got = [(s["port"], s["tick"], s["domain"]) for s in seen]
    assert got == [("a", 0, "ka"), ("b", 0, "kb"), ("b", 1, "kb"), ("b", 2, "kb"), ("a", 1, "ka"),
                   ("b", 3, "kb"), ("b", 4, "kb"), ("a", 2, "ka")]
    assert [s["time"] for s in seen] == sorted(s["time"] for s in seen)


def test_metadata_travels_with_data(app):
    seen = recorder(app, "rec", {"x": Input("core.int")})
    w = wf([("k", CLOCK, {"count": 2, "interval": 0.5}), ("c", "counter"), ("r", "test_rec")],
           [("k.tick", "c.@exec"), ("c.count", "r.x")])
    app.run_sync(w)
    m = seen[1]["metas"]["x"]
    assert (m.domain, m.tick, m.time, m.source) == ("k", 1, 0.5, "c.count")
    assert (seen[1]["domain"], seen[1]["tick"], seen[1]["cause"]) == ("k", 1, "data")


@pytest.mark.parametrize("mode", MODES)
def test_payload_is_not_copied(app, mode):
    obj = object()
    got = []

    class Src(Node):
        identifier = "quanta.demo.test_src"
        outputs = {"o": Output("core.any")}

        def process(self, inputs, ctx):
            return {"o": obj}

    class Dst(Node):
        identifier = "quanta.demo.test_dst"
        inputs = {"o": Input("core.any")}

        def process(self, inputs, ctx):
            got.append(inputs["o"])

    app.nodes.register(Src, owner="quanta.demo")
    app.nodes.register(Dst, owner="quanta.demo")
    app.run_sync(wf([("s", "test_src"), ("d", "test_dst")], [("s.o", "d.o")]), mode=mode)
    assert got and got[0] is obj


def test_error_event_and_failure_status(app):
    w = wf([("k", CLOCK, {"count": 3}), ("f", "fail"), ("errs", T + "event_counter")],
           [("k.tick", "f.@exec"), ("f.@error", "errs.in")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "failed" and res.nodes["f"].failures == 3
    assert res.output("errs", "count") == 3


def test_event_cycle_is_a_warning_and_bounded_by_max_activations(app):
    w = wf([("a", "constant"), ("b", "constant")], [("a.@done", "b.@exec"), ("b.@done", "a.@exec")])
    rep = app.validate(w)
    assert rep.ok and "event_cycle" in rep.codes()

    async def scenario():
        run = app.prepare(w, until="cancelled", max_activations=20)
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.05)
        run.send_event("a", "@exec")
        res = await asyncio.wait_for(task, 5)
        await run.close()
        return res
    res = asyncio.run(scenario())
    assert res.status == "cancelled" and "max_activations" in res.reason


def test_data_cycle_needs_state_boundary(app):
    w = wf([("a", "add"), ("c", "constant")], [("c.value", "a.a"), ("a.result", "a.b")])
    assert "instantaneous_cycle" in app.validate(w).codes()


def test_event_vs_data_port_kinds(app):
    w = wf([("k", CLOCK), ("c", "constant")], [("k.tick", "c.value")])
    assert "incompatible_connection" in app.validate(w).codes()
    w = wf([("k", CLOCK), ("a", "display")], [("k.index", "a.@exec")])
    assert "incompatible_connection" in app.validate(w).codes()


def test_realtime_source_rejected_in_deterministic_mode(app):
    w = wf([("k", T + "realtime_clock")], [], settings={"timing": {"mode": "deterministic"}})
    assert "nondeterministic_source" in app.validate(w).codes()


def test_realtime_clock_until_cancelled(app):
    async def scenario():
        run = app.prepare(wf([("k", T + "realtime_clock", {"rate": 50.0}), ("n", T + "event_counter")],
                             [("k.tick", "n.in")]), until="cancelled", retain_all=True)
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.3)
        run.cancel()
        res = await asyncio.wait_for(task, 2)
        await run.close()
        return res
    res = asyncio.run(scenario())
    assert res.status == "cancelled" and res.mode == "realtime"
    assert 5 <= res.output("n", "count") <= 25


@pytest.mark.parametrize("mode", MODES)
def test_manual_trigger_and_gate(app, mode):
    w = wf([("m", T + "manual_trigger"), ("g", T + "gate"), ("n", T + "event_counter")],
           [("m.fired", "g.in"), ("g.out", "n.in")])

    async def scenario():
        run = app.prepare(w, until="cancelled", mode=mode, retain_all=True)
        task = asyncio.create_task(run.execute())
        for _ in range(3):
            run.send_event("m", "@exec", payload="click")
        for _ in range(100):
            if run.rt["n"].stats.executions == 3:
                break
            await asyncio.sleep(0.01)
        run.set_parameter("g", "open", False)
        run.send_event("m", "@exec")
        for _ in range(100):
            if run.rt["g"].stats.executions == 4:
                break
            await asyncio.sleep(0.01)
        run.cancel()
        res = await task
        await run.close()
        return res
    res = asyncio.run(scenario())
    assert res.output("n", "count") == 3 and res.nodes["g"].counters["blocked"] == 1


def test_divider_and_custom_sync_node(app):
    class BothTriggers(Node):
        """Executes only after receiving both trigger events: synchronization as an extension."""
        identifier = "quanta.demo.test_both"
        inputs = {"a": Input("core.int", optional=True), "b": Input("core.int", optional=True)}
        outputs = {"sum": Output("core.int")}
        event_inputs = {"ta": EventInput(), "tb": EventInput()}
        event_outputs = {"fired": EventOutput()}
        stateful = True
        run_in_thread = False

        def reset(self):
            self.got = set()

        def process(self, inputs, ctx):
            self.got.add(ctx.event.port)
            if self.got == {"ta", "tb"}:
                self.got = set()
                ctx.fire("fired")
                return {"sum": inputs.get("a", 0) + inputs.get("b", 0)}

    app.nodes.register(BothTriggers, owner="quanta.demo")
    w = wf([("k", CLOCK, {"count": 6}), ("d", T + "divider", {"n": 3}), ("ca", "counter"), ("cb", "counter"),
            ("both", "test_both"), ("n", T + "event_counter")],
           [("k.tick", "ca.@exec"), ("k.tick", "d.in"), ("d.out", "cb.@exec"), ("ca.@done", "both.ta"),
            ("cb.@done", "both.tb"), ("ca.count", "both.a"), ("cb.count", "both.b"), ("both.fired", "n.in")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed"
    assert res.nodes["cb"].executions == 2 and res.output("n", "count") == 2
    assert res.output("both", "sum") == 5 + 1  # ca=5 at the 6th tick, cb=1 after its 2nd trigger


def test_workflow_roundtrip_keeps_timing(app):
    w = wf([("c", "constant", {}, {"timing": {"busy": "drop"}})], [])
    again = Workflow.model_validate_json(w.model_dump_json())
    assert again.nodes[0].timing == {"busy": "drop"}


def test_definition_errors_for_event_ports():
    class Bad(Node):
        identifier = "quanta.demo.bad"
        inputs = {"x": Input("core.int")}
        event_inputs = {"x": EventInput(), "@exec": EventInput()}

        def process(self, inputs, ctx):
            return None
    errs = " ".join(Bad.definition_errors())
    assert "both data and events" in errs and "reserved" in errs
