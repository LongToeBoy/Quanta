"""Regression tests for bugs found in independent review."""
import time
from quanta.app import Quanta
from quanta.graph.validate import find_cycle
from quanta.sdk import Node, Output

from conftest import make_extension, wf


def test_fail_fast_reports_failed(app):
    r = app.run_sync(wf([("f", "fail")], []), fail_fast=True)
    assert r.status == "failed"


def test_no_stale_outputs_after_failure(app):
    class FailSecond(Node):
        identifier = "quanta.demo.test_fail_second"
        outputs = {"v": Output("core.float")}
        run_in_thread = False

        def process(self, inputs, ctx):
            if ctx.tick == 1:
                raise RuntimeError("tick1")
            return {"v": 1.0}

    app.nodes.register(FailSecond, owner="quanta.demo")
    r = app.run_sync(wf([("k", "quanta.timing.virtual_clock", {"count": 2}), ("f", "test_fail_second")],
                        [("k.tick", "f.@exec")]))
    assert r.status == "failed" and r.nodes["f"].executions == 1 and r.nodes["f"].failures == 1


def test_find_cycle_iterative_on_long_chain():
    n = 5000
    ids = [str(i) for i in range(n)]
    assert find_cycle(ids, [(ids[i], ids[i + 1]) for i in range(n - 1)]) is None
    assert find_cycle(ids, [(ids[i], ids[i + 1]) for i in range(n - 1)] + [(ids[-1], ids[0])]) is not None
    assert find_cycle(["a", "b", "c"], [("a", "b"), ("b", "c"), ("c", "b")]) == ["b", "c", "b"]


def test_preview_rollback_and_duplicate_ids(tmp_path):
    make_extension(tmp_path, "a1", "dup.x", "def register(api): pass\n")
    make_extension(tmp_path, "a2", "dup.x", "def register(api): pass\n")
    make_extension(tmp_path, "leak", "leak", """
from quanta.sdk import Node
def register(api):
    api.register_preview("core.event", lambda v: {"text": "LEAK"})
    class Bad(Node):
        identifier = "wrong.id"
    api.register_node(Bad)
""")
    q = Quanta([tmp_path], data_dir=tmp_path / ".q")
    q.load_extensions()
    assert q.extensions.records["leak"].status == "failed"
    assert q.types.get("core.event").preview is None
    assert q.extensions.records["dup.x"].status == "loaded"
    assert q.extensions.records["dup.x@a2"].status == "failed"
    assert q.extensions.versions() == {"dup.x": "0.1.0"}


# ----- timing review (d31bbb1) -----
import asyncio  # noqa: E402
import threading  # noqa: E402

import pytest  # noqa: E402

from quanta.engine import RunFinished  # noqa: E402
from quanta.sdk import Input  # noqa: E402

from test_timing import CLOCK, MODES, recorder  # noqa: E402


@pytest.mark.parametrize("mode", MODES)
def test_optional_input_is_not_released_early(app, mode):
    seen = recorder(app, "opt", {"a": Input("core.int"), "b": Input("core.int", optional=True)})
    w = wf([("k", CLOCK, {"count": 3}), ("fast", "counter"), ("one", "counter"), ("x", "test_opt")],
           [("k.tick", "fast.@exec"), ("fast.count", "x.a"), ("one.count", "x.b")])
    assert app.run_sync(w, mode=mode).status == "completed"
    assert [s["in"] for s in seen] == [{"a": 0, "b": 0}, {"a": 1, "b": 0}, {"a": 2, "b": 0}]


def test_teardown_waits_for_thread_after_cancel(app):
    log = []

    class Slow(Node):
        identifier = "quanta.demo.test_slow"
        outputs = {"v": Output("core.int")}
        run_in_thread = True

        def process(self, inputs, context):
            log.append("process start")
            threading.Event().wait(0.4)
            log.append("process end")
            return {"v": 1}

        def teardown(self, context):
            log.append("teardown")

    app.nodes.register(Slow, owner="quanta.demo")

    async def go():
        run = app.prepare(wf([("s", "test_slow")], []), mode="realtime")
        asyncio.get_running_loop().call_later(0.1, run.cancel)
        res = await run.execute()
        log.append(f"returned {res.status}")
        await run.close()

    asyncio.run(go())
    assert log == ["process start", "process end", "returned cancelled", "teardown"]


def test_boundary_with_auto_override_is_an_instantaneous_cycle(app):
    w = wf([("k", "constant", {"value": 1.0}), ("acc", "add"), ("d", "delay", {}, {"timing": {"auto": "any_new"}})],
           [("k.value", "acc.a"), ("d.value", "acc.b"), ("acc.result", "d.value")])
    rep = app.validate(w)
    assert "instantaneous_cycle" in [i.code for i in rep.errors()]


def test_deterministic_mode_never_reads_wall_clock(app):
    seen = recorder(app, "rec")
    w = wf([("k", "constant", {"value": 1.0}), ("r", "test_rec")], [("k.@done", "r.@exec")])
    app.run_sync(w, mode="deterministic")
    time.sleep(0.02)
    app.run_sync(w, mode="deterministic")
    assert len(seen) == 2 and seen[0]["time"] == seen[1]["time"]


@pytest.mark.parametrize("mode", MODES)
def test_failure_cancels_transitively(app, mode):
    w = wf([("f", "fail"), ("w1", "wait", {"seconds": 0.0}), ("w2", "wait", {"seconds": 0.0})],
           [("f.value", "w1.value"), ("w1.value", "w2.value")])
    res = app.run_sync(w, mode=mode)
    assert res.nodes["w1"].state == "cancelled"
    assert res.nodes["w2"].state == "cancelled" and "w1" in res.nodes["w2"].reason


def test_control_after_run_finished(app):
    run = app.prepare(wf([("m", "quanta.timing.manual_trigger")], []))
    asyncio.run(run.execute())
    run.cancel()  # no-op, never raises
    with pytest.raises(RunFinished):
        run.send_event("m", "@exec")
    errors = []

    def worker():
        try:
            run.cancel()
            run.send_event("m", "@exec")
        except RunFinished:
            errors.append("finished")

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert errors == ["finished"]


def test_send_event_before_execute_realtime(app):
    seen = recorder(app, "rec")
    w = wf([("m", "quanta.timing.manual_trigger"), ("r", "test_rec")], [("m.fired", "r.@exec")])
    run = app.prepare(w, mode="realtime")
    run.send_event("m", "@exec")
    res = asyncio.run(run.execute())
    assert res.status == "completed" and len(seen) == 1
