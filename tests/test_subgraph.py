"""Subgraphs: flattening, execution equivalence, editing helpers, composites, server endpoints."""
import pytest
from fastapi.testclient import TestClient

from quanta.engine import WorkflowInvalid
from quanta.graph import load_workflow
from quanta.graph.composites import add_composite
from quanta.graph.model import Workflow
from quanta.graph.subgraph import (SubgraphError, apply_subgraph_interface, convert_to_subgraph, expand_subgraph,
                                   flatten)
from quanta.sdk import EventInput, Input, Node
from quanta.server.app import create_app

from conftest import ROOT, wf

CLOCK = "quanta.timing.virtual_clock"


def wrap(app, w, ids, name="Inner"):
    nw, def_id, inst = convert_to_subgraph(w, ids, app.nodes, name=name)
    assert app.validate(nw).ok, app.validate(nw).to_dict()
    return nw, def_id, inst


def mapped(res, inst, ids):
    """Outputs/executions of a subgraph run keyed like the flat run."""
    def key(k):
        return k.split("/", 1)[1] if k.startswith(inst + "/") and k.split("/", 1)[1] in ids else k
    return ({key(k): v for k, v in res.outputs.items()},
            {key(k): v.executions for k, v in res.nodes.items()})


def assert_equivalent(app, w, ids, **opts):
    flat = app.run_sync(w, retain_all=True, trace=True, **opts)
    nw, _, inst = wrap(app, w, ids)
    sub = app.run_sync(nw, retain_all=True, trace=True, **opts)
    assert flat.status == sub.status == "completed", (flat.reason, sub.reason)
    f_out, f_exec = flat.outputs, {k: v.executions for k, v in flat.nodes.items()}
    s_out, s_exec = mapped(sub, inst, set(ids))
    assert s_out == f_out and s_exec == f_exec
    rename = lambda t: tuple(x.split("/", 1)[1] if isinstance(x, str) and x.startswith(inst + "/") else x for x in t)
    if flat.mode == "deterministic":
        assert sorted(map(repr, map(rename, sub.trace))) == sorted(map(repr, flat.trace))
    return flat, sub, nw


# ----- execution equivalence -----

def test_equivalence_clocked_arithmetic(app):
    w = wf([("k", CLOCK, {"count": 4}), ("a", "constant", {"value": 2.0}), ("b", "constant", {"value": 1.5}),
            ("s", "add"), ("d", "wait", {"seconds": 0.0})],
           [("k.tick", "a.@exec"), ("k.tick", "b.@exec"), ("a.value", "s.a"), ("b.value", "s.b"),
            ("s.result", "d.value")])
    flat, sub, _ = assert_equivalent(app, w, ["b", "s"])
    assert flat.output("s", "result") == 3.5


def test_equivalence_completion_chain(app):
    w = wf([("k", CLOCK, {"count": 3}), ("p", "counter"), ("q", "counter", {"start": 10})],
           [("k.tick", "p.@exec"), ("p.@done", "q.@exec")])
    flat, sub, nw = assert_equivalent(app, w, ["q"])
    assert flat.output("q", "count") == 12
    iface = next(iter(nw.subgraphs.values())).interface
    assert iface[0]["kind"] == "event"  # @done became an explicit event port, no implicit trigger


def test_equivalence_async_nodes(app):
    w = wf([("c", "constant", {"value": 2.0}), ("w1", "wait", {"seconds": 0.01}),
            ("w2", "wait", {"seconds": 0.01}), ("d", "wait", {"seconds": 0.0})],
           [("c.value", "w1.value"), ("w1.value", "w2.value"), ("w2.value", "d.value")])
    flat, sub, _ = assert_equivalent(app, w, ["w1", "w2"])
    assert sub.output("d", "value") == 2.0


def test_equivalence_feedback_loop_through_boundary(app):
    w = load_workflow(ROOT / "workflows" / "demo-feedback.json")
    for ids in (["acc"], ["prev"], ["inc", "acc"], ["acc", "prev"]):
        flat, sub, _ = assert_equivalent(app, w, ids)
        assert flat.output("acc", "result") == 6.0


