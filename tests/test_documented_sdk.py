"""Runs every file embedded in docs/EXTENSION_DEVELOPMENT.md and checks the documented results."""
from __future__ import annotations

import importlib.util
import inspect
import random
import re
import threading
from pathlib import Path

import pytest

import quanta.sdk
from quanta.app import Quanta
from quanta.engine import WorkflowInvalid
from quanta.graph.io import load_workflow
from quanta.sdk import Input, Node, NodeError, Output, Parameter, ParameterError

from conftest import DEMO_EXTENSIONS, ROOT, wf

DOC = ROOT / "docs" / "EXTENSION_DEVELOPMENT.md"
FILE_BLOCK = re.compile(r"<!-- file: (?P<path>[^ ]+) -->\n```[a-z]*\n(?P<body>.*?)\n```", re.S)

EXPECTED_FILES = {
    "acme-examples/quanta.toml", "acme-examples/__init__.py", "acme-examples/arithmetic.py",
    "acme-examples/random_tick.py", "acme-examples/counter.py", "acme-examples/asynchronous.py",
    "acme-examples/interval.py", "acme-examples/events.py", "acme-examples/resources.py",
    "acme-examples/tests/test_acme_examples.py",
    "acme-semver/quanta.toml", "acme-semver/__init__.py",
    "acme-licensed/quanta.toml", "acme-licensed/__init__.py",
    "workflows/divide.json", "workflows/random-on-tick.json", "workflows/counter.json",
    "workflows/countdown.json", "workflows/parallel.json", "workflows/interval.json",
    "workflows/window.json", "workflows/divide-by-zero.json", "workflows/history.json",
    "workflows/semver.json",
}


def documented_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for m in FILE_BLOCK.finditer(DOC.read_text(encoding="utf-8")):
        assert m["path"] not in files, f"{m['path']} is documented twice"
        files[m["path"]] = m["body"] + "\n"
    return files


