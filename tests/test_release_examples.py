"""Every shipped example workflow: validation, expected outputs, determinism, live parameters, cancellation."""
import asyncio
import json
import random

import pytest

from quanta.engine import RunFinished
from quanta.graph import load_workflow

from conftest import ROOT, wf

WORKFLOWS = ROOT / "workflows"
EXAMPLES = ["demo-arithmetic", "demo-feedback", "demo-realtime-random", "demo-completion-chain", "demo-barrier-sync"]
TRACKED_EXTENSIONS = {"quanta.demo", "quanta.timing", "quanta.math", "quanta.logic", "quanta.state",
                      "quanta.collections", "quanta.serialization", "quanta.binary"}

# Finite workflows: expected Display texts in order, plus selected final outputs.
FINITE = {
    "demo-arithmetic": (["result: 20.0"], {("prod", "result"): 20.0}),
    "demo-feedback": (["acc: 1.5", "acc: 3.0", "acc: 4.5", "acc: 6.0"], {("acc", "result"): 6.0}),
    "demo-completion-chain": (["x10: 0.0", "x10: 10.0", "x10: 20.0"],
                              {("scale", "result"): 20.0, ("done", "count"): 3}),
    "demo-barrier-sync": (["a+b: 0.0", "a+b: 2.0", "a+b: 5.0"],
                          {("sum", "result"): 5.0, ("pairs", "count"): 3, ("fb", "value"): 5.0}),
}

SEED_42 = [0.6394267984578837, 0.025010755222666936, 0.27502931836911926]


def load(name):
    return load_workflow(WORKFLOWS / f"{name}.json")


def displays(app, node="show"):
    texts = []
    app.engine.listeners.append(
        lambda e: texts.append(e["data"]["text"]) if e["type"] == "node_display" and e["node"] == node else None)
    return texts


def published(res, node, port):
    return [e[6] for e in res.trace if e[0] == "publish" and e[2] == node and e[3] == port]


async def wait_until(predicate, timeout=5.0):
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached in time")


def test_examples_are_shipped():
    assert set(EXAMPLES) <= {p.stem for p in WORKFLOWS.glob("*.json")}


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_validates_and_uses_only_tracked_extensions(app, name):
    w = load(name)
    report = app.validate(w)
    assert report.ok, report.codes()
    owners = {app.nodes.owner(n.type) for n in w.nodes}
    assert owners <= TRACKED_EXTENSIONS
    assert set(w.requirements.extensions) == owners
    raw = json.loads((WORKFLOWS / f"{name}.json").read_text(encoding="utf-8"))
    assert raw["id"] == name and raw["format"] == "quanta.workflow"


@pytest.mark.parametrize("name", FINITE)
def test_finite_example_outputs(app, name):
    texts = displays(app)
    res = app.run_sync(load(name), retain_all=True)
    expected_texts, expected_outputs = FINITE[name]
    assert res.status == "completed" and res.mode == "deterministic"
    assert texts == expected_texts
    for (node, port), value in expected_outputs.items():
        assert res.output(node, port) == value


@pytest.mark.parametrize("name", FINITE)
def test_finite_example_is_reproducible(app, name):
    r1 = app.run_sync(load(name), trace=True, retain_all=True)
    r2 = app.run_sync(load(name), trace=True, retain_all=True)
    assert r1.trace and r1.trace == r2.trace and r1.outputs == r2.outputs


def test_completion_chain_order_holds_in_realtime(app):
    texts = displays(app)
    res = app.run_sync(load("demo-completion-chain"), mode="realtime", retain_all=True)
    assert res.status == "completed" and res.mode == "realtime"
    assert texts == FINITE["demo-completion-chain"][0]
    assert all(res.nodes[n].executions == 3 for n in ("count", "conv", "scale", "show", "done"))


def test_barrier_pairs_two_clock_domains(app):
    res = app.run_sync(load("demo-barrier-sync"), retain_all=True)
    sync = res.nodes["sync"]
    assert (res.nodes["clock_a"].executions, res.nodes["clock_b"].executions) == (3, 6)
    assert sync.executions == 9 and sync.counters["extra"] == 2
    assert res.nodes["sum"].executions == res.output("pairs", "count") == 3


