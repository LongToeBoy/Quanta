"""Regression tests for bugs found in independent review."""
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
