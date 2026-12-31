import json

import pytest

from quanta.graph import WorkflowFormatError, load_workflow, save_workflow, workflow_from_dict
from quanta.graph.validate import check_connection

from conftest import ROOT, wf


def test_roundtrip_preserves_unknown_fields(tmp_path):
    data = json.loads((ROOT / "workflows" / "demo-arithmetic.json").read_text())
    data["custom_top"] = {"keep": True}
    data["nodes"][0]["custom_node_field"] = 42
    data["nodes"][0]["parameters"]["mystery"] = "x"
    w = workflow_from_dict(data)
    p = tmp_path / "w.json"
    save_workflow(w, p)
    again = load_workflow(p)
    d = again.to_dict()
    assert d["custom_top"] == {"keep": True}
    assert d["nodes"][0]["custom_node_field"] == 42
    assert d["nodes"][0]["parameters"]["mystery"] == "x"
    assert len(again.connections) == 5


def test_future_schema_rejected():
    with pytest.raises(WorkflowFormatError, match="upgrade"):
        workflow_from_dict({"format": "quanta.workflow", "schema_version": 999})
    with pytest.raises(WorkflowFormatError):
        workflow_from_dict({"format": "something.else"})


def test_migration_chain(monkeypatch):
    import quanta.graph.io as io
    monkeypatch.setattr(io, "SCHEMA_VERSION", 2)
    monkeypatch.setitem(io.MIGRATIONS, 1, lambda d: {**d, "name": d["name"] + " (migrated)"})
    out = io.migrate({"format": "quanta.workflow", "schema_version": 1, "name": "w"})
    assert out["schema_version"] == 2 and out["name"] == "w (migrated)"


def test_valid_and_invalid_connections(app):
    assert check_connection("quanta.demo.constant", "value", "quanta.demo.add", "a", app.nodes, app.types) is None
    # Add is generic over core.number now: int is accepted, a non-number is not
    assert check_connection("quanta.demo.counter", "count", "quanta.demo.add", "a", app.nodes, app.types) is None
    assert check_connection("quanta.logic.bool_constant", "value", "quanta.demo.add", "a", app.nodes, app.types)
    assert check_connection("quanta.demo.counter", "count", "quanta.demo.display", "value", app.nodes, app.types) is None
    assert "no output" in check_connection("quanta.demo.add", "nope", "quanta.demo.add", "a", app.nodes, app.types)
    w = wf([("n", "counter"), ("a", "add"), ("c", "constant")], [("n.count", "a.a"), ("c.value", "a.b")])
    rep = app.validate(w)  # int + float: the generic Add binds $T to their join, core.number
    assert rep.ok and rep.port_types["a"]["out:result"] == "core.number"
    w = wf([("n", "quanta.logic.bool_constant"), ("a", "add"), ("c", "constant")], [("n.value", "a.a"), ("c.value", "a.b")])
    assert "incompatible_connection" in app.validate(w).codes()


def test_explicit_conversion_node_fixes_types(app):
    w = wf([("n", "counter"), ("f", "to_float"), ("c", "constant"), ("a", "add")],
           [("n.count", "f.value"), ("f.value", "a.a"), ("c.value", "a.b")])
    assert app.validate(w).ok


def test_structural_errors(app):
    w = wf([("a", "add"), ("a", "constant"), ("c", "constant", {"value": "not a number"})],
           [("c.value", "ghost.a")])
    codes = app.validate(w).codes()
    assert {"duplicate_node_id", "dangling_connection", "invalid_parameter", "unconnected_input"} <= codes


def test_multiple_connections_to_one_input(app):
    w = wf([("c1", "constant"), ("c2", "constant"), ("a", "add")],
           [("c1.value", "a.a"), ("c2.value", "a.a"), ("c2.value", "a.b")])
    assert "multiple_connections" in app.validate(w).codes()


def test_instantaneous_cycle_rejected(app):
    w = wf([("a", "add"), ("b", "add")], [("a.result", "b.a"), ("b.result", "a.a"), ("a.result", "a.b"),
                                          ("b.result", "b.b")])
    rep = app.validate(w)
    assert "instantaneous_cycle" in rep.codes()
    msg = next(i.message for i in rep.issues if i.code == "instantaneous_cycle")
    assert "->" in msg


def test_cycle_through_state_boundary_allowed(app):
    w = load_workflow(ROOT / "workflows" / "demo-feedback.json")
    assert app.validate(w).ok


def test_missing_extension_placeholder(app):
    w = wf([("c", "constant"), ("x", "vendor.fancy.node", {"alpha": 3}), ("d", "display")],
           [("c.value", "x.input"), ("x.out", "d.value")],
           requirements={"extensions": {"vendor.fancy": "2.0.0"}})
    rep = app.validate(w)
    missing = [i for i in rep.issues if i.code == "missing_definition"]
    assert len(missing) == 1 and "vendor.fancy" in missing[0].message
    assert "incompatible_connection" not in rep.codes()  # placeholders are not type-checked
    d = w.to_dict()
    assert d["nodes"][1]["parameters"] == {"alpha": 3} and len(d["connections"]) == 2


def test_requirements_stamped(app):
    w = wf([("c", "constant")], [])
    app.stamp_requirements(w)
    assert w.requirements.extensions == {"quanta.math": "0.1.0"}  # demo.constant is an alias
    assert w.nodes[0].version == "1.0.0"