def test_two_instances_have_independent_state(app):
    w = wf([("k", CLOCK, {"count": 3}), ("a", "counter", {"step": 1})], [("k.tick", "a.@exec")])
    nw, def_id, inst = wrap(app, w, ["a"], "Count")
    second = nw.model_copy(deep=True)
    node = second.node(inst).model_copy(update={"id": "count2"})
    second.nodes.append(node)
    second.connections.append(second.connections[0].model_copy(
        update={"id": "x", "target": second.connections[0].target.model_copy(update={"node": "count2"})}))
    res = app.run_sync(second, retain_all=True)
    assert res.output(f"{inst}/a", "count") == res.output("count2/a", "count") == 2
    assert res.nodes[f"{inst}/a"].executions == res.nodes["count2/a"].executions == 3
    again = app.run_sync(second, retain_all=True)
    assert again.output("count2/a", "count") == 2  # state resets between runs


def test_flatten_adds_no_nodes_or_connections(app):
    w = load_workflow(ROOT / "workflows" / "demo-feedback.json")
    nw, _, _ = wrap(app, w, ["inc", "acc"])
    flat = flatten(nw).workflow
    assert len(flat.nodes) == len(w.nodes) and len(flat.connections) == len(w.connections)
    pairs = lambda wf_: sorted((c.source.node.split("/")[-1], c.source.port, c.target.node.split("/")[-1],
                                c.target.port) for c in wf_.connections)
    assert pairs(flat) == pairs(w)


def test_nested_subgraphs(app):
    w = wf([("c", "constant", {"value": 3.0}), ("m", "multiply"), ("c2", "constant", {"value": 2.0}),
            ("d", "wait", {"seconds": 0.0})], [("c.value", "m.a"), ("c2.value", "m.b"), ("m.result", "d.value")])
    inner, d1, i1 = wrap(app, w, ["m"], "Mul")
    outer, d2, i2 = wrap(app, inner, [i1, "c2"], "Outer")
    assert outer.subgraphs[d2].node(i1).subgraph == d1
    res = app.run_sync(outer, retain_all=True)
    assert res.output("d", "value") == 6.0 and f"{i2}/{i1}/m" in res.nodes
    run = app.prepare(outer)
    assert run.composites[i2] == [f"{i2}/c2", f"{i2}/{i1}/m"] or set(run.composites[i2]) == {f"{i2}/c2", f"{i2}/{i1}/m"}


def test_targets_may_name_a_subgraph_instance(app):
    w = wf([("c", "constant", {"value": 1.0}), ("s", "add"), ("e", "constant", {"value": 9.0})],
           [("c.value", "s.a"), ("c.value", "s.b")])
    nw, _, inst = wrap(app, w, ["s"])
    res = app.run_sync(nw, targets=[inst])
    assert set(res.nodes) == {"c", f"{inst}/s"}


# ----- validation -----

def test_recursion_and_missing_definitions_are_errors(app):
    w = wf([("c", "constant", {"value": 1.0})], [])
    nw, def_id, inst = wrap(app, w, ["c"])
    nw.subgraphs[def_id].nodes.append(nw.node(inst).model_copy(update={"id": "self"}))
    rep = app.validate(nw)
    assert "recursive_subgraph" in rep.codes() and not rep.ok
    nw2 = Workflow.model_validate({"nodes": [{"id": "x", "type": "core.subgraph", "subgraph": "nope"}]})
    assert "missing_subgraph" in app.validate(nw2).codes()


def test_inner_issues_point_at_the_instance(app):
    w = wf([("c", "constant", {"value": 1.0}), ("s", "add")], [("c.value", "s.a"), ("c.value", "s.b")])
    nw, def_id, inst = wrap(app, w, ["s"])
    nw.connections = []  # the subgraph inputs are now unconnected
    rep = app.validate(nw)
    errs = [i for i in rep.errors() if i.code == "unconnected_input"]
    assert errs and all(i.node == inst and i.path == f"{inst}/s" for i in errs)


def test_control_ports_at_the_boundary_are_rejected(app):
    w = wf([("k", CLOCK, {"count": 1}), ("a", "counter")], [("k.tick", "a.@exec")])
    nw, def_id, inst = wrap(app, w, ["a"])
    nw.connections[0].target.port = "@exec"
    rep = app.validate(nw)
    assert any(i.code == "incompatible_connection" and i.port == "@exec" for i in rep.errors())


