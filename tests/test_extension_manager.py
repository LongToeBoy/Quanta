"""Extension manager: planning, approval, installation, dependencies, lock file, removal."""
from __future__ import annotations

import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from quanta.app import Quanta
from quanta.extensions.lockfile import read_lock
from quanta.extensions.manifest import ManifestError, parse_manifest
from quanta.extensions.packages import Change, PackageBackend, Resolution, norm, parse_changes
from quanta.extensions.service import ApprovalRequired, ExtensionServiceError

from conftest import make_extension

OK = "def register(api):\n    pass\n"


class FakeBackend(PackageBackend):
    """In-memory package environment with a tiny resolver over a fake index."""
    name = "fake"

    def __init__(self, installed=None, index=None, requires=None):
        self.pkgs = {norm(k): v for k, v in (installed or {}).items()}
        self.index = {norm(k): v for k, v in (index or {}).items()}
        self.deps = {norm(k): v for k, v in (requires or {}).items()}
        self.fail_install = None
        self.extra_changes: list[Change] = []
        self.calls: list[tuple] = []

    def installed(self):
        return dict(self.pkgs)

    def requires(self):
        return dict(self.deps)

    def resolve(self, requirements, constraints):
        self.calls.append(("resolve", list(requirements), list(constraints)))
        changes = []
        for line in requirements:
            req = Requirement(line)
            name = norm(req.name)
            specs = [req.specifier] + [Requirement(c).specifier for c in constraints
                                       if norm(Requirement(c).name) == name]
            ok = [v for v in self.index.get(name, []) if all(s.contains(Version(v), prereleases=True) for s in specs)]
            if not ok:
                return Resolution(False, [], "", f"error: No solution found when resolving {line}")
            best = max(ok, key=Version)
            if self.pkgs.get(name) != best:
                changes.append(Change(name, self.pkgs.get(name), best))
        return Resolution(True, changes + list(self.extra_changes), "dry run")

    def install(self, requirements, constraints, log=None):
        self.calls.append(("install", list(requirements)))
        if self.fail_install:
            return Resolution(False, [], "boom output", self.fail_install)
        res = self.resolve(requirements, constraints)
        for c in res.changes:
            if c.new is None:
                self.pkgs.pop(norm(c.name), None)
            else:
                self.pkgs[norm(c.name)] = c.new
        if log:
            log("installed")
        return res

    def uninstall(self, names, log=None):
        self.calls.append(("uninstall", list(names)))
        changes = [Change(n, self.pkgs.pop(norm(n)), None) for n in names if norm(n) in self.pkgs]
        return Resolution(True, changes, "removed")


def new_app(tmp_path, backend, bundled=None):
    bundled = bundled or tmp_path / "bundled"
    bundled.mkdir(exist_ok=True)
    q = Quanta([bundled], data_dir=tmp_path / ".quanta", package_backend=backend)
    q.load_extensions()
    return q


def node_code(name: str) -> str:
    return textwrap.dedent(f"""
        from quanta.sdk import Node, Output

        class N(Node):
            identifier = "{name}"
            display_name = "N"
            outputs = {{"value": Output("core.float")}}

            def process(self, inputs, context):
                return {{"value": 1.0}}

        def register(api):
            api.register_node(N)
        """)


def install(app, source, **kw):
    plan = app.manager.plan(source if isinstance(source, dict) else {"kind": "local", "location": str(source)})
    assert plan["ok"], plan["errors"]
    job = app.manager.install(plan["token"], approve=True, background=False, **kw)
    return plan, job


@pytest.fixture
def backend():
    return FakeBackend(index={"fakepkg": ["1.0", "1.2", "2.0"], "otherpkg": ["0.5"]})


# ---------------------------------------------------------------- planning and approval
def test_plan_reads_manifest_without_running_code(tmp_path, backend):
    src = make_extension(tmp_path / "src", "boom", "test.boom", "raise RuntimeError('must not run')\n")
    app = new_app(tmp_path, backend)
    plan = app.manager.plan({"kind": "local", "location": str(src)})
    assert plan["ok"] and plan["root"] == "test.boom"
    assert [e["id"] for e in plan["extensions"]] == ["test.boom"]
    assert not any(k.startswith("quanta_ext_test_boom") for k in sys.modules)
    assert not (tmp_path / ".quanta" / "extensions" / "test.boom").exists()


def test_install_requires_explicit_approval(tmp_path, backend):
    src = make_extension(tmp_path / "src", "a", "test.a", OK, 'python_dependencies = ["fakepkg>=1.0"]\n')
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    with pytest.raises(ApprovalRequired):
        app.manager.install(plan["token"])
    with pytest.raises(ApprovalRequired):
        app.manager.install(plan["token"], approve="yes")
    assert backend.calls == [c for c in backend.calls if c[0] == "resolve"]  # nothing installed
    assert "test.a" not in app.extensions.active()


