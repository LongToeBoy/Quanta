"""Core resource handles (ownership, validity, cleanup) and background streams."""
import copy
import pickle
import threading

import pytest

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Resource, ResourceClosed, resource_type

from conftest import wf


class Handle(Resource):
    kind = "test-handle"

    def __init__(self, log, label=""):
        super().__init__(label)
        self.log = log

    def _release(self):
        self.log.append(("release", self.label))


def _register(app, log, *, close_in_teardown=False):
    app.types.register(resource_type("quanta.demo.test_handle", Handle, "Test handle"))

    class Open(Node):
        identifier = "quanta.demo.test_open"
        outputs = {"handle": Output("quanta.demo.test_handle")}
        run_in_thread = False

        def process(self, inputs, ctx):
            self.h = ctx.own(Handle(log, ctx.node_id))
            return {"handle": self.h}

        def teardown(self, ctx):
            log.append(("teardown", ctx.node_id))
            if close_in_teardown and getattr(self, "h", None):
                self.h.close()

    class Use(Node):
        identifier = "quanta.demo.test_use"
        inputs = {"handle": Input("core.resource")}
        outputs = {"owner": Output("core.string")}

        def process(self, inputs, ctx):
            with inputs["handle"].use() as h:
                return {"owner": h.owner}

    class Close(Node):
        identifier = "quanta.demo.test_close"
        inputs = {"handle": Input("quanta.demo.test_handle")}
        outputs = {"handle": Output("quanta.demo.test_handle")}

        def process(self, inputs, ctx):
            inputs["handle"].close("closed by node")
            return {"handle": inputs["handle"]}

    for c in (Open, Use, Close):
        app.nodes.register(c, owner="quanta.demo")


def test_owned_resources_are_closed_after_teardown(app):
    log = []
    _register(app, log)
    res = app.run_sync(wf([("a", "test_open"), ("b", "test_open"), ("u", "test_use")], [("a.handle", "u.handle")]))
    assert res.status == "completed", res.reason
    assert res.output("u", "owner") == "a"  # the consumer does not become the owner
    # teardown first, then owned resources newest first
    assert log == [("teardown", "a"), ("teardown", "b"), ("release", "b"), ("release", "a")]


def test_closing_twice_releases_once(app):
    log = []
    _register(app, log, close_in_teardown=True)
    app.run_sync(wf([("a", "test_open")], []))
    assert log.count(("release", "a")) == 1


def test_closed_handle_fails_the_user(app):
    log = []
    _register(app, log)
    res = app.run_sync(wf([("a", "test_open"), ("c", "test_close"), ("u", "test_use")],
                          [("a.handle", "c.handle"), ("c.handle", "u.handle")]))
    assert res.nodes["u"].state == "failed"
    assert "closed by node" in res.nodes["u"].error
    assert log.count(("release", "a")) == 1


def test_handle_type_is_a_resource(app):
    log = []
    _register(app, log)
    assert app.types.check("quanta.demo.test_handle", "core.resource") is None
    rep = app.validate(wf([("a", "test_open"), ("u", "test_use")], [("a.handle", "u.handle")]))
    assert rep.ok, rep.issues


def test_resource_semantics():
    log = []
    h = Handle(log, "x")
    assert copy.copy(h) is h and copy.deepcopy([h])[0] is h
    with pytest.raises(TypeError):
        pickle.dumps(h)
    assert h.describe()["state"] == "open"
    assert h.close() is True and h.close() is False
    with pytest.raises(ResourceClosed):
        h.check()
    with pytest.raises(NodeError):
        with h.use():
            pass
    assert log == [("release", "x")]


def test_use_serializes_access():
    h = Handle([])
    inside, peak = [0], [0]

    def work():
        for _ in range(200):
            with h.use():
                inside[0] += 1
                peak[0] = max(peak[0], inside[0])
                inside[0] -= 1
    ts = [threading.Thread(target=work) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert peak[0] == 1


def _register_stream(app, n=5, fail_at=None):
    class Count(Node):
        identifier = "quanta.demo.test_stream"
        outputs = {"value": Output("core.int")}
        event_outputs = {"item": EventOutput()}
        streaming = True
        run_in_thread = False

        def process(self, inputs, ctx):
            async def body(s):
                for i in range(n):
                    if i == fail_at:
                        raise NodeError("stream broke")
                    await s.run_blocking(lambda: None)
                    await s.emit({"value": i}, {"item": i})
            ctx.stream(body)
            return {"value": -1}

    app.nodes.register(Count, owner="quanta.demo")


def test_stream_publishes_after_activation(app):
    _register_stream(app)
    seen = []

    class Rec(Node):
        identifier = "quanta.demo.test_rec"
        inputs = {"v": Input("core.int")}
        stateful = True
        run_in_thread = False

        def process(self, inputs, ctx):
            seen.append(inputs["v"])

    app.nodes.register(Rec, owner="quanta.demo")
    w = wf([("s", "test_stream"), ("r", "test_rec")], [("s.value", "r.v")])
    assert app.validate(w).ok
    res = app.run_sync(w)
    assert res.mode == "realtime" and res.status == "completed", res.reason
    assert seen == [-1, 0, 1, 2, 3, 4]


def test_stream_failure_fails_the_node(app):
    _register_stream(app, fail_at=2)
    res = app.run_sync(wf([("s", "test_stream")], []))
    assert res.nodes["s"].state == "failed" and "stream broke" in res.nodes["s"].error


def test_streaming_node_rejects_deterministic_mode(app):
    _register_stream(app)
    rep = app.validate(wf([("s", "test_stream")], [], settings={"timing": {"mode": "deterministic"}}))
    assert any(i.code == "nondeterministic_source" for i in rep.issues)