def test_interface_type_is_enforced(app):
    w = wf([("c", "constant", {"value": 1.0}), ("s", "add")], [("c.value", "s.a"), ("c.value", "s.b")])
    nw, def_id, inst = wrap(app, w, ["s"])
    for p in nw.subgraphs[def_id].interface:
        if p["direction"] == "in":
            p["type"] = "core.string"
    rep = app.validate(nw)
    assert any(i.code == "incompatible_connection" and i.subgraph == def_id for i in rep.errors())


def test_exposed_parameters(app):
    w = wf([("c", "constant", {"value": 1.0}), ("d", "wait", {"seconds": 0.0})], [("c.value", "d.value")])
    nw, def_id, inst = wrap(app, w, ["c"])
    nw.subgraphs[def_id].parameters = [{"name": "amount", "node": "c", "parameter": "value"}]
    nw.node(inst).parameters = {"amount": 4.0}
    assert app.run_sync(nw, retain_all=True).output("d", "value") == 4.0
    nw.node(inst).parameters = {"amount": "x"}
    assert "invalid_parameter" in app.validate(nw).codes()
    nw.node(inst).parameters = {"other": 1}
    assert "unknown_parameter" in app.validate(nw).codes()
    expanded = expand_subgraph(nw.model_copy(update={"nodes": [n.model_copy(update={"parameters": {"amount": 5.0}})
                                                               if n.id == inst else n for n in nw.nodes]}), inst)
    assert expanded.node("c").parameters["value"] == 5.0


def test_untrusted_code_inside_subgraph_blocks_the_run(app):
    code = "def process(ctx, state, *, x=None):\n    return {'result': 1}\n"
    w = wf([("p", "quanta.code.python", {"code": code}), ("d", "wait", {"seconds": 0.0})], [("p.result", "d.value")])
    nw, _, inst = wrap(app, w, ["p"])
    from quanta.engine import UntrustedCode
    with pytest.raises(UntrustedCode) as exc:
        app.run_sync(nw, retain_all=True)
    assert exc.value.nodes == [f"{inst}/p"]
    assert app.trust(nw) == [f"{inst}/p"]
    assert app.run_sync(nw, retain_all=True).output("d", "value") == 1


# ----- editing helpers -----

def test_convert_expand_round_trip(app):
    w = load_workflow(ROOT / "workflows" / "demo-feedback.json")
    nw, def_id, inst = wrap(app, w, ["inc", "acc"])
    assert {n.id for n in nw.nodes} == {"clock", "prev", "show", inst}
    back = expand_subgraph(nw, inst)
    assert not back.subgraphs
    assert {n.id for n in back.nodes} == {n.id for n in w.nodes}
    key = lambda x: sorted((c.source.node, c.source.port, c.target.node, c.target.port) for c in x.connections)
    assert key(back) == key(w)
    assert app.run_sync(back, retain_all=True).output("acc", "result") == 6.0


def test_convert_rejects_bad_selections(app):
    w = wf([("c", "constant")], [])
    with pytest.raises(SubgraphError):
        convert_to_subgraph(w, ["missing"], app.nodes)
    with pytest.raises(SubgraphError):
        convert_to_subgraph(w, [], app.nodes)


def test_convert_removes_nodes_from_visual_groups(app):
    w = wf([("c", "constant"), ("d", "wait", {"seconds": 0.0})], [("c.value", "d.value")],
           ui={"groups": [{"id": "g", "name": "G", "nodes": ["c", "d"]}]})
    nw, _, _ = wrap(app, w, ["c"])
    assert nw.ui["groups"][0]["nodes"] == ["d"]


