"""Python package inspection and installation for the shared QUANTA environment.

QUANTA uses one Python environment for the core and every extension, so nodes exchange native
objects (including GPU tensors) without serialization. The price is that all extensions must
agree on package versions. Installation therefore resolves first (dry run) with every enabled
extension's requirements, and the core's own, as constraints, and refuses to proceed when that
resolution fails.
"""
from __future__ import annotations

import importlib
import importlib.metadata as md
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


class InstallerError(Exception):
    def __init__(self, message: str, output: str = "") -> None:
        super().__init__(message)
        self.output = output


def norm(name: str) -> str:
    return canonicalize_name(name)


def applies(req: Requirement, extra: str = "") -> bool:
    """Whether the requirement's environment marker holds on this interpreter."""
    if req.marker is None:
        return True
    env = default_environment()
    env["extra"] = extra
    return req.marker.evaluate(env)


def satisfied_by(req: Requirement, version: str | None) -> bool:
    if version is None:
        return False
    if not req.specifier:
        return True
    try:
        return req.specifier.contains(Version(version), prereleases=True)
    except InvalidVersion:
        return False


def constraint_line(req: Requirement) -> str:
    """A requirement without extras, usable in a constraints file."""
    s = f"{req.name}{req.specifier}"
    if req.url:
        s = f"{req.name} @ {req.url}"
    return f"{s} ; {req.marker}" if req.marker else s


@dataclass
class Change:
    name: str
    old: str | None
    new: str | None

    @property
    def action(self) -> str:
        if self.old is None:
            return "install"
        if self.new is None:
            return "remove"
        try:
            return "upgrade" if Version(self.new) > Version(self.old) else "downgrade" if Version(self.new) < Version(self.old) else "reinstall"
        except InvalidVersion:
            return "change"

    def to_dict(self) -> dict:
        return {"name": self.name, "from": self.old, "to": self.new, "action": self.action}


@dataclass
class Resolution:
    ok: bool
    changes: list[Change] = field(default_factory=list)
    output: str = ""
    error: str | None = None
    build_required: bool = False


# Resolving or installing never builds source distributions: a build runs the package's own
# code (setup.py, build backends) before the user approved anything, even under --dry-run.
BUILD_REQUIRED = ("needs to be built from source, which runs the package's build code; QUANTA installs "
                  "pre-built wheels only. Install it manually into the QUANTA environment, then plan again")


def needs_build(req: Requirement) -> bool:
    """A direct reference (VCS, directory, source archive) that only a build can turn into a wheel."""
    if not req.url:
        return False
    try:
        path = urlsplit(req.url).path
    except ValueError:
        return True  # unparseable: fail closed, the planner reports it
    return "+" in req.url.split("://", 1)[0] or not path.lower().endswith(".whl")


def parse_changes(output: str) -> list[Change]:
    """Parse uv's ` + name==ver` / ` - name==ver` lines into per-package changes."""
    old: dict[str, tuple[str, str]] = {}
    new: dict[str, tuple[str, str]] = {}
    for line in output.splitlines():
        m = re.match(r"^\s*([+\-~])\s+([A-Za-z0-9_.\-\[\]]+?)==(\S+)", line)
        if not m:
            continue
        sign, name, ver = m.groups()
        key = norm(name.split("[")[0])
        if sign == "-":
            old[key] = (name, ver)
        else:
            new[key] = (name, ver)
    out = []
    for key in sorted(set(old) | set(new)):
        o, n = old.get(key), new.get(key)
        out.append(Change((n or o)[0], o[1] if o else None, n[1] if n else None))
    return out


class PackageBackend:
    """Interface the extension service uses to inspect and modify the environment."""
    name = "abstract"

    def available(self) -> str | None:
        """None when usable, otherwise a human-readable reason."""
        return None

    def installed(self) -> dict[str, str]:
        """Normalized distribution name -> version, for the target environment."""
        raise NotImplementedError

    def requires(self) -> dict[str, list[str]]:
        """Normalized distribution name -> its own requirement strings (for reverse dependencies)."""
        return {}

    def resolve(self, requirements: list[str], constraints: list[str]) -> Resolution:
        raise NotImplementedError

    def install(self, requirements: list[str], constraints: list[str], log=None) -> Resolution:
        raise NotImplementedError

    def uninstall(self, names: list[str], log=None) -> Resolution:
        raise NotImplementedError


