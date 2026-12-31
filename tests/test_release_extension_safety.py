"""Release blockers: malformed manifests, Git transports, source builds before approval, CLI JSON."""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from quanta.app import Quanta
from quanta.extensions import sources
from quanta.extensions.manifest import ManifestError, load_manifest, parse_manifest
from quanta.extensions.packages import BUILD_REQUIRED, Resolution, UvBackend, needs_build
from quanta.extensions.sources import GIT_PROTOCOLS, Source, SourceError, fetch

from conftest import DEMO_EXTENSIONS, ROOT, make_extension
from test_extension_manager import OK, FakeBackend, new_app

HEADER = '[extension]\nid = "t.bad"\nname = "Bad"\nversion = "1.0"\n'


def write_manifest(root: Path, body: bytes | str) -> Path:
    d = root / "bad"
    d.mkdir(parents=True)
    data = body if isinstance(body, bytes) else body.encode("utf-8")
    (d / "quanta.toml").write_bytes(data)
    (d / "__init__.py").write_text(OK, encoding="utf-8")
    return d


# ---------------------------------------------------------------- manifests

def test_invalid_utf8_manifest_is_a_manifest_error(tmp_path):
    d = write_manifest(tmp_path, HEADER.encode() + b'description = "\xff"\n')
    with pytest.raises(ManifestError, match="UTF-8"):
        load_manifest(d)


def test_unreadable_manifest_is_a_manifest_error(tmp_path):
    d = tmp_path / "bad"
    (d / "quanta.toml").mkdir(parents=True)
    with pytest.raises(ManifestError, match="cannot be read"):
        load_manifest(d)


@pytest.mark.parametrize("extra, message", [
    ("entry = 5\n", "entry"),
    ("entry = [\":\"]\n", "entry"),
    ('[[extension.system_dependencies]]\nname = "g"\ncheck = 5\n', "must be strings"),
    ('[[extension.system_dependencies]]\nname = "g"\nkind = "file"\ncheck = ["x"]\n', "must be strings"),
    ('[[extension.system_dependencies]]\nname = "g"\nurl = 5\n', "must be strings"),
    ('[[extension.system_dependencies]]\nname = "g"\noptional = "no"\n', "optional"),
    ('[extension.sources]\n"t.dep" = { git = 5 }\n', "source for 't.dep'"),
    ('[extension.sources]\n"t.dep" = { path = "x", ref = 1 }\n', "source for 't.dep'"),
])
def test_wrongly_typed_manifest_fields_are_rejected(tmp_path, extra, message):
    import tomllib
    with pytest.raises(ManifestError, match=message):
        parse_manifest(tomllib.loads(HEADER + extra), tmp_path)


@pytest.mark.parametrize("body", [
    HEADER.encode() + b'description = "\xff"\n',
    (HEADER + "entry = 5\n").encode(),
    (HEADER + '[[extension.system_dependencies]]\nname = "g"\ncheck = 5\n').encode(),
])
def test_malformed_manifest_does_not_abort_startup(tmp_path, body):
    root = tmp_path / "exts"
    write_manifest(root, body)
    make_extension(root, "good", "t.good", OK)
    q = Quanta([root], data_dir=tmp_path / ".q")
    q.load_extensions()
    statuses = {r.path.name: r.status for r in q.extensions.records.values()}
    assert statuses == {"bad": "failed", "good": "loaded"}


# ---------------------------------------------------------------- Git sources

@pytest.mark.parametrize("url", [
    "https://example.com/org/repo.git", "http://example.com/repo.git", "ssh://git@example.com/repo.git",
    "git://example.com/repo.git", "file:///srv/repos/repo", "git@example.com:org/repo.git",
    "/srv/repos/repo", r"C:\repos\repo", "../sibling/repo",
])
def test_standard_git_transports_and_local_paths_are_accepted(url):
    assert Source.from_dict({"kind": "git", "location": url}).location == url


@pytest.mark.parametrize("url", [
    "ftp://example.com/repo.git", "svn+ssh://example.com/repo", "custom::example.com/repo",
    "-uhelp", "https://example.com/repo\n.git",
])
def test_other_git_transports_are_refused(url):
    with pytest.raises(SourceError):
        Source.from_dict({"kind": "git", "location": url})


def test_manifest_source_hints_are_checked_before_git_runs(tmp_path, monkeypatch):
    def no_git(*a, **kw):
        raise AssertionError("git must not run")
    monkeypatch.setattr(sources, "_git", no_git)
    with pytest.raises(SourceError, match="unsupported Git transport"):
        fetch(Source("git", "ftp://example.com/repo.git"), tmp_path)
    with pytest.raises(SourceError, match="invalid Git ref"):
        fetch(Source("git", "https://example.com/repo.git", "-x"), tmp_path)


def test_git_runs_with_a_transport_allowlist(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"])
        return subprocess.CompletedProcess(cmd, 0, "abc\n", "")
    monkeypatch.setattr(sources.shutil, "which", lambda name: "git")
    monkeypatch.setattr(sources.subprocess, "run", fake_run)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "https:something-else")
    assert sources._git(["rev-parse", "HEAD"]) == "abc"
    assert seen["env"]["GIT_ALLOW_PROTOCOL"] == ":".join(GIT_PROTOCOLS)
    assert set(GIT_PROTOCOLS) == {"https", "http", "ssh", "git", "file"}


