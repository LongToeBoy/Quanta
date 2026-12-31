"""Per-instance (dynamic) node interfaces: resolution, validation, connections, editing, serialization."""
from __future__ import annotations

import pytest

from quanta.graph.interface import apply_interface
from quanta.graph.io import workflow_from_dict
from quanta.graph.validate import check_connection
from quanta.sdk import InterfaceError, Node, Output, parse_interface

from conftest import wf

CODE = "quanta.code.python"


def port(pid, name, direction="in", type="core.any", kind="data", **kw):
    d = {"id": pid, "name": name, "kind": kind, "direction": direction, **kw}
    if kind == "data":
        d["type"] = type
    return d


def code(src):
    return {"code": src}


ADD = "def process(ctx, state, *, a, b):\n    return {'sum': a + b}\n"
IFACE = [port("p1", "a", type="core.float"), port("p2", "b", type="core.float"),
         port("p3", "sum", "out", "core.float")]


class Fixed(Node):
    identifier = "test.fixed"
    outputs = {"v": Output("core.int")}

    def process(self, inputs, ctx):
        return {"v": 1}


def test_parse_interface_errors(app):
    known = lambda t: t in app.types  # noqa: E731
    _, errs = parse_interface([port("p1", "a"), port("p1", "b")], None, known)
    assert any("duplicate port id" in e for e in errs)
    _, errs = parse_interface([port("p1", "a"), port("p2", "a")], None, known)
    assert any("duplicate input name" in e for e in errs)
    _, errs = parse_interface([port("p1", "bad name")], None, known)
    assert errs
    _, errs = parse_interface([port("p1", "a", type="nope.type")], None, known)
    assert any("unknown type" in e for e in errs)
    _, errs = parse_interface([port("p1", "e", kind="event")], {"inputs": True}, known)
    assert any("does not allow" in e for e in errs)
    ports, errs = parse_interface([port("p1", "a", "in"), port("p2", "a", "out")], None, known)
    assert not errs and len(ports) == 2  # the same name is fine on opposite sides


def test_instance_interface_runs(app):
    w = wf([("x", "constant", {"value": 2.0}), ("y", "constant", {"value": 3.5}),
            ("c", CODE, code(ADD), {"interface": IFACE}), ("d", "display")],
           [("x.value", "c.a"), ("y.value", "c.b"), ("c.sum", "d.value")])
    assert app.validate(w).ok
    res = app.engine.run_sync(w, retain_all=True, trust_code=True)
    assert res.outputs["c"]["sum"] == 5.5


def test_specialized_classes_are_cached_and_isolated(app):
    base = app.nodes.get(CODE)
    a = app.nodes.instance_class(workflow_from_dict(
        {"nodes": [{"id": "c", "type": CODE, "interface": IFACE}]}).nodes[0])
    b = app.nodes.instance_class(workflow_from_dict(
        {"nodes": [{"id": "k", "type": CODE, "interface": IFACE}]}).nodes[0])
    assert a is b and a is not base and a.base_definition is base
    assert set(a.inputs) == {"a", "b"} and set(base.inputs) == {"x"}  # the class default is untouched


def test_validation_uses_instance_ports(app):
    w = wf([("x", "constant", {"value": 1.0}), ("c", CODE, code(ADD), {"interface": IFACE})], [("x.value", "c.a")])
    rep = app.validate(w)
    assert any(i.code == "unconnected_input" and i.port == "b" for i in rep.issues)
    w = wf([("x", "constant", {"value": 1.0}), ("c", CODE, code(ADD), {"interface": IFACE})],
           [("x.value", "c.x")])
    assert "incompatible_connection" in app.validate(w).codes()  # 'x' is not an input of this instance


def test_invalid_interface_is_reported(app):
    bad = [port("p1", "a"), port("p1", "b")]
    w = wf([("c", CODE, code(ADD), {"interface": bad})], [])
    assert "invalid_interface" in app.validate(w).codes()
    assert not app.validate(w).ok


def test_fixed_nodes_ignore_saved_interface_with_warning(app):
    w = wf([("k", "constant", {"value": 1.0}, {"interface": [port("p", "zzz")]})], [])
    rep = app.validate(w)
    assert rep.ok and "invalid_interface" in {i.code for i in rep.warnings()}


def test_check_connection_with_interfaces(app):
    assert check_connection("quanta.demo.constant", "value", CODE, "a", app.nodes, app.types,
                            target_interface=IFACE) is None
    assert "no input" in check_connection("quanta.demo.constant", "value", CODE, "zz", app.nodes, app.types,
                                          target_interface=IFACE)
    iface = [port("p1", "s", "out", "core.string")]
    assert check_connection(CODE, "s", "quanta.demo.add", "a", app.nodes, app.types, source_interface=iface)