@pytest.fixture
def docroot(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("ACME_LICENSE_SERVER", raising=False)
    root = tmp_path / "doc"
    for rel, body in documented_files().items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return root


@pytest.fixture
def q(docroot, tmp_path) -> Quanta:
    app = Quanta([DEMO_EXTENSIONS, docroot], data_dir=tmp_path / ".q")
    app.load_extensions()
    for ext in ("acme.examples", "acme.semver", "quanta.timing"):
        rec = app.extensions.records[ext]
        assert rec.status == "loaded", rec.traceback or rec.error
    return app


def run(q: Quanta, docroot: Path, name: str, **options):
    return q.run_sync(load_workflow(docroot / "workflows" / name), **options)


def test_document_embeds_exactly_the_expected_files():
    assert set(documented_files()) == EXPECTED_FILES


def test_documented_sdk_surface_matches_quanta_sdk():
    section = DOC.read_text(encoding="utf-8").split("## 14. SDK surface and stability", 1)[1]
    names = set()
    for row in re.findall(r"^\| (`.+?) \|", section, re.M):
        names.update(re.findall(r"`([A-Za-z_]+)`", row))
    assert names == set(quanta.sdk.__all__)
    assert quanta.sdk.ExecutionContext is quanta.sdk.ActivationContext


def test_examples_register_their_nodes_and_types(q):
    rec = q.extensions.records["acme.examples"]
    assert sorted(rec.nodes) == sorted(f"acme.examples.{n}" for n in (
        "number", "divide", "random_on_tick", "counter", "countdown", "slow_square", "make_interval",
        "interval_width", "window", "event_log", "history", "csv_writer"))
    assert rec.types == ["acme.examples.interval"]
    assert q.types.get("acme.examples.interval").owner == "acme.examples"
    for ident in rec.nodes + q.extensions.records["acme.semver"].nodes:
        assert q.nodes.get(ident).definition_errors() == []
    assert q.nodes.get("acme.examples.countdown").is_source()


def test_simple_arithmetic(q, docroot):
    res = run(q, docroot, "divide.json")
    assert res.status == "completed" and res.mode == "deterministic"
    assert res.output("div", "quotient") == 3.5


def test_clock_triggered_random_is_reproducible_when_seeded(q, docroot):
    rng = random.Random(42)
    expected = [rng.uniform(0.0, 10.0) for _ in range(5)][-1]
    first, second = run(q, docroot, "random-on-tick.json"), run(q, docroot, "random-on-tick.json")
    for res in (first, second):
        assert res.status == "completed" and res.mode == "deterministic"
        assert res.nodes["rnd"].executions == 5
        assert res.outputs["rnd"] == {"value": expected, "tick": 4}


def test_stateful_counter_restarts_every_run(q, docroot):
    for _ in range(2):
        res = run(q, docroot, "counter.json")
        assert res.status == "completed" and res.output("count", "count") == 8
    Counter = q.nodes.get("acme.examples.counter")
    node = Counter({"start": 1})
    node.set_parameter("step", 5)
    assert node.parameters["step"] == 5
    with pytest.raises(ParameterError):
        node.set_parameter("start", 2)


def test_async_source_and_process(q, docroot):
    res = run(q, docroot, "countdown.json")
    assert res.status == "completed" and res.mode == "deterministic"
    assert res.output("sq", "y") == 1
    assert res.nodes["sq"].executions == 3 and res.nodes["sq"].counters == {"squared": 3}
    assert res.nodes["down"].state == "completed"


def test_parallel_activations_in_realtime(q, docroot):
    res = run(q, docroot, "parallel.json")
    assert res.status == "completed" and res.mode == "realtime"
    assert res.nodes["sq"].executions == 4 and res.nodes["sq"].counters == {"squared": 4}


def test_custom_type(q, docroot):
    res = run(q, docroot, "interval.json")
    assert res.status == "completed" and res.output("width", "width") == 3.5
    produced = res.nodes["make"].outputs["interval"]
    assert produced["preview"] == {"kind": "text", "text": "[2, 5.5]"}
    assert produced["width"] == 3.5
    td = q.types.get("acme.examples.interval")
    value = td.deserialize(td.serialize(td.deserialize({"low": 1, "high": 2})))
    assert td.validator(value) and value.width == 1.0
    assert q.types.check("acme.examples.interval", "core.float") is not None


def test_custom_type_rejects_bad_parameters(q, docroot):
    w = load_workflow(docroot / "workflows" / "interval.json")
    w.node("make").parameters.update(low=3.0, high=1.0)
    res = q.run_sync(w)
    assert res.status == "failed" and res.nodes["make"].error == "low (3.0) is greater than high (1.0)"
    assert res.nodes["width"].state == "cancelled"


def test_custom_events(q, docroot):
    res = run(q, docroot, "window.json")
    assert res.status == "completed"
    assert res.output("log", "entries") == [
        {"event": "entered", "payload": 2.0, "tick": 2, "from": "win"},
        {"event": "left", "payload": 4.0, "tick": 4, "from": "win"},
    ]
    assert res.nodes["win"].executions == 6 and res.nodes["log"].executions == 2


def test_error_event_is_recorded(q, docroot):
    res = run(q, docroot, "divide-by-zero.json")
    assert res.status == "failed"
    assert res.nodes["div"].state == "failed" and res.nodes["div"].error == "division by zero"
    assert "NodeError" in res.nodes["div"].traceback
    assert res.output("log", "entries") == [
        {"event": "@error", "payload": "division by zero", "tick": None, "from": "div"}]


def test_resources_and_ownership(q, docroot, tmp_path, monkeypatch):
    seen = []

    class Keep(Node):
        identifier = "acme.examples.test_keep"
        inputs = {"values": Input("core.list")}
        run_in_thread = False

        def process(self, inputs, context):
            seen.append(inputs["values"])

    q.nodes.register(Keep, owner="acme.examples")
    w = load_workflow(docroot / "workflows" / "history.json")
    w = wf([(n.id, n.type, n.parameters) for n in w.nodes] + [("keep", "acme.examples.test_keep", {})],
           [(f"{c.source.node}.{c.source.port}", f"{c.target.node}.{c.target.port}") for c in w.connections]
           + [("hist.values", "keep.values")])
    monkeypatch.chdir(tmp_path)
    res = q.run_sync(w, retain_all=True)
    assert res.status == "completed"
    assert res.output("hist", "values") == (2.0, 3.0, 4.0)
    assert seen == [(0.0,), (0.0, 1.0), (0.0, 1.0, 2.0), (1.0, 2.0, 3.0), (2.0, 3.0, 4.0)]
    assert res.nodes["csv"].counters == {"rows": 5}
    rows = (tmp_path / "history.csv").read_text(encoding="utf-8").splitlines()
    assert rows == ["tick,value"] + [f"{i},{float(i)}" for i in range(5)]


def test_side_effect_nodes_are_refused_when_disallowed(q, docroot, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(WorkflowInvalid, match="side effects are not allowed"):
        run(q, docroot, "history.json", allow_side_effects=False)
    assert not (tmp_path / "history.csv").exists()


def test_csv_writer_teardown_survives_failed_setup(q, docroot, tmp_path):
    w = load_workflow(docroot / "workflows" / "history.json")
    w.node("csv").parameters["path"] = str(tmp_path / "missing-dir" / "out.csv")
    res = q.run_sync(w)
    assert res.status == "failed"
    assert res.nodes["csv"].reason == "setup failed"
    assert res.nodes["hist"].executions == 0


def test_external_package(q, docroot):
    res = run(q, docroot, "semver.json")
    assert res.status == "completed"
    assert res.outputs["check"] == {"major": 2, "prerelease": True, "matches": True}
    bad = load_workflow(docroot / "workflows" / "semver.json")
    bad.node("check").parameters["version"] = "not a version"
    res = q.run_sync(bad)
    assert res.status == "failed" and "not a version" in res.nodes["check"].error


def test_missing_python_package_prevents_import(docroot, tmp_path):
    manifest = docroot / "acme-semver" / "quanta.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(
        '"packaging>=23"', '"acme-surely-not-installed>=1"'), encoding="utf-8")
    app = Quanta([docroot], data_dir=tmp_path / ".q")
    app.load_extensions()
    rec = app.extensions.records["acme.semver"]
    assert rec.status == "missing_dependency" and "acme-surely-not-installed" in rec.error
    assert not rec.imported and "acme.semver.check" not in app.nodes


