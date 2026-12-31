"""quanta.code: the Python Code node, its template generator and the trust gate."""
from __future__ import annotations

import json
import textwrap

import pytest

from quanta.engine import UntrustedCode
from quanta.sdk import parse_interface

from conftest import DEMO_EXTENSIONS, wf

CODE = "quanta.code.python"


def port(pid, name, direction="in", type="core.any", kind="data", **kw):
    d = {"id": pid, "name": name, "kind": kind, "direction": direction, **kw}
    if kind == "data":
        d["type"] = type
    return d


def node(nid, src, iface, **extra):
    return (nid, CODE, {"code": textwrap.dedent(src)}, {"interface": iface, **extra})


def run(app, w, **kw):
    return app.engine.run_sync(w, retain_all=True, trust_code=True, **kw)


ONE_IN_OUT = [port("i", "x", type="core.int"), port("o", "y", "out", "core.int")]
CLOCK = ("clk", "quanta.timing.virtual_clock", {"count": 4, "interval": 1.0})


def test_registered_in_programming_category(app):
    cls = app.nodes.get(CODE)
    assert cls.category == "Programming" and cls.display_name == "Python Code"
    spec = cls.parameters["code"]
    assert spec.control == "code" and spec.language == "python"
    assert app.extensions.records["quanta.code"].status == "loaded"


def test_default_node_runs(app):
    w = wf([("c", CODE, {})], [])
    assert run(app, w).outputs["c"]["result"] is None


def test_sync_code(app):
    w = wf([CLOCK, node("c", """
        def process(ctx, state, *, x):
            return {"y": x * 10}
        """, ONE_IN_OUT)], [("clk.index", "c.x")])
    res = run(app, w)
    assert res.outputs["c"]["y"] == 30 and res.nodes["c"].executions == 4


def test_async_code(app):
    w = wf([CLOCK, node("c", """
        import asyncio

        async def process(ctx, state, *, x):
            await asyncio.sleep(0)
            return {"y": x + 1}
        """, ONE_IN_OUT)], [("clk.index", "c.x")])
    assert run(app, w).outputs["c"]["y"] == 4


def test_state_persists_within_a_run_and_resets_between_runs(app):
    src = """
        def setup(state, ctx):
            state["total"] = 100

        def process(ctx, state, *, x):
            state["total"] += x
            return {"y": state["total"]}
        """
    w = wf([CLOCK, node("c", src, ONE_IN_OUT)], [("clk.index", "c.x")])
    assert run(app, w).outputs["c"]["y"] == 100 + 0 + 1 + 2 + 3
    assert run(app, w).outputs["c"]["y"] == 106  # a fresh namespace and state each run


def test_instances_have_separate_namespaces(app):
    src = """
        counter = 0

        def process(ctx, state, *, x):
            global counter
            counter += 1
            return {"y": counter}
        """
    w = wf([CLOCK, node("a", src, ONE_IN_OUT), node("b", src, ONE_IN_OUT)],
           [("clk.index", "a.x"), ("a.y", "b.x")])
    res = run(app, w)
    assert res.outputs["a"]["y"] == 4 and res.outputs["b"]["y"] == 4


def test_compiles_once_per_run(app):
    src = """
        loads = []
        loads.append(1)

        def process(ctx, state, *, x):
            return {"y": len(loads)}
        """
    w = wf([CLOCK, node("c", src, ONE_IN_OUT)], [("clk.index", "c.x")])
    assert run(app, w).outputs["c"]["y"] == 1


def test_teardown_runs(app, tmp_path):
    marker = tmp_path / "done.txt"
    src = f"""
        def process(ctx, state, *, x):
            state["last"] = x
            return {{"y": x}}

        def teardown(state, ctx):
            open({str(marker)!r}, "w").write(str(state["last"]))
        """
    w = wf([CLOCK, node("c", src, ONE_IN_OUT)], [("clk.index", "c.x")])
    run(app, w)
    assert marker.read_text() == "3"