def test_missing_python_dependency_installed_then_loaded(tmp_path, backend):
    src = make_extension(tmp_path / "src", "a", "test.a", node_code("test.a.n"),
                         'python_dependencies = ["fakepkg>=1.0", "winonly ; sys_platform == \'nonexistent\'"]\n')
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    assert [r["requirement"] for r in plan["python"]["missing"]] == ["fakepkg>=1.0"]
    assert [r["requirement"] for r in plan["python"]["not_applicable"]] == ["winonly ; sys_platform == 'nonexistent'"]
    assert plan["python"]["changes"] == [{"name": "fakepkg", "from": None, "to": "2.0", "action": "install",
                                          "affects": []}]
    assert plan["restart_required"] is False
    job = app.manager.install(plan["token"], approve=True, background=False)
    assert job.status == "succeeded", job.error
    assert backend.pkgs["fakepkg"] == "2.0"
    assert app.extensions.active()["test.a"].status == "loaded"
    assert "test.a.n" in app.nodes
    assert [m for m in job.log if "loading" in m]
    lock = read_lock(tmp_path / ".quanta" / "extensions.lock.json")
    entry = lock["extensions"]["test.a"]
    assert entry["version"] == "0.1.0" and entry["location"] == "managed"
    assert entry["source"] == {"kind": "local", "location": str(src)}
    assert entry["python_dependencies"] == {"fakepkg": "2.0"}
    assert lock["packages"]["fakepkg"] == {"version": "2.0", "installed_for": ["test.a"]}


def test_loader_reports_missing_python_dependency(tmp_path):
    make_extension(tmp_path / "bundled", "a", "test.a", OK,
                   'python_dependencies = ["quanta-definitely-not-installed-xyz>=1"]\n')
    app = Quanta([tmp_path / "bundled"], data_dir=tmp_path / ".quanta")
    app.load_extensions()
    rec = app.extensions.active()["test.a"]
    assert rec.status == "missing_dependency"
    assert "quanta-definitely-not-installed-xyz>=1 (not installed)" in rec.error
    assert rec.imported is False


def test_incompatible_python_package_conflicts_with_enabled_extension(tmp_path):
    backend = FakeBackend(installed={"fakepkg": "1.0"}, index={"fakepkg": ["1.0", "2.0"]})
    make_extension(tmp_path / "bundled", "old", "test.old", OK, 'python_dependencies = ["fakepkg<2"]\n')
    src = make_extension(tmp_path / "src", "new", "test.new", OK, 'python_dependencies = ["fakepkg>=2"]\n')
    app = new_app(tmp_path, backend)
    assert app.extensions.active()["test.old"].status == "loaded"
    plan = app.manager.plan(str(src))
    assert [r["requirement"] for r in plan["python"]["incompatible"]] == ["fakepkg>=2"]
    assert plan["python"]["incompatible"][0]["installed"] == "1.0"
    assert not plan["ok"] and plan["conflicts"]
    assert "test.old" in plan["conflicts"][0]
    assert "fakepkg<2" in backend.calls[-1][2]  # the enabled extension's requirement constrained the resolve
    with pytest.raises(ExtensionServiceError, match="blocking"):
        app.manager.install(plan["token"], approve=True, background=False)
    assert backend.pkgs == {"fakepkg": "1.0"}


def test_transitive_downgrade_of_shared_package_is_a_conflict(tmp_path, backend):
    backend.pkgs["shared"] = "3.0"
    backend.deps["fakepkg"] = ["shared>=1"]
    make_extension(tmp_path / "bundled", "old", "test.old", OK, 'python_dependencies = ["shared"]\n')
    src = make_extension(tmp_path / "src", "new", "test.new", OK, 'python_dependencies = ["otherpkg"]\n')
    app = new_app(tmp_path, backend)
    backend.extra_changes = [Change("shared", "3.0", "2.0")]
    plan = app.manager.plan(str(src))
    assert not plan["ok"]
    assert any("shared would be downgraded" in c and "test.old" in c for c in plan["conflicts"])


def test_incompatible_core_and_extension_versions(tmp_path, backend):
    make_extension(tmp_path / "bundled", "base", "test.base", OK, version="1.0.0")
    src = make_extension(tmp_path / "src", "new", "test.new", OK,
                         'requires = { "test.base" = ">=2" }\n', version="0.1.0")
    (src / "quanta.toml").write_text((src / "quanta.toml").read_text().replace('quanta = ">=0.1"',
                                                                                 'quanta = ">=99"'))
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    assert not plan["ok"]
    assert any("requires QUANTA >=99" in e for e in plan["errors"])
    assert any("requires 'test.base' >=2, installed 1.0.0" in e for e in plan["errors"])
    dep = plan["extension_dependencies"][0]
    assert dep["status"] == "incompatible" and dep["installed_version"] == "1.0.0"
    assert plan["compatibility"][0]["quanta_ok"] is False


def test_upgrade_that_breaks_an_installed_dependent_is_refused(tmp_path, backend):
    make_extension(tmp_path / "bundled", "base", "test.base", OK, version="1.0.0")
    make_extension(tmp_path / "bundled", "user", "test.user", OK, 'requires = { "test.base" = "<2" }\n')
    src = make_extension(tmp_path / "src", "base", "test.base", OK, version="2.0.0")
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    assert not plan["ok"] and any("would break 'test.user'" in e for e in plan["errors"])