# ---------------------------------------------------------------- Python requirements

@pytest.mark.parametrize("line, build", [
    ("numpy>=1.26", False),
    ("pkg @ https://example.com/pkg-1.0-py3-none-any.whl", False),
    ("pkg @ file:///wheels/pkg-1.0-py3-none-any.whl", False),
    ("pkg @ git+https://example.com/pkg.git", True),
    ("pkg @ file:///src/pkg", True),
    ("pkg @ https://example.com/pkg-1.0.tar.gz", True),
    ("pkg @ https://[example.com/pkg-1.0-py3-none-any.whl", True),
])
def test_needs_build(line, build):
    assert needs_build(Requirement(line)) is build


def fake_uv(monkeypatch, rc=0, output=""):
    calls = []

    def run(self, args, log=None):
        calls.append(args)
        return subprocess.CompletedProcess(args, rc, output, "")
    monkeypatch.setattr(UvBackend, "_run", run)
    return calls


def test_uv_never_builds_when_resolving_or_installing(monkeypatch):
    calls = fake_uv(monkeypatch)
    uv = UvBackend()
    assert uv.resolve(["numpy"], []).ok
    assert uv.install(["numpy"], []).ok
    assert all("--no-build" in args for args in calls) and len(calls) == 2
    assert "--dry-run" in calls[0] and "--dry-run" not in calls[1]


def test_uv_build_refusal_is_reported_as_manual_install(monkeypatch):
    fake_uv(monkeypatch, 1, "error: Building source distributions is disabled")
    res = UvBackend().resolve(["onlysdist"], [])
    assert not res.ok and res.build_required
    assert "Install it manually" in res.error


@pytest.mark.parametrize("line", ["pkg @ git+https://example.com/pkg.git",
                                  "pkg @ https://[example.com/pkg-1.0-py3-none-any.whl"])
def test_plan_refuses_direct_references_without_resolving(tmp_path, line):
    backend = FakeBackend()
    app = new_app(tmp_path, backend)
    src = make_extension(tmp_path / "src", "x", "t.vcs", OK, f'python_dependencies = ["{line}"]\n')
    plan = app.manager.plan({"kind": "local", "location": str(src)})
    assert not plan["ok"]
    assert any(BUILD_REQUIRED in e and line in e for e in plan["errors"])
    assert not [c for c in backend.calls if c[0] == "resolve"]


def test_plan_reports_sdist_only_requirements_as_manual_install(tmp_path):
    class SdistOnly(FakeBackend):
        def resolve(self, requirements, constraints):
            return Resolution(False, [], "", f"a requirement {BUILD_REQUIRED}", True)
    app = new_app(tmp_path, SdistOnly())
    src = make_extension(tmp_path / "src", "x", "t.sdist", OK, 'python_dependencies = ["onlysdist"]\n')
    plan = app.manager.plan({"kind": "local", "location": str(src)})
    assert not plan["ok"] and not plan["conflicts"]
    assert any(BUILD_REQUIRED in e for e in plan["errors"])
    with pytest.raises(Exception, match="blocking problems"):
        app.manager.install(plan["token"], approve=True, background=False)


@pytest.mark.skipif(UvBackend().uv() is None, reason="uv not available")
def test_real_uv_dry_run_does_not_run_build_code(tmp_path, monkeypatch):
    marker = tmp_path / "marker"
    pkg = tmp_path / "probe"
    pkg.mkdir()
    (pkg / "setup.py").write_text(textwrap.dedent(f"""
        import pathlib
        pathlib.Path({str(marker)!r}).write_text("ran")
        from setuptools import setup
        setup(name="quanta-build-probe", version="1.0")
        """), encoding="utf-8")
    monkeypatch.setenv("UV_OFFLINE", "1")
    res = UvBackend(python=sys.executable).resolve([f"quanta-build-probe @ {pkg.as_uri()}"], [])
    assert not res.ok and res.build_required, res.output
    assert not marker.exists()


# ---------------------------------------------------------------- CLI

def test_cli_run_json_keeps_stdout_pure_json(tmp_path):
    cmd = [sys.executable, "-m", "quanta", "-e", str(DEMO_EXTENSIONS), "run",
           str(ROOT / "workflows" / "demo-feedback.json"), "--json"]
    out = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["status"] == "completed"
    assert "acc: 6.0" in out.stderr


def test_invalid_linked_records_do_not_abort_startup(tmp_path):
    data = tmp_path / 'state'
    data.mkdir()
    (data / 'extensions.lock.json').write_text(json.dumps({'extensions': {
        'broken.record': 5, 'broken.link': {'location': 'linked', 'path': 5},
    }}), encoding='utf-8')
    app = Quanta([DEMO_EXTENSIONS], data_dir=data)
    assert app.load_extensions()
    assert app.extensions.records['quanta.demo'].status == 'loaded'