def test_output_types_are_validated(app):
    w = wf([CLOCK, node("c", """
        def process(ctx, state, *, x):
            return {"y": "not an int"}
        """, ONE_IN_OUT)], [("clk.index", "c.x")])
    res = run(app, w)
    assert res.nodes["c"].failures >= 1 and "core.int" in res.nodes["c"].error


def test_undeclared_output_is_an_error(app):
    w = wf([CLOCK, node("c", """
        def process(ctx, state, *, x):
            return {"zzz": 1}
        """, ONE_IN_OUT)], [("clk.index", "c.x")])
    assert "undeclared output 'zzz'" in run(app, w).nodes["c"].error


def test_exceptions_carry_the_user_traceback(app):
    w = wf([CLOCK, node("c", """
        def helper(v):
            return 1 // (v - 3)

        def process(ctx, state, *, x):
            return {"y": helper(x)}
        """, ONE_IN_OUT)], [("clk.index", "c.x")])
    err = run(app, w).nodes["c"].error
    assert err.startswith("ZeroDivisionError")
    assert "line 6, in process" in err and "line 3, in helper" in err and "return 1 // (v - 3)" in err


def test_syntax_error_fails_setup(app):
    w = wf([CLOCK, node("c", "def process(ctx, state, *, x)\n    return 1\n", ONE_IN_OUT)], [("clk.index", "c.x")])
    res = run(app, w)
    assert res.status == "failed" or res.nodes["c"].error
    assert "SyntaxError" in (res.reason or "") + (res.nodes["c"].error or "")


def test_missing_process_is_reported(app):
    w = wf([CLOCK, node("c", "x = 1\n", ONE_IN_OUT)], [("clk.index", "c.x")])
    res = run(app, w)
    assert "must define a function 'process" in (res.reason or "") + (res.nodes["c"].error or "")


def test_optional_inputs_and_kwargs(app):
    iface = [port("a", "a", type="core.int"), port("b", "b", type="core.int", optional=True),
             port("o", "out", "out", "core.dict")]
    w = wf([CLOCK, node("c", """
        def process(ctx, state, **inputs):
            return {"out": dict(inputs)}
        """, iface)], [("clk.index", "c.a")])
    assert run(app, w).outputs["c"]["out"] == {"a": 3, "b": None}


def test_keyword_port_names(app):
    iface = [port("a", "class", type="core.int"), port("s", "state", type="core.int", optional=True),
             port("o", "y", "out", "core.int")]
    w = wf([CLOCK, node("c", """
        def process(ctx, state, *, class_, state_=None):
            return {"y": class_}
        """, iface)], [("clk.index", "c.class")])
    assert run(app, w).outputs["c"]["y"] == 3


def test_template_matches_interface_and_runs(app):
    cls = app.nodes.get(CODE)
    iface = [port("a", "price", type="core.float"), port("b", "label", type="core.string", optional=True),
             port("e", "reset", kind="event"), port("o", "result", "out", "core.any"),
             port("f", "alert", "out", kind="event")]
    ports, errs = parse_interface(iface, cls.dynamic_interface, lambda t: t in app.types)
    assert not errs
    src = cls.template(ports)["code"]
    compile(src, "<t>", "exec")
    assert "def process(ctx, state, *, price, label=None):" in src
    assert "'result': None" in src and "ctx.fire('alert', payload)" in src
    w = wf([("k", "constant", {"value": 1.5}), (
        "c", CODE, {"code": src}, {"interface": iface})], [("k.value", "c.price"), ("k.@done", "c.@exec")])
    assert app.validate(w).ok
    assert run(app, w).outputs["c"]["result"] is None


# ----- trust -----

def code_workflow():
    return wf([CLOCK, node("c", """
        def process(ctx, state, *, x):
            return {"y": x}
        """, ONE_IN_OUT)], [("clk.index", "c.x")])


