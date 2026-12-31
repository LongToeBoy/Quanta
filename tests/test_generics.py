"""Generic ($T) ports, node aliases with migration, and the json/type parameter kinds."""
from __future__ import annotations

import pytest

from quanta.graph.model import Workflow
from quanta.sdk import Input, Node, Output, Parameter, ParameterError, TypeVar

from conftest import wf

M = "quanta.math."


def types_of(app, w, node):
    rep = app.validate(w)
    return rep, rep.port_types.get(node, {})


def test_int_plus_int_is_int_and_mixed_is_number(app):
    w = wf([("i", M + "int_constant", {"value": 2}), ("j", M + "int_constant", {"value": 3}), ("a", M + "add")],
           [("i.value", "a.a"), ("j.value", "a.b")])
    rep, t = types_of(app, w, "a")
    assert rep.ok and t == {"in:a": "core.int", "in:b": "core.int", "out:result": "core.int"}
    res = app.run_sync(w)
    assert res.status == "completed" and res.outputs["a"]["result"] == 5 and type(res.outputs["a"]["result"]) is int

    w = wf([("i", M + "int_constant"), ("f", M + "float_constant"), ("a", M + "add")],
           [("i.value", "a.a"), ("f.value", "a.b")])
    rep, t = types_of(app, w, "a")
    assert rep.ok and t["out:result"] == "core.number"


def test_binding_flows_through_chains_and_backwards(app):
    # int -> Add -> Abs -> Sample and Hold (unconstrained $T) -> int-only consumer
    w = wf([("i", M + "int_constant"), ("j", M + "int_constant"), ("a", M + "add"), ("abs", M + "abs"),
            ("h", "quanta.state.previous"), ("b", "quanta.binary.int_to_bytes")],
           [("i.value", "a.a"), ("j.value", "a.b"), ("a.result", "abs.value"), ("abs.result", "h.value"),
            ("h.value", "b.value")])
    rep = app.validate(w)
    assert rep.ok, rep.to_dict()
    assert rep.port_types["h"] == {"in:value": "core.int", "out:value": "core.int"}
    # a generic output feeding only a typed input learns the type from it
    w = wf([("p", "quanta.serialization.json_parse"), ("s", "quanta.string.constant"),
            ("b", "quanta.binary.int_to_bytes")], [("s.value", "p.text"), ("p.value", "b.value")])
    rep = app.validate(w)
    assert rep.ok, rep.to_dict()
    assert rep.port_types["p"]["out:value"] == "core.int"


def test_unbound_variable_takes_its_bound(app):
    w = wf([("a", M + "add")], [])
    rep = app.validate(w)
    assert rep.port_types["a"]["out:result"] == "core.number"


def test_bound_violation_is_reported(app):
    w = wf([("b", "quanta.logic.bool_constant"), ("acc", "quanta.state.accumulator")], [("b.value", "acc.value")])
    codes = app.validate(w).codes()
    assert codes & {"incompatible_connection", "type_variable"}


def test_type_parameter_fixes_the_variable(app):
    w = wf([("l", "quanta.collections.range"), ("g", "quanta.collections.get", {"item_type": "core.int"}),
            ("b", "quanta.binary.int_to_bytes")], [("l.list", "g.list"), ("g.item", "b.value")])
    rep = app.validate(w)
    assert rep.ok, rep.to_dict()
    assert rep.port_types["g"]["out:item"] == "core.int"
    w = wf([("l", "quanta.collections.range"), ("g", "quanta.collections.get", {"item_type": "core.string"}),
            ("b", "quanta.binary.int_to_bytes")], [("l.list", "g.list"), ("g.item", "b.value")])
    assert "incompatible_connection" in app.validate(w).codes()
    w = wf([("g", "quanta.collections.get", {"item_type": "no.such.type"})], [])
    assert "invalid_parameter" in app.validate(w).codes()
    w = wf([("acc", "quanta.state.accumulator")], [])  # no type parameter: still fine unconnected
    assert "invalid_parameter" not in app.validate(w).codes()