def test_system_prerequisites(docroot, tmp_path, monkeypatch):
    app = Quanta([docroot], data_dir=tmp_path / ".q1")
    app.load_extensions()
    rec = app.extensions.records["acme.licensed"]
    assert rec.status == "missing_dependency" and not rec.imported
    assert "Set ACME_LICENSE_SERVER" in rec.error and "ffmpeg" not in rec.error

    monkeypatch.setenv("ACME_LICENSE_SERVER", "licenses.example:7070")
    app = Quanta([docroot], data_dir=tmp_path / ".q2")
    app.load_extensions()
    assert app.extensions.records["acme.licensed"].status == "loaded"
    res = app.run_sync(wf([("srv", "acme.licensed.server", {})], []))
    assert res.output("srv", "address") == "licenses.example:7070"


def test_documented_extension_tests_pass(docroot, tmp_path):
    path = docroot / "acme-examples" / "tests" / "test_acme_examples.py"
    spec = importlib.util.spec_from_file_location("documented_acme_tests", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tests = [(n, f) for n, f in vars(module).items() if n.startswith("test_") and callable(f)]
    assert len(tests) == 2
    for i, (name, fn) in enumerate(tests):
        assert list(inspect.signature(fn).parameters) == ["tmp_path"], name
        target = tmp_path / f"t{i}"
        target.mkdir()
        fn(target)


def test_lifecycle_order_and_threads(q):
    calls = []

    class Probe(Node):
        identifier = "acme.examples.test_probe"
        outputs = {"v": Output("core.int")}
        stateful = True

        def setup(self, context):
            calls.append(("setup", context.cause, threading.get_ident()))
            self.setup_context = context

        def reset(self):
            calls.append(("reset",))

        def process(self, inputs, context):
            calls.append(("process", context.cause, threading.get_ident()))
            return {"v": 1}

        def teardown(self, context):
            calls.append(("teardown", context is self.setup_context))

    q.nodes.register(Probe, owner="acme.examples")
    res = q.run_sync(wf([("p", "acme.examples.test_probe", {})], []))
    assert res.status == "completed"
    assert [c[0] for c in calls] == ["setup", "reset", "process", "teardown"]
    setup, _, process, teardown = calls
    assert setup[1] == "setup" and process[1] == "start" and teardown == ("teardown", True)
    assert setup[2] == threading.get_ident() != process[2]


def test_failed_setup_still_tears_down_and_runs_nothing(q):
    calls = []

    class BadSetup(Node):
        identifier = "acme.examples.test_bad_setup"
        outputs = {"v": Output("core.int")}

        def setup(self, context):
            raise RuntimeError("no device")

        def process(self, inputs, context):
            calls.append("process")

        def teardown(self, context):
            calls.append("teardown")

    q.nodes.register(BadSetup, owner="acme.examples")
    res = q.run_sync(wf([("b", "acme.examples.test_bad_setup", {}), ("n", "acme.examples.number", {})], []))
    assert res.status == "failed"
    assert res.nodes["b"].reason == "setup failed" and res.nodes["b"].error == "no device"
    assert res.nodes["n"].executions == 0
    assert calls == ["teardown"]


def test_documented_output_mistakes_fail_the_activation(q):
    class WrongType(Node):
        identifier = "acme.examples.test_wrong_type"
        outputs = {"x": Output("core.float")}
        run_in_thread = False

        def process(self, inputs, context):
            return {"x": 1}

    class Undeclared(Node):
        identifier = "acme.examples.test_undeclared"
        outputs = {"x": Output("core.float")}
        run_in_thread = False

        def process(self, inputs, context):
            context.fire("nope")
            return {"x": 1.0}

    for cls in (WrongType, Undeclared):
        q.nodes.register(cls, owner="acme.examples")
    res = q.run_sync(wf([("w", "acme.examples.test_wrong_type", {}), ("u", "acme.examples.test_undeclared", {})], []))
    assert res.nodes["w"].error == "output 'x' produced int, which is not a valid 'core.float'"
    assert res.nodes["u"].error == "fired undeclared event output 'nope'"


def test_documented_registration_and_parameter_rules(q):
    with pytest.raises(ParameterError):
        Parameter("choice")
    with pytest.raises(ParameterError):
        Parameter("int", default=5, maximum=3)
    assert Parameter("float").validate(2) == 2.0
    assert Parameter("int").validate(3.0) == 3
    with pytest.raises(ParameterError):
        Parameter("float").validate(True)

    class Clash(Node):
        identifier = "acme.examples.test_clash"
        inputs = {"go": Input("core.int")}
        event_inputs = {"go": quanta.sdk.EventInput()}
        concurrent_safe = True
        stateful = True

        def process(self, inputs, context):
            raise NodeError("unused")

    errors = Clash.definition_errors()
    assert any("used for both data and events" in e for e in errors)
    assert any("stateful nodes cannot be concurrent_safe" in e for e in errors)
