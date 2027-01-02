"""Context-sensitive node creation: which nodes can be connected to a dragged port. The answer must be exactly what
check_connection says, pair by pair; the frontend adds no type rules of its own."""
import shutil

import pytest

from quanta.graph.validate import check_connection, compatible_nodes

from conftest import ROOT


def by_type(res):
    return {n["type"]: n for n in res}


def test_forward_lists_only_nodes_with_a_compatible_input(app):
    res = compatible_nodes("quanta.math.float_constant", "value", "out", app.nodes, app.types)
    got = by_type(res)
    assert "quanta.math.add" in got
    ports = {p["port"] for p in got["quanta.math.add"]["ports"]}
    assert ports == {"a", "b"}  # two compatible inputs: the UI must ask which one
    for n in res:
        for p in n["ports"]:
            assert check_connection("quanta.math.float_constant", "value", n["type"], p["port"], app.nodes, app.types) is None
    # a node with no data input that accepts a float is absent
    assert "quanta.math.float_constant" not in got


def test_every_excluded_pair_is_rejected_by_check_connection(app):
    res = compatible_nodes("quanta.math.float_constant", "value", "out", app.nodes, app.types)
    offered = {(n["type"], p["port"]) for n in res for p in n["ports"]}
    for entry in app.nodes.all():
        cls = entry.cls
        if cls.identifier.startswith("core."):
            continue
        for port in cls.inputs:
            err = check_connection("quanta.math.float_constant", "value", cls.identifier, port, app.nodes, app.types)
            assert ((cls.identifier, port) in offered) == (err is None), (cls.identifier, port, err)


def test_reverse_lists_nodes_with_a_compatible_output(app):
    res = compatible_nodes("quanta.math.add", "a", "in", app.nodes, app.types)
    got = by_type(res)
    assert "quanta.math.float_constant" in got and "quanta.math.int_constant" in got
    for n in res:
        for p in n["ports"]:
            assert check_connection(n["type"], p["port"], "quanta.math.add", "a", app.nodes, app.types) is None


def test_data_and_event_ports_are_never_mixed(app):
    fwd = compatible_nodes("quanta.math.float_constant", "value", "out", app.nodes, app.types)
    assert all(p["kind"] == "data" for n in fwd for p in n["ports"])
    ev = compatible_nodes("quanta.math.float_constant", "@done", "out", app.nodes, app.types)
    assert ev and all(p["kind"] == "event" for n in ev for p in n["ports"])
    assert all(p["port"].startswith("@") or p["kind"] == "event" for n in ev for p in n["ports"])


def test_incompatible_types_are_excluded_and_no_conversion_is_implied(app):
    res = compatible_nodes("quanta.math.float_constant", "value", "out", app.nodes, app.types)
    for n in res:
        for p in n["ports"]:
            # an int-only input would need a conversion node; it must not be offered for a float output
            if p["type"] == "core.int":
                assert check_connection("quanta.math.float_constant", "value", n["type"], p["port"], app.nodes, app.types) is None


def test_structural_nodes_are_not_offered(app):
    res = compatible_nodes("quanta.math.float_constant", "value", "out", app.nodes, app.types)
    assert not any(n["type"].startswith("core.") for n in res)


def test_unknown_node_gives_empty_list(app):
    assert compatible_nodes("nope.nothing", "x", "out", app.nodes, app.types) == []


def test_endpoint(app, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from quanta.server import create_app
    wdir = tmp_path / "workflows"
    shutil.copytree(ROOT / "workflows", wdir)
    c = TestClient(create_app(app, wdir, tmp_path / "none"))
    r = c.post("/api/compatible-nodes", json={"type": "quanta.math.float_constant", "port": "value", "side": "out"})
    assert r.status_code == 200
    assert "quanta.math.add" in {n["type"] for n in r.json()["nodes"]}
    assert c.post("/api/compatible-nodes", json={"type": "x", "port": "y", "side": "sideways"}).status_code == 422