def test_random_node_is_seeded(app):
    w = wf([("k", "quanta.timing.virtual_clock", {"count": 3}), ("rng", "random", {"seed": 42}), ("show", "display")],
           [("k.tick", "rng.@exec"), ("rng.value", "show.value")])
    texts = displays(app)
    res = app.run_sync(w, trace=True)
    assert res.status == "completed" and res.mode == "deterministic"
    assert published(res, "rng", "value") == [repr(v) for v in SEED_42]
    assert texts == [repr(v) for v in SEED_42]


def test_bounded_realtime_random_example(app):
    w = with_count(load("demo-realtime-random"), ["clock"], 3)
    next(n for n in w.nodes if n.id == "clock").parameters["missed"] = "catch_up"  # no ticks lost under load
    res = app.run_sync(w, trace=True, retain_all=True)
    assert res.status == "completed" and res.mode == "realtime"
    assert published(res, "rng", "value") == [repr(v) for v in SEED_42]
    assert res.output("rng", "value") == SEED_42[-1] and res.nodes["rng"].executions == 3


def test_realtime_random_runs_until_cancelled_with_live_parameters(app):
    async def scenario():
        run = app.prepare(load("demo-realtime-random"), until="cancelled", retain_all=True, trace=True)
        task = asyncio.create_task(run.execute())
        rng = lambda: run.rt["rng"].stats.executions
        await wait_until(lambda: rng() >= 3)
        run.set_parameter("rng", "minimum", 10.0)
        run.set_parameter("rng", "maximum", 20.0)
        run.set_parameter("clock", "rate", 50.0)
        switched = rng()
        await wait_until(lambda: rng() >= switched + 3)
        assert not task.done()
        run.cancel()
        res = await asyncio.wait_for(task, 2)
        run.cancel()
        with pytest.raises(RunFinished):
            run.send_event("rng", "@exec")
        await run.close()
        return res, switched

    res, switched = asyncio.run(scenario())
    assert res.status == "cancelled" and res.mode == "realtime"
    values = [float(v) for v in published(res, "rng", "value")]
    assert len(values) == res.nodes["rng"].executions
    rng = random.Random(42)
    stream = [rng.random() for _ in values]
    assert stream[:3] == SEED_42
    assert values[:switched] == stream[:switched]
    first_new = next(i for i, v in enumerate(values) if v >= 10.0)
    assert first_new == switched  # set_parameter runs on the loop, before the next activation
    assert values[first_new:] == [10.0 + 10.0 * r for r in stream[first_new:]]
    assert res.nodes["rng"].executions >= switched + 3
    assert res.output("ticks", "count") >= res.nodes["rng"].executions - 1


@pytest.mark.parametrize("name", FINITE)
def test_finite_example_kept_alive_then_cancelled(app, name):
    texts = displays(app)
    expected_texts, expected_outputs = FINITE[name]

    async def scenario():
        run = app.prepare(load(name), until="cancelled", retain_all=True)
        task = asyncio.create_task(run.execute())
        await wait_until(lambda: run.rt["show"].stats.executions == len(expected_texts))
        await asyncio.sleep(0.05)
        assert not task.done()
        run.cancel()
        res = await asyncio.wait_for(task, 2)
        await run.close()
        return res

    res = asyncio.run(scenario())
    assert res.status == "cancelled"
    assert texts == expected_texts
    for (node, port), value in expected_outputs.items():
        assert res.output(node, port) == value


@pytest.mark.parametrize("name,clocks,sink", [("demo-completion-chain", ["clock"], ("scale", "result")),
                                              ("demo-barrier-sync", ["clock_a", "clock_b"], ("sum", "result")),
                                              ("demo-feedback", ["clock"], ("acc", "result"))])
def test_unbounded_virtual_example_cancels_mid_run(app, name, clocks, sink):
    async def scenario():
        run = app.prepare(with_count(load(name), clocks, 0), trace=True)
        task = asyncio.create_task(run.execute())
        await wait_until(lambda: run.rt[sink[0]].stats.executions >= 5)
        run.cancel()
        res = await asyncio.wait_for(task, 5)
        await run.close()
        return res

    res = asyncio.run(scenario())
    assert res.status == "cancelled" and res.mode == "deterministic"
    cancelled = published(res, *sink)
    assert len(cancelled) >= 5
    reference = app.run_sync(with_count(load(name), clocks, 2 * len(cancelled) + 10), trace=True)
    assert reference.status == "completed"
    assert cancelled == published(reference, *sink)[:len(cancelled)]  # cancellation truncates, never corrupts


def with_count(w, clocks, count):
    for n in w.nodes:
        if n.id in clocks:
            n.parameters["count"] = count
    return w
