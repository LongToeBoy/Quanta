"""Scheduling contracts of the automatic-execution switch (docs/TIMING.md "Automatic-execution switch").

Off disables *autonomous* execution only: a node still runs on an explicit @exec and whenever fresh upstream data
completes its inputs, and that cascades. Requests to run that cannot be served (missing inputs, nothing upstream
scheduled to produce them) are dependency errors, not silent waits.
"""
import asyncio

import pytest

from quanta.sdk import EventInput, Input, Node, Output

from conftest import wf

CLOCK = "quanta.timing.virtual_clock"
EVENT_COUNTER = "quanta.timing.event_counter"
MODES = ["deterministic", "realtime"]
OFF = {"auto_run": False}
ON = {"auto_run": True}


def recorder(app, name, inputs=None, event_inputs=None):
    """A node that records every activation's inputs (and which event woke it)."""
    seen = []

    class Rec(Node):
        identifier = f"quanta.demo.test_{name}"
        run_in_thread = False

        def process(self, inp, ctx):
            seen.append({"in": dict(inp), "cause": ctx.cause, "port": ctx.event.port if ctx.event else None})

    Rec.inputs = inputs or {}
    Rec.event_inputs = event_inputs or {}
    Rec.auto = None
    app.nodes.register(Rec, owner="quanta.demo")
    return seen


def slow_float(app, delay):
    """A float pass-through that takes `delay` seconds."""
    class Slow(Node):
        identifier = "quanta.demo.test_slow"
        inputs = {"value": Input("core.float")}
        outputs = {"value": Output("core.float")}
        run_in_thread = False
        deterministic = False

        async def process(self, inp, ctx):
            await asyncio.sleep(delay)
            return {"value": inp["value"]}

    app.nodes.register(Slow, owner="quanta.demo")


def ex(res, n):
    return res.nodes[n].executions


