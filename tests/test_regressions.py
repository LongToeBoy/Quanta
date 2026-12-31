"""Regression tests for bugs found in independent review."""
import asyncio
import time

from quanta.app import Quanta
from quanta.graph.validate import find_cycle
from quanta.sdk import Input, Node, Output

from conftest import make_extension, wf


class _Delay(Node):
    inputs = {"value": Input("core.float")}
    outputs = {"value": Output("core.float")}
    stateful = True
    state_boundary = True

    def reset(self):
        self._held = 0.0

    def process(self, inputs, ctx):
        self._held = inputs["value"]
        return {}


def _register(app, cls, name):
    cls.identifier = f"quanta.demo.test_{name}"
    app.nodes.register(cls, owner="quanta.demo")
    return name


def test_state_boundary_emits_before_absorbing(app):
    class SlowEmit(_Delay):
        def emit(self, ctx):
            time.sleep(0.2)
            return {"value": self._held}
    t = _register(app, SlowEmit, "slow_emit")
    r = app.run_sync(wf([("c", "constant", {"value": 5.0}), ("d", f"test_{t}")], [("c.value", "d.value")]),
                     retain_all=True, ticks=2)
    assert r.output("d", "value") == 5.0  # tick 1 emits what tick 0 absorbed
    r = app.run_sync(wf([("c", "constant", {"value": 5.0}), ("d", f"test_{t}")], [("c.value", "d.value")]),
                     retain_all=True)
    assert r.output("d", "value") == 0.0


def test_setup_runs_once_for_state_boundary(app):
    calls = []

    class AsyncSetup(_Delay):
        def emit(self, ctx):
            return {"value": self._held}

        async def setup(self, ctx):
            calls.append("setup")
            await asyncio.sleep(0.05)
    t = _register(app, AsyncSetup, "async_setup")
    app.run_sync(wf([("c", "constant"), ("d", f"test_{t}")], [("c.value", "d.value")]), ticks=2)
    assert calls == ["setup"]


def test_failed_emit_state(app):
    class BadEmit(_Delay):
        run_in_thread = False

        def emit(self, ctx):
            raise RuntimeError("boom")
    t = _register(app, BadEmit, "bad_emit")
    r = app.run_sync(wf([("c", "constant"), ("d", f"test_{t}")], [("c.value", "d.value")]))
    assert r.status == "failed" and r.nodes["d"].state == "failed" and r.nodes["d"].error == "boom"


def test_fail_fast_reports_failed(app):
    r = app.run_sync(wf([("f", "fail")], []), fail_fast=True)
    assert r.status == "failed"


def test_no_stale_outputs_after_failure(app):
    class FailSecond(Node):
        outputs = {"v": Output("core.float")}
        run_in_thread = False

        def process(self, inputs, ctx):
            if ctx.tick == 1:
                raise RuntimeError("tick1")
            return {"v": 1.0}
    t = _register(app, FailSecond, "fail_second")
    r = app.run_sync(wf([("f", f"test_{t}")], []), ticks=2)
    assert r.status == "failed" and "f" not in r.outputs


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