def test_subgraph_interface_rename_and_remove(app):
    w = wf([("c", "constant", {"value": 2.0}), ("s", "add"), ("d", "wait", {"seconds": 0.0})],
           [("c.value", "s.a"), ("c.value", "s.b"), ("s.result", "d.value")])
    nw, def_id, inst = wrap(app, w, ["s"])
    iface = [dict(p) for p in nw.subgraphs[def_id].interface]
    out = next(p for p in iface if p["direction"] == "out")
    out["name"] = "total"
    ch = apply_subgraph_interface(nw, def_id, iface, app.nodes, app.types)
    assert ch.applied and ch.renamed == {"out:result": "total"}
    assert app.run_sync(ch.workflow, retain_all=True).output("d", "value") == 4.0
    fewer = [p for p in iface if p["direction"] == "in"]
    rej = apply_subgraph_interface(ch.workflow, def_id, fewer, app.nodes, app.types)
    assert not rej.applied and rej.conflicts[0]["reason"] == "removed" and rej.workflow is ch.workflow
    ok = apply_subgraph_interface(ch.workflow, def_id, fewer, app.nodes, app.types, on_conflict="disconnect")
    assert ok.applied and len(ok.workflow.connections) == len(ch.workflow.connections) - 1


def test_dynamic_node_interface_edit_inside_a_subgraph(app):
    from quanta.graph.interface import apply_interface
    code = "def process(ctx, state, *, x=None):\n    return {'result': 1}\n"
    w = wf([("p", "quanta.code.python", {"code": code}), ("d", "wait", {"seconds": 0.0})], [("p.result", "d.value")])
    nw, def_id, inst = wrap(app, w, ["p"])
    p = next(n for n in nw.subgraphs[def_id].nodes if n.id == "p")
    from quanta.sdk.interface import default_interface
    iface = [dict(x) for x in default_interface(app.nodes.get("quanta.code.python"))] if p.interface is None \
        else [dict(x) for x in p.interface]
    next(x for x in iface if x["direction"] == "out")["name"] = "answer"
    ch = apply_interface(nw, "p", iface, app.nodes, app.types, container=def_id)
    assert ch.applied, ch.conflicts
    inner = ch.workflow.subgraphs[def_id]
    assert any(c.source.node == "p" and c.source.port == "answer" for c in inner.connections)
    assert app.validate(ch.workflow).ok


def test_subgraph_round_trips_through_json(app, tmp_path):
    from quanta.graph import save_workflow
    w = load_workflow(ROOT / "workflows" / "demo-feedback.json")
    nw, _, _ = wrap(app, w, ["inc", "acc"])
    save_workflow(nw, tmp_path / "x.json")
    again = load_workflow(tmp_path / "x.json")
    assert again.to_dict() == nw.to_dict()
    assert "subgraphs" not in w.to_dict()  # workflows without subgraphs keep their old shape


# ----- composites -----

def test_composites_save_list_instantiate(app):
    w = wf([("c", "constant", {"value": 3.0}), ("m", "multiply"), ("d", "wait", {"seconds": 0.0})],
           [("c.value", "m.a"), ("c.value", "m.b"), ("m.result", "d.value")])
    nw, def_id, inst = wrap(app, w, ["m"], "Square")
    info = app.composites.save(nw, def_id, composite_id="square", version="1.0.0")
    assert info["id"] == "square" and [x["id"] for x in app.composites.list()] == ["square"]
    with pytest.raises(FileExistsError):
        app.composites.save(nw, def_id, composite_id="square", version="1.0.0")
    target = wf([("c", "constant", {"value": 5.0}), ("d", "wait", {"seconds": 0.0})], [])
    used, key, nid = app.composites.instantiate(target, "square")
    assert key == "square@1.0.0" and used.subgraphs[key].source == {"composite": "square", "version": "1.0.0"}
    port_in = next(p["name"] for p in used.subgraphs[key].interface if p["direction"] == "in")
    port_out = next(p["name"] for p in used.subgraphs[key].interface if p["direction"] == "out")
    used = Workflow.model_validate({**used.to_dict(), "connections": [
        {"source": {"node": "c", "port": "value"}, "target": {"node": nid, "port": port_in}},
        {"source": {"node": nid, "port": port_out}, "target": {"node": "d", "port": "value"}}]})
    assert app.run_sync(used, retain_all=True).output("d", "value") == 25.0