def test_missing_extension_dependency_without_source(tmp_path, backend):
    src = make_extension(tmp_path / "src", "a", "test.a", OK, 'requires = { "test.nowhere" = ">=1" }\n')
    plan = new_app(tmp_path, backend).manager.plan(str(src))
    assert not plan["ok"]
    assert plan["extension_dependencies"][0]["status"] == "missing"
    assert "not installed and has no source" in plan["errors"][0]


def test_optional_extension_dependencies_are_listed_not_installed(tmp_path, backend):
    make_extension(tmp_path / "bundled", "base", "test.base", OK)
    src = make_extension(tmp_path / "src", "a", "test.a", OK,
                         'optional_requires = { "test.base" = ">=0.1", "test.extra" = "" }\n')
    plan = new_app(tmp_path, backend).manager.plan(str(src))
    assert plan["ok"]
    assert {o["id"]: o["status"] for o in plan["optional"]} == {"test.base": "satisfied",
                                                                "test.extra": "not_installed"}
    assert [e["id"] for e in plan["extensions"]] == ["test.a"]


# ---------------------------------------------------------------- extension dependency graph
def chain(tmp_path):
    """test.a -> test.b -> test.c, found through relative source hints."""
    src = tmp_path / "src"
    make_extension(src, "c", "test.c", node_code("test.c.n"), 'python_dependencies = ["otherpkg"]\n')
    make_extension(src, "b", "test.b", OK, 'requires = { "test.c" = ">=0.1" }\n[extension.sources]\n"test.c" = "../c"\n')
    return make_extension(src, "a", "test.a", OK,
                          'requires = { "test.b" = "~=0.1" }\n[extension.sources]\n"test.b" = { path = "../b" }\n')


def test_transitive_extension_dependencies(tmp_path, backend):
    a = chain(tmp_path)
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(a))
    assert plan["ok"], plan["errors"]
    assert [e["id"] for e in plan["extensions"]] == ["test.a", "test.c", "test.b"]
    assert {d["id"]: d["status"] for d in plan["extension_dependencies"]} == {"test.b": "install", "test.c": "install"}
    assert [r["requirement"] for r in plan["python"]["missing"]] == ["otherpkg"]
    job = app.manager.install(plan["token"], approve=True, background=False)
    assert job.status == "succeeded", job.error
    act = app.extensions.active()
    assert all(act[i].status == "loaded" for i in ("test.a", "test.b", "test.c"))
    assert sorted(job.result["loaded"]) == ["test.a", "test.b", "test.c"]
    assert set(read_lock(app.manager.lock_path)["extensions"]) == {"test.a", "test.b", "test.c"}
    # an installed dependency is reused, not fetched again
    d = make_extension(tmp_path / "src2", "d", "test.d", OK, 'requires = { "test.c" = "" }\n')
    plan2 = app.manager.plan(str(d))
    assert plan2["extension_dependencies"][0]["status"] == "satisfied"
    assert [e["id"] for e in plan2["extensions"]] == ["test.d"]


def test_incompatible_source_hint_version(tmp_path, backend):
    src = tmp_path / "src"
    make_extension(src, "b", "test.b", OK, version="0.5.0")
    a = make_extension(src, "a", "test.a", OK, 'requires = { "test.b" = ">=1" }\n[extension.sources]\n"test.b" = "../b"\n')
    plan = new_app(tmp_path, backend).manager.plan(str(a))
    assert not plan["ok"]
    assert plan["extension_dependencies"][0] == dict(plan["extension_dependencies"][0], status="incompatible",
                                                     available_version="0.5.0")


def test_circular_dependency_in_plan(tmp_path, backend):
    src = tmp_path / "src"
    make_extension(src, "b", "test.b", OK, 'requires = { "test.a" = "" }\n[extension.sources]\n"test.a" = "../a"\n')
    a = make_extension(src, "a", "test.a", OK, 'requires = { "test.b" = "" }\n[extension.sources]\n"test.b" = "../b"\n')
    plan = new_app(tmp_path, backend).manager.plan(str(a))
    assert not plan["ok"]
    assert "circular extension dependency: test.a -> test.b -> test.a" in plan["errors"]


def test_circular_dependency_in_loader(tmp_path):
    make_extension(tmp_path / "bundled", "a", "test.a", OK, 'requires = { "test.b" = "" }\n')
    make_extension(tmp_path / "bundled", "b", "test.b", OK, 'requires = { "test.a" = "" }\n')
    make_extension(tmp_path / "bundled", "c", "test.c", OK)
    app = new_app(tmp_path, FakeBackend())
    act = app.extensions.active()
    assert act["test.a"].status == act["test.b"].status == "failed"
    assert "circular extension dependency" in act["test.a"].error
    assert act["test.c"].status == "loaded"


