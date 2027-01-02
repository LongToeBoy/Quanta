"""Per-node automatic scheduling switch (NodeInstance.auto_run): off = no autonomous execution (no start at run, no
self-triggered run), but reaction to fresh upstream data and to explicit events is unchanged; on = the existing
policy; None (old files) = on. Cascades and dependency errors: test_reactive_scheduling.py."""
from conftest import wf

M = "quanta.math."


def _has(res, n, port):
    try:
        return res.output(n, port) is not None
    except KeyError:
        return False


def chain(a_extra, b_extra):
    return wf([("k1", "constant", {"value": 3.0}, a_extra), ("k2", "constant", {"value": 4.0}, a_extra),
               ("n", M + "add", {}, b_extra)], [("k1.value", "n.a"), ("k2.value", "n.b")])


def test_default_none_runs_as_before(app):
    w = chain({}, {})
    assert w.node("n").auto_run is None
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed" and res.output("n", "result") == 7.0


def test_downstream_off_still_runs_on_fresh_upstream_data(app):
    res = app.run_sync(chain({"auto_run": True}, {"auto_run": False}), retain_all=True)
    assert res.status == "completed" and res.output("k1", "value") == 3.0
    assert res.output("n", "result") == 7.0


def test_off_node_with_partial_upstream_data_waits_without_error(app):
    w = wf([("k1", "constant", {"value": 3.0}, {"auto_run": True}), ("k2", "constant", {"value": 4.0}, {"auto_run": False}),
            ("n", M + "add", {}, {"auto_run": False})], [("k1.value", "n.a"), ("k2.value", "n.b")])
    res = app.run_sync(w, retain_all=True)
    assert not _has(res, "n", "result") and res.nodes["n"].error is None


def test_source_off_prevents_start_and_is_persisted(app):
    w = chain({"auto_run": False}, {"auto_run": True})
    assert w.to_dict()["nodes"][0]["auto_run"] is False
    res = app.run_sync(w, retain_all=True)
    assert not _has(res, "n", "result") and not _has(res, "k1", "value")


import asyncio

import pytest


def _live(app, w, mode, steps):
    """Run until cancelled, apply `steps(run)` coroutine-style callbacks, return (result, run stats)."""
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


@pytest.mark.parametrize("mode", ["deterministic", "realtime"])
def test_toggling_never_reruns_consumed_data(app, mode):
    w = chain({}, {"auto_run": False})
    seen = {}

    async def steps(run):
        assert run.rt["n"].stats.executions == 1  # it ran when the upstream constants published
        run.set_auto_run("n", True)
        await asyncio.sleep(0.15)
        seen["after_on"] = run.rt["n"].stats.executions
        run.set_auto_run("n", False)
        run.set_auto_run("n", True)
        await asyncio.sleep(0.15)
        seen["after_toggle"] = run.rt["n"].stats.executions

    res = _live(app, w, mode, steps)
    assert seen == {"after_on": 1, "after_toggle": 1}  # consumed data never runs twice
    assert res.output("n", "result") == 7.0


@pytest.mark.parametrize("mode", ["deterministic", "realtime"])
def test_off_source_starts_once_when_turned_on_and_exec_still_works(app, mode):
    w = wf([("k", "constant", {"value": 5.0}, {"auto_run": False})], [])
    seen = {}

    async def steps(run):
        seen["before"] = run.rt["k"].stats.executions
        run.send_event("k", "@exec")
        await asyncio.sleep(0.15)
        seen["after_exec"] = run.rt["k"].stats.executions
        run.set_auto_run("k", True)
        await asyncio.sleep(0.15)
        seen["after_on"] = run.rt["k"].stats.executions

    _live(app, w, mode, steps)
    assert seen["before"] == 0 and seen["after_exec"] == 1 and seen["after_on"] == 2