def test_composite_with_nested_definition_is_self_contained(app):
    w = wf([("c", "constant", {"value": 2.0}), ("m", "multiply"), ("d", "wait", {"seconds": 0.0})],
           [("c.value", "m.a"), ("c.value", "m.b"), ("m.result", "d.value")])
    inner, d1, i1 = wrap(app, w, ["m"], "Sq")
    outer, d2, i2 = wrap(app, inner, ["c", i1], "Four")
    app.composites.save(outer, d2, composite_id="four")
    used, key, nid = app.composites.instantiate(wf([("d", "wait", {"seconds": 0.0})], []), "four")
    assert len(used.subgraphs) == 2 and all(k.startswith("four@") for k in used.subgraphs)
    port_out = used.subgraphs[key].interface[0]["name"]
    used.connections = [type(outer.connections[0]).model_validate(
        {"source": {"node": nid, "port": port_out}, "target": {"node": "d", "port": "value"}})]
    assert app.run_sync(used, retain_all=True).output("d", "value") == 4.0


def test_composite_recursion_is_rejected(app):
    w = wf([("c", "constant")], [])
    nw, def_id, inst = wrap(app, w, ["c"])
    nw.subgraphs[def_id].nodes.append(nw.node(inst).model_copy(update={"id": "loop"}))
    with pytest.raises(SubgraphError, match="recursive"):
        app.composites.save(nw, def_id, composite_id="bad")
    good, gid, ginst = wrap(app, w, ["c"])
    app.composites.save(good, gid, composite_id="leaf")
    used, key, _ = app.composites.instantiate(wf([], []), "leaf")
    with pytest.raises(SubgraphError):
        app.composites.instantiate(used, "leaf", container=key)  # inside itself


# ----- server -----

def test_server_subgraph_endpoints(app, tmp_path):
    c = TestClient(create_app(app, tmp_path / "wf"))
    w = load_workflow(ROOT / "workflows" / "demo-feedback.json").to_dict()
    r = c.post("/api/subgraphs/convert", json={"workflow": w, "nodes": ["inc", "acc"], "name": "Step"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert c.post("/api/validate", json=body["workflow"]).json()["ok"]
    sg = body["workflow"]["subgraphs"][body["subgraph"]]
    iface = [dict(p) for p in sg["interface"]]
    for p in iface:
        if p["direction"] == "out":
            p["name"] = "sum"
    r2 = c.post("/api/subgraphs/interface", json={"workflow": body["workflow"], "subgraph": body["subgraph"],
                                                  "interface": iface})
    assert r2.status_code == 200 and r2.json()["applied"]
    r3 = c.post("/api/composites", json={"workflow": r2.json()["workflow"], "subgraph": body["subgraph"],
                                         "id": "step", "version": "0.1.0"})
    assert r3.status_code == 200, r3.text
    assert c.post("/api/composites", json={"workflow": r2.json()["workflow"], "subgraph": body["subgraph"],
                                           "id": "step", "version": "0.1.0"}).status_code == 409
    assert [x["id"] for x in c.get("/api/composites").json()] == ["step"]
    r4 = c.post("/api/composites/step/instantiate", json={"workflow": wf([], []).to_dict(), "position": [10, 20]})
    assert r4.status_code == 200 and r4.json()["subgraph"] == "step@0.1.0"
    assert c.post("/api/composites/nope/instantiate", json={"workflow": w}).status_code == 404
    r5 = c.post("/api/subgraphs/expand", json={"workflow": r2.json()["workflow"], "node": body["node"]})
    assert r5.status_code == 200 and "subgraphs" not in r5.json()["workflow"]
    assert c.post("/api/subgraphs/expand", json={"workflow": w, "node": "acc"}).status_code == 400
    assert c.delete("/api/composites/step/0.1.0").status_code == 200
    names = {d["identifier"] for d in c.get("/api/nodes").json() if d["flags"]["structural"]}
    assert names == {"core.subgraph", "core.group_input", "core.group_output"}


def test_check_connection_with_subgraph_interfaces(app, tmp_path):
    c = TestClient(create_app(app, tmp_path / "wf"))
    iface = [{"id": "i", "name": "x", "kind": "data", "direction": "in", "type": "core.float"}]
    ok = c.post("/api/check-connection", json={"source_type": "quanta.demo.constant", "source_port": "value",
                                               "target_type": "core.subgraph", "target_port": "x",
                                               "target_interface": iface}).json()
    assert ok["ok"], ok
    bad = c.post("/api/check-connection", json={"source_type": "quanta.demo.constant", "source_port": "value",
                                                "target_type": "core.subgraph", "target_port": "y",
                                                "target_interface": iface}).json()
    assert not bad["ok"]