def test_untrusted_code_is_refused(app):
    w = code_workflow()
    with pytest.raises(UntrustedCode) as ei:
        app.run_sync(w)
    assert ei.value.nodes == ["c"]
    assert app.untrusted_code(w) == ["c"]


def test_trust_is_per_content_and_persisted(app, tmp_path):
    from quanta.app import Quanta
    w = code_workflow()
    assert app.trust(w) == ["c"]
    assert app.run_sync(w).outputs["c"]["y"] == 3
    again = Quanta([DEMO_EXTENSIONS], data_dir=app.data_dir)
    again.load_extensions()
    assert again.untrusted_code(w) == []
    w.node("c").parameters["code"] += "\n# edited\n"
    assert again.untrusted_code(w) == ["c"]  # editing the code needs a new decision
    w.node("c").interface = [port("i", "x", type="core.any"), port("o", "y", "out", "core.int")]
    assert again.untrusted_code(w) == ["c"]


def test_disabled_and_untargeted_code_nodes_do_not_need_trust(app):
    w = code_workflow()
    w.node("c").disabled = True
    app.run_sync(w)
    w = wf([("k", "constant", {"value": 1.0}), ("d", "display"),
            node("c", "def process(ctx, state, **kw):\n    return None\n", [])], [("k.value", "d.value")])
    app.run_sync(w, targets=["d"])


def test_cli_requires_trust(app, tmp_path, monkeypatch, capsys):
    from quanta.cli import main
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "code.json"
    path.write_text(json.dumps(code_workflow().to_dict()), encoding="utf-8")
    ext = ["-e", str(DEMO_EXTENSIONS)]
    assert main([*ext, "run", str(path)]) == 3
    assert "not been trusted" in capsys.readouterr().err
    assert main([*ext, "run", str(path), "--trust"]) == 0
    assert main([*ext, "run", str(path)]) == 0  # remembered for this exact code


def test_server_trust_flow(app, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from quanta.server import create_app
    w = code_workflow().to_dict()
    with TestClient(create_app(app, tmp_path / "wf")) as c:
        r = c.post("/api/runs", json={"workflow": w})
        assert r.status_code == 403 and r.json()["untrusted"] == ["c"]
        assert c.post("/api/runs", json={"workflow": w, "options": {"trust_code": True}}).status_code == 400
        chk = c.post("/api/trust/check", json=w).json()
        assert [n["id"] for n in chk["untrusted"]] == ["c"] and "process" in chk["untrusted"][0]["parameters"]["code"]
        assert c.post("/api/trust", json={"workflow": w}).json()["trusted"] == ["c"]
        assert c.post("/api/runs", json={"workflow": w}).status_code == 200


def test_server_interface_and_template_endpoints(app, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from quanta.server import create_app
    w = code_workflow().to_dict()
    with TestClient(create_app(app, tmp_path / "wf")) as c:
        r = c.post(f"/api/nodes/{CODE}/template", json={"interface": ONE_IN_OUT}).json()
        assert "def process(ctx, state, *, x):" in r["parameters"]["code"]
        new = [port("i", "n", type="core.int"), ONE_IN_OUT[1]]
        r = c.post("/api/interface", json={"workflow": w, "node": "c", "interface": new}).json()
        assert r["applied"] and r["renamed"] == {"in:x": "n"}
        assert any(cn["target"]["port"] == "n" for cn in r["workflow"]["connections"])
        r = c.post("/api/interface", json={"workflow": w, "node": "c", "interface": [ONE_IN_OUT[1]]}).json()
        assert not r["applied"] and r["conflicts"][0]["reason"] == "removed"
        assert c.post("/api/interface", json={"workflow": w, "node": "clk", "interface": []}).status_code == 400
        ok = c.post("/api/check-connection", json={"source_type": "quanta.timing.virtual_clock", "source_port": "index",
                                                    "target_type": CODE, "target_port": "x",
                                                    "target_interface": ONE_IN_OUT}).json()
        assert ok["ok"]