class UvBackend(PackageBackend):
    """Installs with ``uv pip`` into the interpreter QUANTA runs on (or another given one)."""
    name = "uv"

    def __init__(self, python: str | None = None, uv: str | None = None, timeout: float = 900) -> None:
        self.python = python or sys.executable
        self._uv = uv
        self.timeout = timeout

    def uv(self) -> list[str] | None:
        if self._uv:
            return [self._uv]
        env = os.environ.get("QUANTA_UV")
        if env:
            return [env]
        found = shutil.which("uv")
        if found:
            return [found]
        try:
            import uv  # noqa: F401  (the "uv" package on PyPI ships the binary)
            from uv import find_uv_bin
            return [find_uv_bin()]
        except Exception:
            return None

    def available(self) -> str | None:
        if self.uv() is None:
            return ("uv was not found. Install it (https://docs.astral.sh/uv/getting-started/installation/), "
                    "put it on PATH, or set QUANTA_UV to its full path.")
        return None

    def _run(self, args: list[str], log=None) -> subprocess.CompletedProcess:
        uv = self.uv()
        if uv is None:
            raise InstallerError(self.available() or "uv not found")
        cmd = uv + args
        if log:
            log("$ " + " ".join(cmd))
        env = dict(os.environ, NO_COLOR="1", UV_NO_PROGRESS="1")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", env=env)
        lines = []
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            lines.append(line)
            if log and line:
                log(line)
        rc = proc.wait(timeout=self.timeout)
        return subprocess.CompletedProcess(cmd, rc, "\n".join(lines), "")

    def installed(self) -> dict[str, str]:
        if Path(self.python).resolve() == Path(sys.executable).resolve():
            importlib.invalidate_caches()
            out = {}
            for d in md.distributions():
                name = d.metadata["Name"]
                if name:
                    out.setdefault(norm(name), d.version)
            return out
        r = self._run(["pip", "list", "--format", "json", "--python", self.python])
        if r.returncode:
            raise InstallerError("uv pip list failed", r.stdout)
        text = r.stdout[r.stdout.find("["):]
        return {norm(p["name"]): p["version"] for p in json.loads(text or "[]")}

    def requires(self) -> dict[str, list[str]]:
        if Path(self.python).resolve() != Path(sys.executable).resolve():
            return {}
        out = {}
        for d in md.distributions():
            name = d.metadata["Name"]
            if name:
                out.setdefault(norm(name), list(d.requires or []))
        return out

    def _files(self, requirements: list[str], constraints: list[str]) -> tuple[str, list[str]]:
        tmp = tempfile.mkdtemp(prefix="quanta-uv-")
        req = Path(tmp) / "requirements.txt"
        req.write_text("\n".join(requirements) + "\n", encoding="utf-8")
        args = ["-r", str(req)]
        if constraints:
            con = Path(tmp) / "constraints.txt"
            con.write_text("\n".join(constraints) + "\n", encoding="utf-8")
            args += ["-c", str(con)]
        return tmp, args

    def _pip_install(self, requirements: list[str], constraints: list[str], dry: bool, log=None) -> Resolution:
        if not requirements:
            return Resolution(True)
        tmp, files = self._files(requirements, constraints)
        try:
            args = ["pip", "install", "--python", self.python, "--no-build"] + (["--dry-run"] if dry else []) + files
            r = self._run(args, log)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if r.returncode:
            err = [ln for ln in r.stdout.splitlines() if ln.strip()]
            msg = next((ln for ln in err if ln.lower().startswith("error")), err[-1] if err else "uv failed")
            if re.search(r"\bbuilding\b[^\n]*\bdisabled\b", r.stdout, re.IGNORECASE):
                return Resolution(False, [], r.stdout, f"a requirement {BUILD_REQUIRED} ({msg.strip()})", True)
            return Resolution(False, [], r.stdout, msg.strip())
        return Resolution(True, parse_changes(r.stdout), r.stdout)

    def resolve(self, requirements: list[str], constraints: list[str]) -> Resolution:
        return self._pip_install(requirements, constraints, True)

    def install(self, requirements: list[str], constraints: list[str], log=None) -> Resolution:
        return self._pip_install(requirements, constraints, False, log)

    def uninstall(self, names: list[str], log=None) -> Resolution:
        if not names:
            return Resolution(True)
        r = self._run(["pip", "uninstall", "--python", self.python] + names, log)
        if r.returncode:
            return Resolution(False, [], r.stdout, (r.stdout.strip().splitlines() or ["uv failed"])[-1])
        return Resolution(True, parse_changes(r.stdout), r.stdout)


def imported_distributions() -> set[str]:
    """Normalized names of distributions with at least one top-level module already imported."""
    try:
        mapping = md.packages_distributions()
    except Exception:
        return set()
    loaded = {name.split(".")[0] for name in list(sys.modules)}
    out = set()
    for module, dists in mapping.items():
        if module in loaded:
            out.update(norm(d) for d in dists)
    return out


def requirement_closure(roots: list[str], requires: dict[str, list[str]]) -> dict[str, set[str]]:
    """Map each distribution reachable from the root requirement strings to the roots needing it."""
    needed: dict[str, set[str]] = {}
    for root in roots:
        try:
            req = Requirement(root)
        except Exception:
            continue
        if not applies(req):
            continue
        stack = [(norm(req.name), set(req.extras))]
        seen = set()
        while stack:
            name, extras = stack.pop()
            if (name, tuple(sorted(extras))) in seen:
                continue
            seen.add((name, tuple(sorted(extras))))
            needed.setdefault(name, set()).add(root)
            for sub in requires.get(name, []):
                try:
                    r = Requirement(sub)
                except Exception:
                    continue
                if r.marker is not None and not any(applies(r, e) for e in (extras or {""})):
                    continue
                stack.append((norm(r.name), set(r.extras)))
    return needed


def core_requirements() -> list[str]:
    """The QUANTA core's own requirements (they constrain every installation)."""
    try:
        return [r for r in (md.requires("quanta") or []) if "extra ==" not in r]
    except md.PackageNotFoundError:
        return ["pydantic>=2.5", "packaging>=23"]
