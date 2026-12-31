"""General engine behavior: dataflow, failures, cancellation, lifecycle, CLI."""
import asyncio
import subprocess
import sys
import time

import pytest

from quanta.engine import WorkflowInvalid
from quanta.graph import load_workflow
from quanta.sdk import Input, Node, Output, Parameter, ParameterError

from conftest import DEMO_EXTENSIONS, ROOT, wf

CLOCK = "quanta.timing.virtual_clock"


def test_end_to_end_demo(app):
    res = app.run_sync(load_workflow(ROOT / "workflows" / "demo-arithmetic.json"))
    assert res.status == "completed" and res.mode == "deterministic"
    assert res.nodes["prod"].executions == 1
    assert res.nodes["show"].inputs["value"]["preview"]["text"] == "20.0"


def test_execution_order_and_events(app):
    events = []
    app.engine.listeners.append(events.append)
    app.run_sync(load_workflow(ROOT / "workflows" / "demo-arithmetic.json"), retain_all=True)
    completed = [e["node"] for e in events if e["type"] == "node_state" and e["state"] == "completed"]
    assert completed.index("sum") > completed.index("two")
    assert completed.index("prod") > completed.index("sum")
    assert completed.index("show") > completed.index("prod")
    assert events[0]["type"] == "run_started" and events[-1]["type"] == "run_finished"
    assert any(e["type"] == "node_display" and e["data"]["text"] == "result: 20.0" for e in events)


def test_independent_branches_run_concurrently(app):
    w = wf([("w1", "wait", {"seconds": 0.3}), ("w2", "wait", {"seconds": 0.3}), ("w3", "wait", {"seconds": 0.3})], [])
    t0 = time.perf_counter()
    assert app.run_sync(w).status == "completed"
    assert time.perf_counter() - t0 < 0.8


def test_retention_and_release(app):
    w = load_workflow(ROOT / "workflows" / "demo-arithmetic.json")

    async def scenario():
        run = app.prepare(w)
        res = await run.execute()
        await run.close()
        return run, res
    run, res = asyncio.run(scenario())
    assert "sum" not in res.outputs and "prod" not in res.outputs  # only sinks are retained
    assert ("sum", "result") not in run.slots  # consumed by every all_new consumer, then released
    res = app.run_sync(w, targets=["sum"])
    assert res.output("sum", "result") == 5.0
    assert set(res.nodes) == {"two", "three", "sum"}  # only ancestors of the target ran


def test_feedback_loop(app):
    res = app.run_sync(load_workflow(ROOT / "workflows" / "demo-feedback.json"), retain_all=True)
    assert res.status == "completed"
    assert res.output("acc", "result") == 6.0 and res.nodes["acc"].executions == 4


def test_node_state_isolation(app):
    w = wf([("k", CLOCK, {"count": 3}), ("a", "counter", {"start": 0, "step": 1}),
            ("b", "counter", {"start": 100, "step": 10})], [("k.tick", "a.@exec"), ("k.tick", "b.@exec")])
    res = app.run_sync(w)
    assert res.output("a", "count") == 2 and res.output("b", "count") == 120
    w1 = wf([("k", CLOCK, {"count": 1}), ("a", "counter")], [("k.tick", "a.@exec")])
    assert app.run_sync(w1).output("a", "count") == 0  # a new run gets fresh instances


def test_error_propagation_keeps_independent_branches(app):
    w = wf([("f", "fail", {"message": "kaboom"}), ("a", "add"), ("c", "constant", {"value": 1.0}),
            ("ok", "constant", {"value": 7.0}), ("d", "display")],
           [("f.value", "a.a"), ("c.value", "a.b"), ("ok.value", "d.value")])
    res = app.run_sync(w)
    assert res.status == "failed"
    assert res.nodes["f"].state == "failed" and res.nodes["f"].error == "kaboom"
    assert "NodeError" in res.nodes["f"].traceback
    assert res.nodes["a"].state == "cancelled" and "upstream node 'f' failed" in res.nodes["a"].reason
    assert res.nodes["d"].state == "completed"


@pytest.mark.parametrize("mode", ["deterministic", "realtime"])
def test_fail_fast(app, mode):
    w = wf([("f", "fail"), ("slow", "wait", {"seconds": 2.0})], [])
    t0 = time.perf_counter()
    res = app.run_sync(w, fail_fast=True, mode=mode)
    assert time.perf_counter() - t0 < 1.5
    assert res.status == "failed" and res.nodes["slow"].state == "cancelled"


def test_disabled_node(app):
    w = wf([("c", "constant", {"value": 1.0}, {"disabled": True}), ("d", "display")], [("c.value", "d.value")])
    res = app.run_sync(w)
    assert res.nodes["c"].state == "disabled"
    assert res.nodes["d"].state == "cancelled" and "disabled" in res.nodes["d"].reason


@pytest.mark.parametrize("mode", ["deterministic", "realtime"])
def test_cancellation_and_cleanup(app, mode):
    log = []

    class Slow(Node):
        identifier = "quanta.demo.test_slow"
        outputs = {"v": Output("core.float")}

        async def setup(self, ctx):
            log.append("setup")

        async def process(self, inputs, ctx):
            await asyncio.sleep(5)
            return {"v": 1.0}

        def cancel(self):
            log.append("cancel")

        def teardown(self, ctx):
            log.append("teardown")

    app.nodes.register(Slow, owner="quanta.demo")
    w = wf([("s", "test_slow"), ("d", "display")], [("s.v", "d.value")])

    async def scenario():
        run = app.prepare(w, mode=mode)
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(0.2)
        run.cancel()
        res = await asyncio.wait_for(task, 2)
        await run.close()
        return res

    res = asyncio.run(scenario())
    assert res.status == "cancelled"
    assert res.nodes["s"].state == "cancelled" and res.nodes["d"].state == "cancelled"
    assert log == ["setup", "cancel", "teardown"]