# ---------------------------------------------------------------- failures and rollback
def test_failed_package_installation_changes_nothing(tmp_path, backend):
    src = make_extension(tmp_path / "src", "a", "test.a", OK, 'python_dependencies = ["fakepkg"]\n')
    app = new_app(tmp_path, backend)
    backend.fail_install = "error: network unreachable"
    events = []
    app.engine.listeners.append(events.append)
    plan = app.manager.plan(str(src))
    job = app.manager.install(plan["token"], approve=True, background=False)
    assert job.status == "failed" and "network unreachable" in job.error
    assert not (tmp_path / ".quanta" / "extensions" / "test.a").exists()
    assert read_lock(app.manager.lock_path)["extensions"] == {}
    assert "test.a" not in app.extensions.active()
    assert events[-1]["type"] == "extension_job" and events[-1]["status"] == "failed"
    assert {e["stage"] for e in events} >= {"verify", "python", "failed"}
    with pytest.raises(ExtensionServiceError):  # a plan is single-use
        app.manager.install(plan["token"], approve=True, background=False)


def test_failed_file_copy_rolls_back(tmp_path, backend, monkeypatch):
    a = chain(tmp_path)
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(a))
    real = shutil.copytree
    calls = []

    def flaky(src, dst, *args, **kw):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(src, dst, *args, **kw)

    monkeypatch.setattr("quanta.extensions.service.shutil.copytree", flaky)
    job = app.manager.install(plan["token"], approve=True, background=False)
    assert job.status == "failed" and "disk full" in job.error
    assert "remain installed: otherpkg==0.5" in job.error  # packages cannot be rolled back; say so
    managed = tmp_path / ".quanta" / "extensions"
    assert [p.name for p in managed.iterdir()] == []
    assert read_lock(app.manager.lock_path)["extensions"] == {}