# ---------------------------------------------------------------- propagation
@pytest.mark.parametrize("mode", MODES)
def test_clock_cascades_through_all_off_nodes(app, mode):
    """Clock -> @exec Random -> data Multiply -> data Display, every node Auto Off: each tick runs the whole chain."""
    w = wf([("k", CLOCK, {"count": 4}, OFF), ("rng", "random", {"seed": 42}, OFF), ("two", "constant", {"value": 2.0}, ON),
            ("mul", "multiply", {}, OFF), ("show", "display", {}, OFF)],
           [("k.tick", "rng.@exec"), ("rng.value", "mul.a"), ("two.value", "mul.b"), ("mul.result", "show.value")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert res.status == "completed"
    assert (ex(res, "rng"), ex(res, "mul"), ex(res, "show")) == (4, 4, 4)
    assert res.output("mul", "result") == res.output("rng", "value") * 2.0


@pytest.mark.parametrize("mode", MODES)
def test_all_off_node_without_a_trigger_stays_idle(app, mode):
    """Off still means Off: a node nothing triggers does not start by itself."""
    w = wf([("a", "constant", {"value": 1.0}, OFF), ("b", "constant", {"value": 2.0}, ON), ("n", "add", {}, OFF)],
           [("a.value", "n.a"), ("b.value", "n.b")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert (ex(res, "a"), ex(res, "b"), ex(res, "n")) == (0, 1, 0)
    assert res.nodes["n"].error is None  # passive: partial data just waits


@pytest.mark.parametrize("mode", MODES)
def test_off_node_runs_reactively_when_constants_publish(app, mode):
    w = wf([("a", "constant", {"value": 3.0}, ON), ("b", "constant", {"value": 4.0}, ON), ("n", "add", {}, OFF)],
           [("a.value", "n.a"), ("b.value", "n.b")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert ex(res, "n") == 1 and res.output("n", "result") == 7.0


@pytest.mark.parametrize("mode", MODES)
def test_branching_fans_out(app, mode):
    w = wf([("k", CLOCK, {"count": 3}, OFF), ("c", "counter", {}, OFF), ("f", "to_float", {}, OFF),
            ("one", "constant", {"value": 1.0}, ON), ("p", "add", {}, OFF), ("q", "multiply", {}, OFF)],
           [("k.tick", "c.@exec"), ("c.count", "f.value"), ("f.value", "p.a"), ("one.value", "p.b"),
            ("f.value", "q.a"), ("one.value", "q.b")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert (ex(res, "f"), ex(res, "p"), ex(res, "q")) == (3, 3, 3)
    assert res.output("p", "result") == 3.0 and res.output("q", "result") == 2.0


@pytest.mark.parametrize("mode", MODES)
def test_explicit_exec_runs_regardless_of_the_switch(app, mode):
    w = wf([("k", CLOCK, {"count": 3}, OFF), ("c", "counter", {}, OFF)], [("k.tick", "c.@exec")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert ex(res, "c") == 3 and res.output("c", "count") == 2


# ------------------------------------------------------------ multi-input sync
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("join_auto", [OFF, ON])
def test_diamond_runs_once_per_tick_and_never_mixes_generations(app, mode, join_auto):
    seen = recorder(app, "join", {"a": Input("core.float"), "b": Input("core.float")})
    w = wf([("k", CLOCK, {"count": 5}, OFF), ("c", "counter", {}, OFF), ("f", "to_float", {}, OFF),
            ("zero", "constant", {"value": 0.0}, ON), ("ten", "constant", {"value": 10.0}, ON),
            ("left", "add", {}, OFF), ("right", "multiply", {}, OFF), ("j", "test_join", {}, join_auto)],
           [("k.tick", "c.@exec"), ("c.count", "f.value"),
            ("f.value", "left.a"), ("zero.value", "left.b"), ("f.value", "right.a"), ("ten.value", "right.b"),
            ("left.result", "j.a"), ("right.result", "j.b")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert res.status == "completed"
    assert ex(res, "j") == 5, "one join per tick: no duplicates, no skipped generations"
    assert [(s["in"]["a"], s["in"]["b"]) for s in seen] == [(float(i), 10.0 * i) for i in range(5)]


@pytest.mark.parametrize("mode", MODES)
def test_converging_independent_sources_wait_for_all_inputs(app, mode):
    """Two unrelated clocks feed one node: it needs fresh data on its own pace but never runs on a missing input."""
    seen = recorder(app, "join", {"a": Input("core.float"), "b": Input("core.float")})
    w = wf([("k", CLOCK, {"count": 2}, OFF), ("c", "counter", {}, OFF), ("f", "to_float", {}, OFF),
            ("five", "constant", {"value": 5.0}, ON), ("j", "test_join", {}, OFF)],
           [("k.tick", "c.@exec"), ("c.count", "f.value"), ("f.value", "j.a"), ("five.value", "j.b")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert res.status == "completed" and ex(res, "j") == 2
    assert [(s["in"]["a"], s["in"]["b"]) for s in seen] == [(0.0, 5.0), (1.0, 5.0)]  # constant reused, data fresh


@pytest.mark.parametrize("mode", MODES)
def test_inputs_staying_populated_do_not_rerun_a_node(app, mode):
    w = wf([("a", "constant", {"value": 1.0}, ON), ("b", "constant", {"value": 2.0}, ON), ("n", "add", {}, OFF),
            ("show", "display", {}, OFF)],
           [("a.value", "n.a"), ("b.value", "n.b"), ("n.result", "show.value")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert (ex(res, "n"), ex(res, "show")) == (1, 1)


# ---------------------------------------------------------------- missing inputs
@pytest.mark.parametrize("mode", MODES)
def test_autonomous_request_with_unproducible_input_is_a_dependency_error(app, mode):
    errors = recorder(app, "err", event_inputs={"in": EventInput()})
    w = wf([("a", "constant", {"value": 1.0}, OFF), ("b", "constant", {"value": 2.0}, ON), ("n", "add", {}, ON),
            ("e", "test_err", {}, OFF)],
           [("a.value", "n.a"), ("b.value", "n.b"), ("n.@error", "e.in")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    err = str(res.nodes["n"].error)
    assert ex(res, "n") == 0 and ex(res, "a") == 0, "an inactive producer is not run on the node's behalf"
    assert "missing required input 'a'" in err and "a.value" in err and "'b'" not in err
    assert len(errors) == 1 and errors[0]["port"] == "in", "@error was emitted"


@pytest.mark.parametrize("mode", MODES)
def test_explicit_exec_with_missing_inputs_is_a_dependency_error(app, mode):
    errors = recorder(app, "err", event_inputs={"in": EventInput()})
    w = wf([("k", CLOCK, {"count": 1}, OFF), ("a", "constant", {"value": 1.0}, OFF), ("b", "constant", {"value": 2.0}, OFF),
            ("n", "add", {}, OFF), ("e", "test_err", {}, OFF)],
           [("k.tick", "n.@exec"), ("a.value", "n.a"), ("b.value", "n.b"), ("n.@error", "e.in")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    err = str(res.nodes["n"].error)
    assert ex(res, "n") == 0
    assert "@exec" in err and "'a'" in err and "'b'" in err and "a.value" in err and "b.value" in err
    assert len(errors) == 1


@pytest.mark.parametrize("mode", MODES)
def test_request_waits_while_an_upstream_producer_is_scheduled(app, mode):
    slow_float(app, 0.1)
    """n (On) needs a slow producer's value: no error while that producer is still running."""
    w = wf([("k", "constant", {"value": 6.0}, ON), ("slow", "test_slow", {}, ON),
            ("two", "constant", {"value": 2.0}, ON), ("n", "multiply", {}, ON)],
           [("k.value", "slow.value"), ("slow.value", "n.a"), ("two.value", "n.b")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert res.status == "completed" and res.nodes["n"].error is None
    assert ex(res, "n") == 1 and res.output("n", "result") == 12.0


@pytest.mark.parametrize("mode", MODES)
def test_exec_request_waits_while_an_upstream_producer_is_scheduled(app, mode):
    slow_float(app, 0.1)
    w = wf([("k", "constant", {"value": 6.0}, ON), ("slow", "test_slow", {}, ON),
            ("two", "constant", {"value": 2.0}, ON), ("clk", CLOCK, {"count": 1}, OFF), ("n", "multiply", {}, OFF)],
           [("k.value", "slow.value"), ("slow.value", "n.a"), ("two.value", "n.b"), ("clk.tick", "n.@exec")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert res.nodes["n"].error is None and ex(res, "n") == 1 and res.output("n", "result") == 12.0


@pytest.mark.parametrize("mode", MODES)
def test_constants_and_defaults_execute_normally(app, mode):
    """Optional inputs and configured constants are available inputs: no wait, no error."""
    w = wf([("k", "constant", {"value": 2.5}, ON), ("w", "wait", {"seconds": 0.0}, ON), ("clk", CLOCK, {"count": 2}, OFF),
            ("n", "multiply", {}, OFF)],
           [("k.value", "n.a"), ("k.value", "n.b"), ("clk.tick", "n.@exec"), ("k.value", "w.value")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    # In realtime the first ticks can beat the constant's own start; a request that waits for its inputs is one request
    # (a newer one replaces it), so the run count is 1 or 2 but never an error.
    assert res.nodes["n"].error is None and ex(res, "n") in ((1, 2) if mode == "realtime" else (2,))
    assert res.output("n", "result") == 6.25
    assert ex(res, "w") == 1  # optional input present, node ran once


# ----------------------------------------------------------------- determinism
def test_deterministic_replay_is_identical(app):
    def once():
        w = wf([("k", CLOCK, {"count": 4}, OFF), ("c", "counter", {}, OFF), ("f", "to_float", {}, OFF),
                ("zero", "constant", {"value": 0.0}, ON), ("ten", "constant", {"value": 10.0}, ON),
                ("l", "add", {}, OFF), ("r", "multiply", {}, OFF), ("j", "add", {}, OFF), ("show", "display", {}, OFF)],
               [("k.tick", "c.@exec"), ("c.count", "f.value"), ("f.value", "l.a"), ("zero.value", "l.b"),
                ("f.value", "r.a"), ("ten.value", "r.b"), ("l.result", "j.a"), ("r.result", "j.b"),
                ("j.result", "show.value")])
        res = app.run_sync(w, mode="deterministic", trace=True, retain_all=True)
        return [e for e in res.trace], res.output("j", "result")

    t1, v1 = once()
    t2, v2 = once()
    assert t1 == t2 and v1 == v2 == 33.0


# -------------------------------------------------------------------- live toggles
def _live(app, w, mode, steps):
    async def scenario():
        run = app.prepare(w, until="cancelled", mode=mode)
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.15)
        await steps(run)
        run.cancel()
        res = await asyncio.wait_for(task, 5)
        await run.close()
        return res
    return asyncio.run(scenario())


@pytest.mark.parametrize("mode", MODES)
def test_switching_a_waiting_node_on_requests_its_run(app, mode):
    """A node waiting passively for data; switching it On while its inputs are absent is an autonomous request: it
    fails with a dependency error, because nothing upstream is scheduled."""
    w = wf([("a", "constant", {"value": 1.0}, OFF), ("b", "constant", {"value": 2.0}, ON), ("n", "add", {}, OFF)],
           [("a.value", "n.a"), ("b.value", "n.b")])
    seen = {}

    async def steps(run):
        seen["before"] = run.rt["n"].stats.executions, run.rt["n"].stats.failures
        run.set_auto_run("n", True)
        await asyncio.sleep(0.15)
        seen["after"] = run.rt["n"].stats.executions, run.rt["n"].stats.failures

    _live(app, w, mode, steps)
    assert seen["before"] == (0, 0) and seen["after"] == (0, 1)


def test_untaken_switch_branch_is_idle_not_an_error(app, mode="deterministic"):  # realtime races the optional condition
    """The producer ran and simply did not publish that port: the data is not coming, which is not a broken dependency."""
    w = wf([("v", "constant", {"value": 1.0}, ON), ("c", "quanta.logic.bool_constant", {"value": False}, ON),
            ("s", "quanta.logic.switch", {}, OFF), ("t", "display", {}, ON), ("f", "display", {}, OFF)],
           [("v.value", "s.value"), ("c.value", "s.condition"), ("s.true", "t.value"), ("s.false", "f.value")])
    res = app.run_sync(w, mode=mode)
    assert res.status == "completed" and (ex(res, "t"), ex(res, "f")) == (0, 1)


@pytest.mark.parametrize("mode", MODES)
def test_stale_non_constant_input_is_never_paired_with_fresh_data(app, mode):
    """A counter that ran once is not a constant: its old value must not be combined with new data from another input."""
    seen = recorder(app, "join", {"a": Input("core.int"), "b": Input("core.int")})
    w = wf([("k", CLOCK, {"count": 3}, OFF), ("fast", "counter", {}, OFF), ("one", "counter", {}, ON),
            ("j", "test_join", {}, OFF)],
           [("k.tick", "fast.@exec"), ("fast.count", "j.a"), ("one.count", "j.b")])
    app.run_sync(w, mode=mode)
    assert [s["in"] for s in seen] == [{"a": 0, "b": 0}]


@pytest.mark.parametrize("mode", MODES)
def test_time_readers_are_driven_by_exec_not_a_dummy_data_port(app, mode):
    for t in ("quanta.time.monotonic", "quanta.time.now"):
        assert "trigger" not in app.nodes.get(t).inputs
    w = wf([("k", CLOCK, {"count": 3}, OFF), ("m", "quanta.time.monotonic", {}, OFF)], [("k.tick", "m.@exec")])
    res = app.run_sync(w, mode=mode, retain_all=True)
    assert ex(res, "m") == 3 and res.output("m", "elapsed") >= 0