def test_teardown_after_failure(app):
    log = []

    class Boom(Node):
        identifier = "quanta.demo.test_boom"

        def process(self, inputs, ctx):
            raise RuntimeError("bad")

        def teardown(self, ctx):
            log.append("teardown")

    app.nodes.register(Boom, owner="quanta.demo")
    res = app.run_sync(wf([("b", "test_boom")], []))
    assert res.status == "failed" and "RuntimeError" in res.nodes["b"].traceback and log == ["teardown"]


def test_setup_failure_fails_run(app):
    class BadSetup(Node):
        identifier = "quanta.demo.test_bad_setup"

        def setup(self, ctx):
            raise RuntimeError("no gpu")

        def process(self, inputs, ctx):
            return None

    app.nodes.register(BadSetup, owner="quanta.demo")
    res = app.run_sync(wf([("b", "test_bad_setup"), ("c", "constant")], []))
    assert res.status == "failed" and res.nodes["b"].error == "no gpu" and res.nodes["c"].executions == 0


def test_invalid_workflow_not_executed(app):
    with pytest.raises(WorkflowInvalid, match="unconnected_input"):
        app.run_sync(wf([("a", "add")], []))
    with pytest.raises(WorkflowInvalid, match="missing_definition"):
        app.run_sync(wf([("x", "vendor.ext.thing")], []))


def test_runtime_type_validation(app):
    class Liar(Node):
        identifier = "quanta.demo.test_liar"
        outputs = {"v": Output("core.float")}

        def process(self, inputs, ctx):
            return {"v": "definitely not a float"}

    app.nodes.register(Liar, owner="quanta.demo")
    res = app.run_sync(wf([("l", "test_liar")], []))
    assert res.status == "failed" and "not a valid 'core.float'" in res.nodes["l"].error
    assert app.run_sync(wf([("l", "test_liar")], []), validate_values=False).status == "completed"


def test_undeclared_event_output_fails(app):
    class Fires(Node):
        identifier = "quanta.demo.test_fires"

        def process(self, inputs, ctx):
            ctx.fire("nope")

    app.nodes.register(Fires, owner="quanta.demo")
    res = app.run_sync(wf([("f", "test_fires")], []))
    assert res.status == "failed" and "undeclared event output 'nope'" in res.nodes["f"].error


def test_side_effect_gate(app):
    class Writer(Node):
        identifier = "quanta.demo.test_writer"
        side_effects = True

        def process(self, inputs, ctx):
            return {}

    app.nodes.register(Writer, owner="quanta.demo")
    w = wf([("wr", "test_writer")], [])
    with pytest.raises(WorkflowInvalid, match="side effects"):
        app.run_sync(w, allow_side_effects=False)
    assert app.run_sync(w).status == "completed"


@pytest.mark.parametrize("mode", ["deterministic", "realtime"])
def test_runtime_parameters_and_external_events(app, mode):
    seen = []

    class Rec(Node):
        identifier = "quanta.demo.test_rec"
        inputs = {"x": Input("core.float")}
        run_in_thread = False

        def process(self, inputs, ctx):
            seen.append(inputs["x"])

    app.nodes.register(Rec, owner="quanta.demo")
    w = wf([("c", "constant", {"value": 1.0}), ("k", "test_rec")], [("c.value", "k.x")])

    async def until(cond):
        for _ in range(200):
            if cond():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("timeout")

    async def scenario():
        run = app.prepare(w, until="cancelled", mode=mode)
        task = asyncio.create_task(run.execute())
        await until(lambda: len(seen) == 1)  # 'once' at start
        run.set_parameter("c", "value", 5.0)
        with pytest.raises(ParameterError):
            run.set_parameter("k", "nope", 1)
        run.send_event("c", "@exec")
        await until(lambda: len(seen) == 2)
        with pytest.raises(KeyError):
            run.send_event("c", "missing_port")
        run.cancel()
        res = await task
        await run.close()
        return res

    res = asyncio.run(scenario())
    assert seen == [1.0, 5.0] and res.status == "cancelled"


def test_parameter_validation():
    p = Parameter("float", default=1.0, minimum=0.0, maximum=2.0)
    assert p.validate(1) == 1.0
    for bad in (3.0, -1, True, "x"):
        with pytest.raises(ParameterError):
            p.validate(bad)
    with pytest.raises(ParameterError):
        Parameter("choice")
    assert Parameter("choice", default="a", choices=["a", "b"]).validate("b") == "b"


def test_run_is_single_use(app):
    w = wf([("c", "constant")], [])

    async def scenario():
        run = app.prepare(w)
        await run.execute()
        with pytest.raises(RuntimeError):
            await run.execute()
        await run.close()
    asyncio.run(scenario())


def test_cli_headless(tmp_path):
    cmd = [sys.executable, "-m", "quanta", "-e", str(DEMO_EXTENSIONS), "run",
           str(ROOT / "workflows" / "demo-feedback.json")]
    out = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "acc: 6.0" in out.stdout and "completed (deterministic" in out.stdout
    out = subprocess.run(cmd + ["--max-activations", "5"], capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert out.returncode == 1 and "max_activations" in out.stdout