def test_event_ports(app):
    src = ("def process(ctx, state, **inputs):\n"
           "    state['n'] = state.get('n', 0) + 1\n"
           "    ctx.fire('pulse')\n"
           "    return {'count': state['n']}\n")
    iface = [port("e", "go", kind="event"), port("o", "pulse", "out", kind="event"),
             port("c", "count", "out", "core.int")]
    w = wf([("clk", "quanta.timing.virtual_clock", {"count": 3, "interval": 1.0}),
            ("c", CODE, code(src), {"interface": iface}),
            ("ec", "quanta.timing.event_counter", {})],
           [("clk.tick", "c.go"), ("c.pulse", "ec.in")])
    res = app.engine.run_sync(w, retain_all=True, trust_code=True)
    assert res.outputs["c"]["count"] == 3 and res.outputs["ec"]["count"] == 3


def base_workflow():
    return wf([("x", "constant", {"value": 2.0}), ("y", "constant", {"value": 3.0}),
               ("c", CODE, code(ADD), {"interface": IFACE}), ("d", "display")],
              [("x.value", "c.a"), ("y.value", "c.b"), ("c.sum", "d.value")])


def test_rename_keeps_connections(app):
    w = base_workflow()
    new = [port("p1", "first", type="core.float"), IFACE[1], port("p3", "total", "out", "core.float")]
    ch = apply_interface(w, "c", new, app.nodes, app.types)
    assert ch.applied and not ch.conflicts
    assert ch.renamed == {"in:a": "first", "out:sum": "total"}
    ports = {(c.source.node, c.source.port, c.target.node, c.target.port) for c in ch.workflow.connections}
    assert ("x", "value", "c", "first") in ports and ("c", "total", "d", "value") in ports
    assert w.node("c").interface == IFACE  # the input workflow is not modified
    src = "def process(ctx, state, *, first, b):\n    return {'total': first * b}\n"
    ch.workflow.node("c").parameters["code"] = src
    assert app.engine.run_sync(ch.workflow, retain_all=True, trust_code=True).outputs["c"]["total"] == 6.0


def test_remove_requires_explicit_handling(app):
    w = base_workflow()
    new = [IFACE[0], IFACE[2]]  # drop input 'b'
    ch = apply_interface(w, "c", new, app.nodes, app.types)
    assert not ch.applied and [c.reason for c in ch.conflicts] == ["removed"]
    assert ch.workflow is w
    ch = apply_interface(w, "c", new, app.nodes, app.types, on_conflict="disconnect")
    assert ch.applied and len(ch.disconnected) == 1
    assert all(c.target.port != "b" for c in ch.workflow.connections)


def test_retype_requires_explicit_handling(app):
    w = base_workflow()
    new = [port("p1", "a", type="core.string"), IFACE[1], IFACE[2]]
    ch = apply_interface(w, "c", new, app.nodes, app.types)
    assert not ch.applied and ch.conflicts[0].reason == "retyped"
    new = [port("p1", "a", type="core.any"), IFACE[1], IFACE[2]]  # widening keeps the connection
    assert apply_interface(w, "c", new, app.nodes, app.types).applied


def test_kind_change_is_a_conflict(app):
    w = base_workflow()
    new = [port("p1", "a", kind="event"), IFACE[1], IFACE[2]]
    ch = apply_interface(w, "c", new, app.nodes, app.types)
    assert ch.conflicts and ch.conflicts[0].reason == "kind_changed"


def test_apply_interface_rejects_fixed_and_invalid(app):
    w = base_workflow()
    with pytest.raises(InterfaceError):
        apply_interface(w, "x", [port("p", "q")], app.nodes, app.types)
    with pytest.raises(InterfaceError):
        apply_interface(w, "c", [port("p", "a"), port("p", "b")], app.nodes, app.types)


def test_serialization_round_trip_and_backward_compat(app):
    w = base_workflow()
    data = w.to_dict()
    assert data["nodes"][2]["interface"] == IFACE
    assert "interface" not in data["nodes"][0]  # fixed nodes do not gain a null field
    again = workflow_from_dict(data)
    assert again.node("c").interface == IFACE
    legacy = wf([("c", CODE, {})], [])  # no interface: the class default ports apply
    assert set(app.nodes.instance_class(legacy.node("c")).inputs) == {"x"}


def test_describe_exposes_dynamic_interface(app):
    d = app.nodes.get(CODE).describe()
    assert d["dynamic_interface"]["inputs"] and d["has_template"] and d["flags"]["executes_code"]
    assert {p["name"] for p in d["default_interface"]} == {"x", "result"}
    assert app.nodes.get("quanta.demo.add").describe()["default_interface"] is None


def test_registry_rejects_bad_dynamic_keys(app):
    class Bad(Fixed):
        identifier = "test.bad"
        dynamic_interface = {"ports": True}
    assert any("dynamic_interface" in e for e in app.nodes.check(Bad, "test"))