def test_json_parameter_validation():
    class J(Node):
        identifier = "t.j"
        outputs = {"v": Output("core.any")}
        parameters = {"v": Parameter("json", default={"a": [1, 2]})}

        def process(self, inputs, ctx):
            return {"v": self.parameters["v"]}

    assert J({}).parameters["v"] == {"a": [1, 2]}
    assert J({"v": [1, "x", None]}).parameters["v"] == [1, "x", None]
    for bad in (object(), {1: 2}, float("nan"), {"a": {1, 2}}):
        with pytest.raises(ParameterError):
            J({"v": bad})


def test_generic_class_definition_checks():
    class Bad(Node):
        identifier = "t.bad"
        inputs = {"a": Input("$U")}
        outputs = {"b": Output("core.any")}

        def process(self, inputs, ctx):
            return {}

    assert any("U" in e for e in Bad.definition_errors())

    class Good(Node):
        identifier = "t.good"
        type_vars = {"T": TypeVar("core.number")}
        inputs = {"a": Input("$T")}
        outputs = {"b": Output("$T")}

        def process(self, inputs, ctx):
            return {"b": inputs["a"]}

    assert Good.definition_errors() == []
    bound = Good.bind({"T": "core.int"})
    assert bound.inputs["a"].type == "core.int" and bound.outputs["b"].type == "core.int"
    assert Good.bind({"T": "core.int"}) is bound  # cached
    assert bound.identifier == "t.good"


def test_aliases_resolve_and_normalize(app):
    assert app.nodes.canonical("quanta.demo.add") == "quanta.math.add"
    assert app.nodes.canonical("quanta.timing.barrier") == "quanta.logic.event_and"
    assert app.nodes.canonical("quanta.math.add") == "quanta.math.add"
    assert app.nodes.get("quanta.demo.add") is app.nodes.get("quanta.math.add")
    w = wf([("c", "constant", {"value": 2.0}), ("a", "add", {"scale": 1.0}), ("d", "delay")],
           [("c.value", "a.a"), ("c.value", "a.b")])
    assert app.nodes.normalize(w) == 3
    assert [n.type for n in w.nodes] == ["quanta.math.float_constant", "quanta.math.add", "quanta.state.delay"]
    assert w.nodes[1].parameters == {}  # migrate dropped the neutral 'scale'


def test_failed_migration_is_reported_not_guessed(app):
    w = wf([("c", "constant"), ("a", "add", {"scale": 2.0})], [("c.value", "a.a"), ("c.value", "a.b")])
    rep = app.validate(w)
    assert "migration_failed" in rep.codes()
    msg = next(i.message for i in rep.issues if i.code == "migration_failed")
    assert "scale" in msg


def test_aliased_workflow_runs(app):
    w = wf([("c", "constant", {"value": 1.5}), ("a", "add"), ("m", "multiply"), ("t", "constant", {"value": 2.0})],
           [("c.value", "a.a"), ("c.value", "a.b"), ("a.result", "m.a"), ("t.value", "m.b")])
    res = app.run_sync(w)
    assert res.status == "completed" and res.outputs["m"]["result"] == 6.0


def test_generic_types_reach_the_server(app, tmp_path):
    from fastapi.testclient import TestClient
    from quanta.server.app import create_app
    c = TestClient(create_app(app, tmp_path / "wf"))
    w = wf([("i", M + "int_constant"), ("a", M + "add")], [("i.value", "a.a"), ("i.value", "a.b")])
    body = c.post("/api/validate", json=w.to_dict()).json()
    assert body["ok"] and body["port_types"]["a"]["out:result"] == "core.int"
    d = next(x for x in c.get("/api/nodes").json() if x["identifier"] == M + "add")
    assert "quanta.demo.add" in d.get("aliases", [])
    assert [tv["bound"] for tv in d["type_vars"]] == ["core.number"]