def test_failed_upgrade_restores_previous_copy(tmp_path, backend, monkeypatch):
    v1 = make_extension(tmp_path / "v1", "x", "test.x", OK, version="1.0.0")
    v2 = make_extension(tmp_path / "v2", "x", "test.x", OK, version="2.0.0")
    app = new_app(tmp_path, backend)
    install(app, v1)
    plan = app.manager.plan(str(v2))
    assert plan["extensions"][0]["action"] == "upgrade" and plan["restart_required"]
    monkeypatch.setattr("quanta.extensions.service.write_lock",
                        lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    job = app.manager.install(plan["token"], approve=True, background=False)
    assert job.status == "failed"
    text = (tmp_path / ".quanta" / "extensions" / "test.x" / "quanta.toml").read_text()
    assert 'version = "1.0.0"' in text


def test_plan_detects_environment_change_before_install(tmp_path, backend):
    src = make_extension(tmp_path / "src", "a", "test.a", OK, 'python_dependencies = ["fakepkg>=1"]\n')
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    backend.pkgs["fakepkg"] = "1.2"  # someone installed it meanwhile
    job = app.manager.install(plan["token"], approve=True, background=False)
    assert job.status == "failed" and "environment changed" in job.error
    assert ("install", ["fakepkg>=1"]) not in backend.calls


def test_bad_sources_are_reported(tmp_path, backend):
    app = new_app(tmp_path, backend)
    with pytest.raises(ExtensionServiceError, match="directory not found"):
        app.manager.plan(str(tmp_path / "nope"))
    (tmp_path / "empty").mkdir()
    with pytest.raises(ExtensionServiceError, match="no quanta.toml"):
        app.manager.plan(str(tmp_path / "empty"))
    with pytest.raises(ExtensionServiceError, match="subdir"):
        app.manager.plan({"kind": "local", "location": str(tmp_path), "subdir": "../x"})
    bad = make_extension(tmp_path / "src", "bad", "test.bad", OK, 'python_dependencies = ["not a req!!"]\n')
    with pytest.raises(ExtensionServiceError, match="PEP 508"):
        app.manager.plan(str(bad))
    assert list((tmp_path / ".quanta" / "staging").iterdir()) == []


# ---------------------------------------------------------------- enable, disable, removal
def test_disable_keeps_packages_and_respects_dependents(tmp_path, backend):
    a = chain(tmp_path)
    app = new_app(tmp_path, backend)
    install(app, a)
    pkgs = dict(backend.pkgs)
    with pytest.raises(ExtensionServiceError, match="test.a and test.b require 'test.c'") as err:
        app.manager.disable("test.c")
    assert sorted(err.value.detail["dependents"]) == ["test.a", "test.b"]
    out = app.manager.disable("test.c", cascade=True)
    assert sorted(out["disabled"]) == ["test.a", "test.b", "test.c"]
    assert backend.pkgs == pkgs and not [c for c in backend.calls if c[0] == "uninstall"]
    assert "test.c.n" not in app.nodes
    assert all(app.extensions.active()[i].status == "disabled" for i in ("test.a", "test.b", "test.c"))
    assert read_lock(app.manager.lock_path)["disabled"] == ["test.a", "test.b", "test.c"]
    # the disabled set survives a restart
    again = new_app(tmp_path, backend)
    assert again.extensions.active()["test.c"].status == "disabled"
    with pytest.raises(ExtensionServiceError, match="enable it first"):
        again.manager.enable("test.b")
    again.manager.enable("test.c")
    again.manager.enable("test.b")
    assert again.extensions.active()["test.b"].status == "loaded"
    assert "test.c.n" in again.nodes


def test_installing_enables_disabled_dependency(tmp_path, backend):
    make_extension(tmp_path / "bundled", "base", "test.base", OK)
    src = make_extension(tmp_path / "src", "a", "test.a", OK, 'requires = { "test.base" = "" }\n')
    app = new_app(tmp_path, backend)
    app.manager.disable("test.base")
    plan = app.manager.plan(str(src))
    assert plan["enable"] == ["test.base"] and plan["extension_dependencies"][0]["status"] == "enable"
    app.manager.install(plan["token"], approve=True, background=False)
    assert app.extensions.active()["test.a"].status == "loaded"
    assert app.extensions.active()["test.base"].status == "loaded"


def test_package_removal_is_separate_and_checked(tmp_path, backend):
    backend.pkgs["userpkg"] = "1.0"  # installed by the user, not by QUANTA
    s1 = make_extension(tmp_path / "s1", "a", "test.a", OK, 'python_dependencies = ["fakepkg"]\n')
    s2 = make_extension(tmp_path / "s2", "b", "test.b", OK, 'python_dependencies = ["fakepkg>=1"]\n')
    app = new_app(tmp_path, backend)
    install(app, s1)
    install(app, s2)
    info = app.manager.removable_packages()
    assert info["removable"] == []
    assert info["kept"][0]["name"] == "fakepkg" and info["kept"][0]["required_by"] == ["test.a", "test.b"]
    out = app.manager.uninstall("test.a")
    assert backend.pkgs["fakepkg"] == "2.0" and out["removable_packages"] == []  # test.b still needs it
    with pytest.raises(ExtensionServiceError, match="required by test.b"):
        app.manager.remove_packages(["fakepkg"], approve=True)
    app.manager.disable("test.b")  # disabled extensions still count as needing their packages
    assert app.manager.removable_packages()["removable"] == []
    app.manager.uninstall("test.b")
    assert [r["name"] for r in app.manager.removable_packages()["removable"]] == ["fakepkg"]
    with pytest.raises(ApprovalRequired):
        app.manager.remove_packages(["fakepkg"])
    with pytest.raises(ExtensionServiceError, match="not installed by QUANTA"):
        app.manager.remove_packages(["userpkg"], approve=True)
    assert app.manager.remove_packages(["FakePkg"], approve=True)["removed"] == ["fakepkg"]
    assert "fakepkg" not in backend.pkgs and backend.pkgs["userpkg"] == "1.0"
    assert read_lock(app.manager.lock_path)["packages"] == {}


def test_transitive_package_is_kept_while_needed(tmp_path, backend):
    backend.deps["fakepkg"] = ["otherpkg>=0.1"]
    s1 = make_extension(tmp_path / "s1", "a", "test.a", OK, 'python_dependencies = ["otherpkg"]\n')
    s2 = make_extension(tmp_path / "s2", "b", "test.b", OK, 'python_dependencies = ["fakepkg"]\n')
    app = new_app(tmp_path, backend)
    install(app, s1)
    install(app, s2)
    app.manager.uninstall("test.a")
    info = app.manager.removable_packages()
    assert info["removable"] == []
    assert {r["name"]: r["required_by"] for r in info["kept"]} == {"fakepkg": ["test.b"], "otherpkg": ["test.b"]}


def test_uninstall_refuses_bundled_and_required(tmp_path, backend):
    make_extension(tmp_path / "bundled", "base", "test.base", OK)
    app = new_app(tmp_path, backend)
    with pytest.raises(ExtensionServiceError, match="bundled"):
        app.manager.uninstall("test.base")
    a = chain(tmp_path)
    install(app, a)
    with pytest.raises(ExtensionServiceError, match="uninstall them first"):
        app.manager.uninstall("test.c")


# ---------------------------------------------------------------- system prerequisites
SYSTEM = '''
[[extension.system_dependencies]]
name = "Missing Tool"
kind = "executable"
check = "quanta-missing-tool-xyz"
url = "https://example.invalid/tool"
install = { windows = "winget install MissingTool", linux = "apt install missing-tool", macos = "brew install missing-tool" }

[[extension.system_dependencies]]
name = "Optional Lib"
kind = "env"
check = "QUANTA_TEST_UNSET_VARIABLE_XYZ"
optional = true
'''


def test_missing_system_prerequisite_is_reported_not_installed(tmp_path, backend):
    src = make_extension(tmp_path / "src", "a", "test.a", OK, SYSTEM)
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    assert plan["ok"]  # installable, but it will not load until the tool exists
    rows = {r["name"]: r for r in plan["system"]}
    assert rows["Missing Tool"]["status"] == "missing" and rows["Optional Lib"]["status"] == "missing"
    assert rows["Missing Tool"]["instructions"] in ("winget install MissingTool", "apt install missing-tool",
                                                    "brew install missing-tool")
    assert len([w for w in plan["warnings"] if "system prerequisite" in w]) == 1
    job = app.manager.install(plan["token"], approve=True, background=False)
    rec = app.extensions.active()["test.a"]
    assert rec.status == "missing_dependency" and rows["Missing Tool"]["instructions"] in rec.error
    assert rec.imported is False
    assert job.result["extensions"]["test.a"]["status"] == "missing_dependency"
    inv = {e["id"]: e for e in app.manager.inventory()["extensions"]}
    assert "retry" in inv["test.a"]["actions"]


# ---------------------------------------------------------------- restart, lock, sources
def test_upgrade_of_imported_extension_requires_restart(tmp_path, backend):
    v1 = make_extension(tmp_path / "v1", "x", "test.x", OK, version="1.0.0")
    v2 = make_extension(tmp_path / "v2", "x", "test.x", OK, version="2.0.0")
    app = new_app(tmp_path, backend)
    install(app, v1)
    plan, job = install(app, v2)
    assert plan["restart_required"] and job.result["restart_required"]
    assert app.extensions.active()["test.x"].manifest.version == "1.0.0"  # old code keeps running
    assert app.manager.inventory()["restart_required"]
    assert new_app(tmp_path, backend).extensions.active()["test.x"].manifest.version == "2.0.0"


def test_imported_package_change_requires_restart(tmp_path):
    import packaging
    backend = FakeBackend(installed={"packaging": packaging.__version__},
                          index={"packaging": [packaging.__version__, "999.0"]})
    src = make_extension(tmp_path / "src", "a", "test.a", OK, 'python_dependencies = ["packaging>=999"]\n')
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    if not plan["ok"]:  # the core constrains packaging; then it is a conflict instead
        assert plan["conflicts"]
    else:
        assert plan["restart_required"] and any("packaging" in r for r in plan["restart_reasons"])


def test_lock_and_freeze_record_reproducible_state(tmp_path, backend):
    a = chain(tmp_path)
    make_extension(tmp_path / "bundled", "base", "test.base", OK)
    app = new_app(tmp_path, backend)
    install(app, a)
    frozen = app.manager.freeze()
    assert frozen["format"] == 1 and frozen["quanta"]
    assert frozen["extensions"]["test.c"]["python_dependencies"] == {"otherpkg": "0.5"}
    assert frozen["extensions"]["test.b"]["requires"] == {"test.c": ">=0.1"}
    assert frozen["bundled"]["test.base"]["version"] == "0.1.0"
    assert frozen["environment"]["otherpkg"] == "0.5"


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_install_from_git_repository(tmp_path, backend):
    repo = tmp_path / "repo"
    make_extension(repo, "pkg", "test.git", node_code("test.git.n"), version="1.0.0")
    git("init", "-q", cwd=repo)
    git("add", ".", cwd=repo)
    git("commit", "-q", "-m", "v1", cwd=repo)
    git("tag", "v1", cwd=repo)
    (repo / "pkg" / "quanta.toml").write_text((repo / "pkg" / "quanta.toml").read_text().replace("1.0.0", "1.1.0"))
    git("commit", "-q", "-am", "v1.1", cwd=repo)
    app = new_app(tmp_path, backend)
    url = repo.as_uri()
    plan, job = install(app, {"kind": "git", "location": url, "ref": "v1", "subdir": "pkg"})
    assert job.status == "succeeded", job.error
    assert app.extensions.active()["test.git"].manifest.version == "1.0.0"
    entry = read_lock(app.manager.lock_path)["extensions"]["test.git"]
    assert entry["source"] == {"kind": "git", "location": url, "ref": "v1", "subdir": "pkg", "commit": entry["commit"]}
    assert len(entry["commit"]) == 40
    assert not (tmp_path / ".quanta" / "extensions" / "test.git" / ".git").exists()


def test_editable_install_is_linked_in_place(tmp_path, backend):
    src = make_extension(tmp_path / "src", "dev", "test.dev", OK)
    app = new_app(tmp_path, backend)
    plan, job = install(app, {"kind": "local", "location": str(src), "editable": True})
    rec = app.extensions.active()["test.dev"]
    assert rec.location == "linked" and rec.path == src and rec.status == "loaded"
    assert not (tmp_path / ".quanta" / "extensions" / "test.dev").exists()
    assert new_app(tmp_path, backend).extensions.active()["test.dev"].location == "linked"
    app.manager.uninstall("test.dev")
    assert src.exists() and "test.dev" not in app.extensions.active()


def test_installed_copy_shadows_bundled(tmp_path, backend):
    make_extension(tmp_path / "bundled", "x", "test.x", OK, version="1.0.0")
    src = make_extension(tmp_path / "src", "x", "test.x", OK, version="1.5.0")
    app = new_app(tmp_path, backend)
    plan = app.manager.plan(str(src))
    assert any("take precedence over the bundled" in w for w in plan["warnings"])
    app2 = new_app(tmp_path, backend)
    plan2 = app2.manager.plan(str(src))
    app2.manager.install(plan2["token"], approve=True, background=False)
    fresh = new_app(tmp_path, backend)
    recs = fresh.extensions.records
    assert recs["test.x"].location == "managed" and recs["test.x"].manifest.version == "1.5.0"
    shadow = [r for k, r in recs.items() if k != "test.x" and r.id == "test.x"]
    assert shadow and shadow[0].status == "shadowed"
    assert fresh.extensions.versions()["test.x"] == "1.5.0"
    fresh.manager.uninstall("test.x")  # the bundled copy takes over again
    assert fresh.extensions.active()["test.x"].manifest.version == "1.0.0"


# ---------------------------------------------------------------- parsing helpers
def test_parse_uv_changes():
    out = textwrap.dedent("""\
        Resolved 3 packages in 10ms
        Would uninstall 1 package
        Would install 2 packages
         - six==1.16.0
         + six==1.17.0
         + Foo_Bar[extra]==2.0
        """)
    got = {c.name: (c.old, c.new, c.action) for c in parse_changes(out)}
    assert got == {"six": ("1.16.0", "1.17.0", "upgrade"), "Foo_Bar[extra]": (None, "2.0", "install")}


def test_manifest_dependency_fields(tmp_path):
    m = parse_manifest({"extension": {
        "id": "test.m", "name": "M", "version": "1.0", "python": ">=3.10",
        "python_dependencies": ["numpy>=1.26 ; python_version >= '3.10'"],
        "requires": {"test.base": ">=1"}, "optional_requires": {"test.opt": ""},
        "sources": {"test.base": "https://example.invalid/base.git", "test.opt": "../opt"},
        "system_dependencies": {"ffmpeg": {"kind": "executable", "install": {"default": "see docs"}}},
    }}, tmp_path)
    assert m.sources["test.base"].git and m.sources["test.opt"].path == "../opt"
    assert m.system_dependencies[0].name == "ffmpeg" and m.system_dependencies[0].instructions("linux") == "see docs"
    for bad in ({"requires": {"test.m": ""}}, {"requires": {"x.y": ">=1"}, "optional_requires": {"x.y": ""}},
                {"system_dependencies": [{"name": "t", "kind": "magic"}]}, {"requires": {"x.y": "not a spec"}}):
        with pytest.raises(ManifestError):
            parse_manifest({"extension": {"id": "test.m", "name": "M", "version": "1.0", **bad}}, tmp_path)


# ---------------------------------------------------------------- HTTP API
def test_server_install_flow(tmp_path, backend):
    pytest.importorskip("fastapi")
    import time
    from fastapi.testclient import TestClient
    from quanta.server import create_app

    src = make_extension(tmp_path / "src", "a", "test.a", node_code("test.a.n"), 'python_dependencies = ["fakepkg"]\n')
    app = new_app(tmp_path, backend)
    with TestClient(create_app(app, tmp_path / "wf")) as c:
        bad = c.post("/api/extensions/plan", json={"location": str(tmp_path / "missing")})
        assert bad.status_code == 400 and "directory not found" in bad.json()["detail"]["message"]
        plan = c.post("/api/extensions/plan", json={"location": str(src)}).json()
        assert plan["ok"] and plan["python"]["missing"][0]["requirement"] == "fakepkg"
        refused = c.post("/api/extensions/install", json={"token": plan["token"]})
        assert refused.status_code == 403
        assert c.post("/api/extensions/install", json={"token": plan["token"]},
                      headers={"origin": "https://evil.example"}).status_code == 403
        with c.websocket_connect("/api/ws") as ws:
            assert ws.receive_json()["type"] == "hello"
            job = c.post("/api/extensions/install", json={"token": plan["token"], "approve": True}).json()
            stages = []
            while True:
                ev = ws.receive_json()
                if ev["type"] == "extension_job":
                    stages.append(ev["stage"])
                    if ev["status"] != "running":
                        break
        assert stages[-1] == "done"
        for _ in range(50):
            got = c.get(f"/api/extensions/jobs/{job['job_id']}").json()
            if got["status"] != "running":
                break
            time.sleep(0.05)
        assert got["status"] == "succeeded", got
        assert "test.a.n" in {n["identifier"] for n in c.get("/api/nodes").json()}
        inv = {e["id"]: e for e in c.get("/api/extensions").json()["extensions"]}
        assert inv["test.a"]["dependencies"]["python"][0]["status"] == "satisfied"
        assert inv["test.a"]["actions"] == ["disable", "uninstall"]
        assert c.post("/api/extensions/test.a/disable").json()["disabled"] == ["test.a"]
        assert "test.a.n" not in {n["identifier"] for n in c.get("/api/nodes").json()}
        assert c.post("/api/extensions/test.a/enable").json()["extension"]["status"] == "loaded"
        assert c.post("/api/extensions/test.a/uninstall").status_code == 200
        rem = c.get("/api/packages/removable").json()
        assert [r["name"] for r in rem["removable"]] == ["fakepkg"]
        assert c.post("/api/packages/remove", json={"names": ["fakepkg"]}).status_code == 403
        assert c.post("/api/packages/remove", json={"names": ["fakepkg"], "approve": True}).json()["removed"] == ["fakepkg"]
        assert c.get("/api/extensions/lock").json()["format"] == 1


# ---------------------------------------------------------------- installing missing dependencies in place
def bundled_with_missing(tmp_path, deps='["fakepkg>=1.0"]', code=None):
    make_extension(tmp_path / "bundled", "a", "test.a", code or node_code("test.a.n"),
                   f"python_dependencies = {deps}\n")


def test_install_deps_installs_manifest_packages_and_loads(tmp_path, backend):
    bundled_with_missing(tmp_path)
    app = new_app(tmp_path, backend)
    assert app.extensions.active()["test.a"].status == "missing_dependency"
    inv = {e["id"]: e for e in app.manager.inventory()["extensions"]}
    assert inv["test.a"]["installable_python"] == ["fakepkg>=1.0"]
    job = app.manager.install_dependencies("test.a", approve=True, background=False)
    assert job.status == "succeeded", job.error
    assert job.kind == "install_deps" and job.extension == "test.a"
    assert backend.pkgs["fakepkg"] == "2.0"
    assert ("install", ["fakepkg>=1.0"]) in backend.calls
    assert app.extensions.active()["test.a"].status == "loaded"
    assert "test.a.n" in app.nodes
    assert job.result["restart_required"] is False and job.result["extension"]["status"] == "loaded"
    assert read_lock(tmp_path / ".quanta" / "extensions.lock.json")["packages"]["fakepkg"]["installed_for"] == ["test.a"]


def test_install_deps_requires_approval_and_something_missing(tmp_path, backend):
    bundled_with_missing(tmp_path)
    app = new_app(tmp_path, backend)
    with pytest.raises(ApprovalRequired):
        app.manager.install_dependencies("test.a")
    with pytest.raises(ExtensionServiceError, match="not installed"):
        app.manager.install_dependencies("nope", approve=True)
    assert not [c for c in backend.calls if c[0] == "install"]
    app.manager.install_dependencies("test.a", approve=True, background=False)
    with pytest.raises(ExtensionServiceError, match="no missing"):
        app.manager.install_dependencies("test.a", approve=True)


def test_install_deps_without_uv_is_plain(tmp_path, backend):
    bundled_with_missing(tmp_path)
    app = new_app(tmp_path, backend)
    backend.available = lambda: "uv was not found"
    with pytest.raises(ExtensionServiceError) as e:
        app.manager.install_dependencies("test.a", approve=True)
    assert "uv" in str(e.value) and e.value.detail["error_kind"] == "no_uv"
    assert app.manager._mutex.acquire(blocking=False)  # lock was not left held
    app.manager._mutex.release()


def test_install_deps_conflict_is_explained_with_raw_log(tmp_path):
    backend = FakeBackend(installed={"fakepkg": "1.0"}, index={"fakepkg": ["1.0", "2.0"]})
    make_extension(tmp_path / "bundled", "a", "test.a", OK, 'python_dependencies = ["fakepkg==1.0"]\n')
    make_extension(tmp_path / "bundled", "b", "test.b", OK, 'python_dependencies = ["fakepkg>=2.0"]\n')
    app = new_app(tmp_path, backend)
    assert app.extensions.active()["test.a"].status == "loaded"
    job = app.manager.install_dependencies("test.b", approve=True, background=False)
    assert job.status == "failed" and job.error_kind == "conflict"
    assert "cannot be installed together" in job.error
    assert any("No solution found" in line for line in job.log)
    assert backend.pkgs["fakepkg"] == "1.0"


def test_install_deps_network_failure(tmp_path, backend):
    bundled_with_missing(tmp_path)
    app = new_app(tmp_path, backend)
    backend.fail_install = "error: Failed to fetch: https://pypi.org/simple/fakepkg/ (dns error)"
    job = app.manager.install_dependencies("test.a", approve=True, background=False)
    assert job.status == "failed" and job.error_kind == "no_network"
    assert "internet connection" in job.error and "boom output" in "\n".join(job.log)
    assert app.extensions.active()["test.a"].status == "missing_dependency"


def test_install_deps_upgrading_imported_package_needs_restart(tmp_path):
    import packaging
    backend = FakeBackend(installed={"packaging": "0.0.1"}, index={"packaging": [packaging.__version__]})
    make_extension(tmp_path / "bundled", "a", "test.a", OK, 'python_dependencies = ["packaging>=1"]\n')
    app = new_app(tmp_path, backend)
    job = app.manager.install_dependencies("test.a", approve=True, background=False)
    assert job.status == "succeeded", job.error
    assert job.result["restart_required"] is True
    assert app.manager.inventory()["restart_required"] is True


def test_install_deps_ignores_unrelated_and_inapplicable_requirements(tmp_path, backend):
    bundled_with_missing(tmp_path, '["fakepkg", "winonly ; sys_platform == \'nonexistent\'"]')
    app = new_app(tmp_path, backend)
    assert app.manager.missing_requirements("test.a") == ["fakepkg"]


def test_server_install_deps_endpoint(tmp_path, backend):
    pytest.importorskip("fastapi")
    import time
    from fastapi.testclient import TestClient
    from quanta.server import create_app

    bundled_with_missing(tmp_path)
    app = new_app(tmp_path, backend)
    with TestClient(create_app(app, tmp_path / "wf")) as c:
        assert c.post("/api/extensions/test.a/install-deps", json={}).status_code == 403
        assert c.post("/api/extensions/nope/install-deps", json={"approve": True}).status_code == 400
        job = c.post("/api/extensions/test.a/install-deps", json={"approve": True}).json()
        assert job["kind"] == "install_deps"
        for _ in range(100):
            got = c.get(f"/api/extensions/jobs/{job['job_id']}").json()
            if got["status"] != "running":
                break
            time.sleep(0.05)
        assert got["status"] == "succeeded", got
        assert "test.a.n" in {n["identifier"] for n in c.get("/api/nodes").json()}
        assert c.post("/api/extensions/test.a/install-deps", json={"approve": True}).status_code == 400
