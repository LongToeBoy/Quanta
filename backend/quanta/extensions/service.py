"""Extension installation and management.

Installing is a two-step, approval-gated process:

  plan(source)     fetch the source into a staging directory, read manifests (no extension code
                   runs), resolve required extensions recursively, classify Python requirements
                   against the shared environment, dry-run the package installer with every
                   enabled extension's requirements as constraints, check system prerequisites
                   and compatibility. Returns a plan with a token.
  install(token)   only with explicit approval: re-check the plan, install Python packages with
                   uv, copy extensions into place, record them in the lock file, verify the
                   dependencies and load the new extensions (or report that a restart is needed).

QUANTA never installs system-level software; missing prerequisites are reported with the
installation instructions the extension declares. Extensions run unsandboxed in the QUANTA
process, which is why nothing is imported before the user approves.
"""
from __future__ import annotations

import logging
import re
import shutil
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

import quanta
from quanta.extensions.loader import LOADED, SHADOWED, ExtensionRecord, missing_python_deps, python_ok
from quanta.extensions.lockfile import LOCK_NAME, linked_paths, read_lock, write_lock
from quanta.extensions.manifest import Manifest, ManifestError, load_manifest
from quanta.extensions.packages import (BUILD_REQUIRED, InstallerError, PackageBackend, Resolution, applies,
                                        constraint_line, core_requirements, imported_distributions, needs_build,
                                        norm, requirement_closure, satisfied_by)
from quanta.extensions.sources import Source, SourceError, fetch, looks_like_git
from quanta.extensions.system import check as check_system

log = logging.getLogger("quanta.extensions.service")

PLAN_TTL = 1800.0
MAX_DEPTH = 32
PROTECTED = {"quanta", "pip", "uv", "setuptools", "wheel", "packaging"}


class ExtensionServiceError(Exception):
    """A refused or failed management operation (shown to the user as-is)."""

    def __init__(self, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.detail = detail


class ApprovalRequired(ExtensionServiceError):
    pass


def _require(ids: list[str]) -> str:
    """'a requires' / 'a and b require'."""
    ids = sorted(ids)
    names = ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1]
    return f"{names} {'requires' if len(ids) == 1 else 'require'}"


def _spec_ok(spec: str, version: str) -> bool:
    return not spec or SpecifierSet(spec).contains(Version(version), prereleases=True)


_NETWORK = re.compile(r"dns error|failed to fetch|error sending request|connection (refused|reset|closed|error)|"
                      r"timed out|network is unreachable|name or service not known|temporary failure in name|"
                      r"tls|certificate|could not resolve|no route to host|unable to connect|"
                      r"failed to (download|resolve)", re.IGNORECASE)
_CONFLICT = re.compile(r"no solution found|conflict|unsatisf|cannot be used|incompatible|"
                       r"no matching distribution|not found in the package registry|"
                       r"there is no version of", re.IGNORECASE)


def classify_install_failure(output: str) -> str:
    """Coarse cause of a failed package installation, from the installer's output."""
    if _NETWORK.search(output):
        return "no_network"
    if _CONFLICT.search(output):
        return "conflict"
    return "other"


DEPS_MESSAGES = {
    "no_uv": "QUANTA needs the free tool \"uv\" to install packages, and could not find it. Install uv "
             "(https://docs.astral.sh/uv/getting-started/installation/), restart QUANTA, and try again.",
    "no_network": "QUANTA could not download the packages. Check your internet connection (and any proxy or "
                  "firewall), then try again.",
    "conflict": "These packages cannot be installed together with the ones QUANTA and your other extensions "
                "already need. Nothing was changed. Ask the extension's author for a compatible version.",
    "build": "One of the packages is only available as source code, which QUANTA does not build for safety. "
             "Install it yourself from a trusted source, then try again.",
    "other": "The packages could not be installed. Nothing was changed by QUANTA. Open Details for the technical "
             "log.",
}


def _quanta_ok(m: Manifest) -> str | None:
    if m.quanta and not _spec_ok(m.quanta, quanta.SDK_COMPATIBILITY_VERSION):
        return f"requires QUANTA {m.quanta}, this SDK is {quanta.SDK_COMPATIBILITY_VERSION}"
    return None


@dataclass
class _Item:
    """One extension the plan would install."""
    manifest: Manifest
    source: Source
    staged: Path              # directory holding the fetched extension (the source itself if editable)
    origin: Path | None       # where relative source hints resolve from
    required_by: list[str] = field(default_factory=list)
    action: str = "install"
    current: str | None = None

    @property
    def id(self) -> str:
        return self.manifest.id


@dataclass
class _Plan:
    token: str
    created: float
    staging: Path
    items: list[_Item]
    enable: list[str]
    data: dict
    used: bool = False


@dataclass
class Job:
    id: str
    token: str
    status: str = "running"            # running | succeeded | failed
    stage: str = "queued"
    log: list[str] = field(default_factory=list)
    result: dict = field(default_factory=dict)
    error: str | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None
    kind: str = "install"              # install | install_deps
    extension: str | None = None       # the extension a install_deps job is for
    error_kind: str | None = None      # no_uv | no_network | conflict | build | other

    def to_dict(self) -> dict:
        return {"job_id": self.id, "token": self.token, "status": self.status, "stage": self.stage,
                "log": self.log, "result": self.result, "error": self.error, "started": self.started,
                "finished": self.finished, "kind": self.kind, "extension": self.extension,
                "error_kind": self.error_kind}


class ExtensionService:
    def __init__(self, app, backend: PackageBackend, data_dir: Path) -> None:
        self.app = app
        self.backend = backend
        self.data_dir = Path(data_dir)
        self.lock_path = self.data_dir / LOCK_NAME
        self.staging_root = self.data_dir / "staging"
        self._plans: dict[str, _Plan] = {}
        self.jobs: dict[str, Job] = {}
        self._mutex = threading.Lock()
        self.restart_reasons: list[str] = []
        # Hooks the server replaces so events reach the UI and registry changes happen on the event
        # loop thread (where workflows run), not on the installer thread.
        self.emit: Callable[[dict], None] = self._emit_listeners
        self.call_in_main: Callable[[Callable[[], Any]], Any] = lambda fn: fn()

    # ------------------------------------------------------------------ helpers
    @property
    def manager(self):
        return self.app.extensions

    @property
    def managed_dir(self) -> Path:
        return self.manager.managed_dir or self.data_dir / "extensions"

    def _emit_listeners(self, event: dict) -> None:
        for listener in list(self.app.engine.listeners):
            try:
                listener(event)
            except Exception:
                log.exception("extension event listener failed")

    def lock(self) -> dict:
        return read_lock(self.lock_path)

    def _save_lock(self, lock: dict) -> None:
        lock["disabled"] = sorted(self.manager.disabled)
        write_lock(self.lock_path, lock)

    def _active(self) -> dict[str, ExtensionRecord]:
        return {k: r for k, r in self.manager.active().items() if r.manifest is not None}

    def _enabled_requirements(self, exclude: set[str]) -> dict[str, list[str]]:
        """Python requirements of every loaded extension (the ones the environment must keep)."""
        return {r.id: list(r.manifest.python_dependencies) for r in self._active().values()
                if r.status == LOADED and r.id not in exclude}

    def _purge_plans(self) -> None:
        now = time.time()
        for token, p in list(self._plans.items()):
            if now - p.created > PLAN_TTL and not p.used:
                self._plans.pop(token, None)
                shutil.rmtree(p.staging, ignore_errors=True)

    @contextmanager
    def _exclusive(self):
        if not self._mutex.acquire(blocking=False):
            raise ExtensionServiceError("another extension operation is in progress")
        try:
            yield
        finally:
            self._mutex.release()

    # ------------------------------------------------------------------ planning
    def plan(self, source: dict | str) -> dict:
        """Fetch and analyze; never executes extension code or modifies the environment."""
        self._purge_plans()
        if isinstance(source, str):
            source = {"kind": "git" if looks_like_git(source) else "local", "location": source}
        try:
            src = Source.from_dict(source)
        except SourceError as exc:
            raise ExtensionServiceError(str(exc)) from None
        token = uuid.uuid4().hex[:16]
        staging = self.staging_root / token
        staging.mkdir(parents=True, exist_ok=True)
        try:
            items, enable, deps, optional, errors = self._collect(src, staging)
            data = self._analyze(items, enable)
        except (SourceError, ManifestError) as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise ExtensionServiceError(str(exc)) from None
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        data["errors"] = errors + data["errors"]
        data.update(token=token, created=time.time(), source=src.to_dict(), root=items[0].id,
                    extension_dependencies=deps, optional=optional)
        data["ok"] = not data["errors"]
        self._plans[token] = _Plan(token, time.time(), staging, items, enable, data)
        return data

    def _fetch(self, src: Source, staging: Path, n: int) -> tuple[Manifest, Path, Path]:
        d = fetch(src, staging / str(n))
        if src.kind == "local":
            root = Path(src.location).expanduser().resolve()
            origin = (root / src.subdir) if src.subdir else root
        else:
            origin = d
        return load_manifest(d), d, origin

    def _collect(self, root_src: Source, staging: Path):
        """Fetch the root and, recursively, every required extension that is not installed."""
        active = self._active()
        m, d, origin = self._fetch(root_src, staging, 0)
        root = _Item(m, root_src, d, origin)
        items: dict[str, _Item] = {m.id: root}
        enable: list[str] = []
        deps: list[dict] = []
        optional: list[dict] = []
        errors: list[str] = []
        counter = [1]

        def version_of(dep_id: str) -> str | None:
            if dep_id in items:
                return items[dep_id].manifest.version
            rec = active.get(dep_id)
            return rec.manifest.version if rec else None

        def hint_source(owner: _Item, dep_id: str) -> Source | None:
            h = owner.manifest.sources.get(dep_id)
            if h is None:
                return None
            if h.git:
                return Source("git", h.git, h.ref, h.subdir)
            path = Path(h.path).expanduser()
            if not path.is_absolute():
                path = (owner.origin / path).resolve()
            return Source("local", str(path), "", h.subdir)

        def visit(item: _Item, depth: int) -> None:
            if depth > MAX_DEPTH:
                errors.append(f"extension dependency chain deeper than {MAX_DEPTH} at '{item.id}'")
                return
            for dep_id, spec in item.manifest.optional_requires.items():
                ver = version_of(dep_id)
                status = "not_installed" if ver is None else "satisfied" if _spec_ok(spec, ver) else "incompatible"
                hint = item.manifest.sources.get(dep_id)
                optional.append({"id": dep_id, "spec": spec, "required_by": item.id, "status": status,
                                 "installed_version": ver, "source": hint.to_dict() if hint else None})
            for dep_id, spec in item.manifest.requires.items():
                entry = {"id": dep_id, "spec": spec, "required_by": item.id, "installed_version": None,
                         "available_version": None, "status": "missing", "detail": ""}
                deps.append(entry)
                if dep_id in items:  # already part of this plan (or a cycle back to it)
                    v = items[dep_id].manifest.version
                    entry.update(available_version=v, status="install" if _spec_ok(spec, v) else "incompatible")
                    if item.id not in items[dep_id].required_by:
                        items[dep_id].required_by.append(item.id)
                    if entry["status"] == "incompatible":
                        errors.append(f"'{item.id}' requires '{dep_id}' {spec}, but this plan installs {v}")
                    continue
                rec = active.get(dep_id)
                if rec is not None:
                    entry["installed_version"] = rec.manifest.version
                    if _spec_ok(spec, rec.manifest.version):
                        entry["status"] = "satisfied"
                        if dep_id in self.manager.disabled:
                            entry.update(status="enable", detail="installed but disabled; it will be enabled")
                            if dep_id not in enable:
                                enable.append(dep_id)
                        continue
                hint = hint_source(item, dep_id)
                if hint is None:
                    if rec is not None:
                        entry["status"] = "incompatible"
                        errors.append(f"'{item.id}' requires '{dep_id}' {spec}, installed {rec.manifest.version}")
                    else:
                        errors.append(f"'{item.id}' requires extension '{dep_id}'" + (f" {spec}" if spec else "")
                                      + ", which is not installed and has no source in the manifest")
                    continue
                n = counter[0]
                counter[0] += 1
                try:
                    dm, dd, dorigin = self._fetch(hint, staging, n)
                except (SourceError, ManifestError) as exc:
                    entry["detail"] = str(exc)
                    errors.append(f"cannot fetch '{dep_id}' required by '{item.id}': {exc}")
                    continue
                if dm.id != dep_id:
                    entry["detail"] = f"source provides '{dm.id}', not '{dep_id}'"
                    errors.append(f"the source for '{dep_id}' declared by '{item.id}' contains '{dm.id}'")
                    continue
                entry["available_version"] = dm.version
                if not _spec_ok(spec, dm.version):
                    entry["status"] = "incompatible"
                    errors.append(f"'{item.id}' requires '{dep_id}' {spec}, its source provides {dm.version}")
                    continue
                entry["status"] = "install" if rec is None else "upgrade"
                child = _Item(dm, hint, dd, dorigin, [item.id])
                items[dep_id] = child
                visit(child, depth + 1)

        visit(root, 0)
        cycle = self._cycle(items, active)
        if cycle:
            errors.append("circular extension dependency: " + " -> ".join(cycle))
        for it in items.values():
            rec = active.get(it.id)
            if rec is not None:
                it.current = rec.manifest.version
                a, b = Version(it.manifest.version), Version(rec.manifest.version)
                it.action = "upgrade" if a > b else "downgrade" if a < b else "reinstall"
        # dependencies first, so files and lock entries are written in load order
        ordered: list[_Item] = []

        def place(it: _Item, seen: set[str]) -> None:
            if it in ordered or it.id in seen:
                return
            for dep_id in it.manifest.requires:
                if dep_id in items:
                    place(items[dep_id], seen | {it.id})
            ordered.append(it)

        for it in items.values():
            place(it, set())
        ordered.remove(root)
        return [root] + ordered, enable, deps, optional, errors

    @staticmethod
    def _cycle(items: dict[str, _Item], active: dict[str, ExtensionRecord]) -> list[str] | None:
        graph: dict[str, list[str]] = {k: list(r.manifest.requires) for k, r in active.items()}
        graph.update({k: list(it.manifest.requires) for k, it in items.items()})
        state: dict[str, int] = {}
        stack: list[str] = []

        def dfs(n: str) -> list[str] | None:
            state[n] = 1
            stack.append(n)
            for d in graph.get(n, []):
                if state.get(d) == 1:
                    return stack[stack.index(d):] + [d]
                if state.get(d) is None and d in graph:
                    found = dfs(d)
                    if found:
                        return found
            stack.pop()
            state[n] = 2
            return None

        for start in items:
            if state.get(start) is None:
                found = dfs(start)
                if found:
                    return found
        return None

    def _constraints(self, replaced: set[str]) -> tuple[list[str], dict[str, list[str]]]:
        """Constraint lines for the resolver, and the requirements of the extensions that stay."""
        keep = self._enabled_requirements(replaced)
        lines: list[str] = []
        for reqs in [core_requirements()] + list(keep.values()):
            for r in reqs:
                try:
                    req = Requirement(r)
                except Exception:
                    continue
                if applies(req) and (req.specifier or req.url):
                    line = constraint_line(req)
                    if line not in lines:
                        lines.append(line)
        return lines, keep

    def _analyze(self, items: list[_Item], enable: list[str]) -> dict:
        """Everything that depends on the current environment (re-run right before installing)."""
        active = self._active()
        ids = {it.id for it in items}
        errors: list[str] = []
        warnings: list[str] = []
        restart: list[str] = []

        compat = []
        for it in items:
            q, p = _quanta_ok(it.manifest), python_ok(it.manifest)
            compat.append({"id": it.id, "quanta": it.manifest.quanta or None, "python": it.manifest.python or None,
                           "quanta_ok": q is None, "python_ok": p is None})
            errors += [f"'{it.id}' {msg}" for msg in (q, p) if msg]

        for it in items:
            for r in active.values():  # extensions that stay installed and require one we replace
                spec = r.manifest.requires.get(it.id)
                if r.id not in ids and spec is not None and not _spec_ok(spec, it.manifest.version):
                    errors.append(f"installing '{it.id}' {it.manifest.version} would break '{r.id}', "
                                  f"which requires {it.id} {spec}")
            rec = active.get(it.id)
            if rec is not None and rec.imported:
                restart.append(f"'{it.id}' {it.current} is already imported; the {it.action} takes effect "
                               "after a restart")
            if rec is not None and rec.location == "bundled" and not it.source.editable:
                warnings.append(f"the installed copy of '{it.id}' will take precedence over the bundled one at "
                                f"{rec.path}")

        installed = self.backend.installed()
        py: dict[str, Any] = {"satisfied": [], "missing": [], "incompatible": [], "not_applicable": [],
                              "changes": [], "output": ""}
        needed: list[str] = []
        for it in items:
            for dep in it.manifest.python_dependencies:
                req = Requirement(dep)
                row = {"requirement": dep, "required_by": it.id, "installed": installed.get(norm(req.name))}
                if not applies(req):
                    py["not_applicable"].append(row)
                elif row["installed"] is None:
                    py["missing"].append(row)
                    needed.append(dep)
                elif not satisfied_by(req, row["installed"]):
                    py["incompatible"].append(row)
                    needed.append(dep)
                else:
                    py["satisfied"].append(row)

        constraints, keep = self._constraints(ids)
        conflicts: list[str] = []
        problem = self.backend.available()
        unbuilt = [d for d in needed if needs_build(Requirement(d))]
        if needed and problem:
            errors.append(problem)
        elif unbuilt:
            errors += [f"'{d}' {BUILD_REQUIRED}" for d in unbuilt]
        elif needed:
            res = self.backend.resolve(needed, constraints)
            py["output"] = res.output
            if not res.ok and res.build_required:
                errors.append(res.error or BUILD_REQUIRED)
            elif not res.ok:
                owners = ", ".join(sorted(keep)) or "none"
                conflicts.append("the Python requirements conflict with the QUANTA core or the enabled extensions "
                                 f"({owners}): {res.error or 'resolution failed'}")
            else:
                closure = requirement_closure([r for reqs in keep.values() for r in reqs], self.backend.requires())
                imported = imported_distributions()
                for ch in res.changes:
                    d = ch.to_dict()
                    roots = closure.get(norm(ch.name), set())
                    users = sorted(o for o, reqs in keep.items() if roots & set(reqs))
                    d["affects"] = users
                    py["changes"].append(d)
                    if ch.action in ("downgrade", "remove") and users:
                        conflicts.append(f"{ch.name} would be {'removed' if ch.new is None else 'downgraded'} "
                                         f"({ch.old} -> {ch.new or 'none'}), but {', '.join(users)} use it")
                    elif users and ch.action != "install":
                        warnings.append(f"{ch.name} {ch.action} ({ch.old} -> {ch.new}) affects {', '.join(users)}")
                    if ch.old is not None and norm(ch.name) in imported:
                        restart.append(f"{ch.name} {ch.old} is already imported; the {ch.action} needs a restart")
        errors += conflicts

        system = []
        for it in items:
            for dep in it.manifest.system_dependencies:
                row = dict(check_system(dep), required_by=it.id)
                system.append(row)
                if row["status"] != "found" and not dep.optional:
                    warnings.append(f"system prerequisite '{dep.name}' for '{it.id}' is missing; QUANTA does not "
                                    "install it. The extension stays unloaded until it is available.")

        return {
            "extensions": [{"id": it.id, "name": it.manifest.name, "version": it.manifest.version,
                            "action": it.action, "current_version": it.current, "required_by": it.required_by,
                            "source": it.source.to_dict(), "source_label": it.source.label,
                            "location": "linked" if it.source.editable else "managed",
                            "description": it.manifest.description} for it in items],
            "enable": list(enable),
            "python": py,
            "needed_requirements": needed,
            "constraints": constraints,
            "system": system,
            "compatibility": compat,
            "conflicts": conflicts,
            "warnings": warnings,
            "errors": errors,
            "restart_required": bool(restart),
            "restart_reasons": restart,
            "installer": {"name": self.backend.name, "problem": problem},
        }

    def get_plan(self, token: str) -> dict:
        p = self._plans.get(token)
        if p is None:
            raise ExtensionServiceError("unknown or expired plan; create a new one")
        return p.data

    def discard_plan(self, token: str) -> None:
        p = self._plans.pop(token, None)
        if p and not p.used:
            shutil.rmtree(p.staging, ignore_errors=True)

    # ------------------------------------------------------------------ installing
    def install(self, token: str, approve: bool = False, background: bool = True) -> Job:
        if approve is not True:
            raise ApprovalRequired("installing requires explicit approval of the plan")
        p = self._plans.get(token)
        if p is None or p.used or time.time() - p.created > PLAN_TTL:
            raise ExtensionServiceError("unknown or expired plan; create a new one")
        if not p.data["ok"]:
            raise ExtensionServiceError("the plan has blocking problems: " + "; ".join(p.data["errors"]))
        if not self._mutex.acquire(blocking=False):
            raise ExtensionServiceError("another extension operation is in progress")
        p.used = True
        job = Job(uuid.uuid4().hex[:12], token)
        self.jobs[job.id] = job
        if background:
            threading.Thread(target=self._run_job, args=(job, p), name=f"quanta-install-{job.id}",
                             daemon=True).start()
        else:
            self._run_job(job, p)
        return job

    def _say(self, job: Job, stage: str, message: str, status: str | None = None) -> None:
        job.stage = stage
        if status:
            job.status = status
        if message:
            job.log.append(message)
        self.emit({"type": "extension_job", "job_id": job.id, "stage": stage, "message": message,
                   "status": job.status, "time": time.time()})

    def _run_job(self, job: Job, p: _Plan) -> None:
        copied: list[tuple[Path, Path | None]] = []  # (destination, backup of the previous copy)
        changes: list[dict] = []
        lock_before = self.lock()
        disabled_before = set(self.manager.disabled)
        try:
            self._say(job, "verify", "re-checking the plan against the current environment")
            fresh = self._analyze(p.items, p.enable)
            if fresh["errors"]:
                raise ExtensionServiceError("the environment changed since the plan was made: "
                                            + "; ".join(fresh["errors"]))
            if fresh["needed_requirements"] != p.data["needed_requirements"]:
                raise ExtensionServiceError("the environment changed since the plan was made; create a new plan")
            restart = list(fresh["restart_reasons"])

            needed = fresh["needed_requirements"]
            if needed:
                self._say(job, "python", f"installing with {self.backend.name}: {', '.join(needed)}")
                res: Resolution = self.backend.install(needed, fresh["constraints"],
                                                       log=lambda line: self._say(job, "python", line))
                changes = [c.to_dict() for c in res.changes]
                if not res.ok:
                    raise InstallerError(f"package installation failed: {res.error}", res.output)
            else:
                self._say(job, "python", "all Python requirements are already satisfied")

            self._say(job, "files", "placing extension files")
            managed = self.managed_dir
            managed.mkdir(parents=True, exist_ok=True)
            for it in p.items:
                if it.source.editable:
                    self._say(job, "files", f"{it.id}: linked in place at {it.staged}")
                    continue
                dest = managed / it.id
                tmp = managed / f".tmp-{it.id}-{job.id}"
                shutil.copytree(it.staged, tmp)
                backup = None
                if dest.exists():
                    backup = managed / f".bak-{it.id}-{job.id}"
                    dest.rename(backup)
                copied.append((dest, backup))
                tmp.rename(dest)
                self._say(job, "files", f"{it.id} {it.manifest.version} -> {dest}")

            self._say(job, "lock", f"recording versions, sources and resolved packages in {self.lock_path.name}")
            lock = self.lock()
            now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            env, reqs = self.backend.installed(), self.backend.requires()
            for it in p.items:
                closure = requirement_closure(it.manifest.python_dependencies, reqs)
                lock["extensions"][it.id] = {
                    "version": it.manifest.version, "source": it.source.to_dict(),
                    "commit": it.source.commit or None,
                    "location": "linked" if it.source.editable else "managed",
                    "path": str(it.staged if it.source.editable else managed / it.id), "installed_at": now,
                    "requires": dict(it.manifest.requires),
                    "python_requirements": list(it.manifest.python_dependencies),
                    "python_dependencies": {n: env[n] for n in sorted(closure) if n in env},
                }
            for c in changes:
                key = norm(c["name"])
                if c["to"] is None:
                    lock["packages"].pop(key, None)
                    continue
                entry = lock["packages"].setdefault(key, {"installed_for": []})
                entry["version"] = c["to"]
                entry["installed_for"] = sorted(set(entry["installed_for"]) | {it.id for it in p.items})
            self.manager.disabled.difference_update(p.enable)
            self._save_lock(lock)
            for _, backup in copied:
                if backup is not None:
                    shutil.rmtree(backup, ignore_errors=True)
            copied = []

            self._say(job, "verify", "verifying dependency availability")
            env = self.backend.installed()
            problems = {}
            for it in p.items:
                miss = missing_python_deps(it.manifest.python_dependencies, env)
                if miss:
                    problems[it.id] = "missing Python dependencies: " + ", ".join(miss)
                    self._say(job, "verify", f"{it.id}: {problems[it.id]}")

            loaded: list[str] = []
            self._sync_manager_paths()
            if restart:
                self.restart_reasons += restart
                self._say(job, "load", "restart the QUANTA backend to load the new code: " + "; ".join(restart))
            else:
                self._say(job, "load", "loading extensions")
                loaded = self.call_in_main(self.manager.refresh)
            status = {ext_id: self._status(ext_id) for ext_id in [it.id for it in p.items] + p.enable}
            for ext_id, st in status.items():
                self._say(job, "load", f"{ext_id}: {st['status']}" + (f" ({st['error']})" if st["error"] else ""))
            job.result = {"installed": [it.id for it in p.items], "loaded": loaded, "extensions": status,
                          "python_changes": changes, "restart_required": bool(restart),
                          "restart_reasons": restart, "problems": problems}
            job.finished = time.time()
            self._say(job, "done", "installation finished" + ("; restart required" if restart else ""),
                      "succeeded")
        except Exception as exc:
            for dest, backup in reversed(copied):  # roll back files; package changes cannot be undone
                shutil.rmtree(dest, ignore_errors=True)
                if backup is not None and backup.exists():
                    backup.rename(dest)
            for leftover in self.managed_dir.glob(f".tmp-*-{job.id}"):
                shutil.rmtree(leftover, ignore_errors=True)
            if copied:
                try:
                    write_lock(self.lock_path, lock_before)
                except OSError:
                    log.exception("could not restore %s", self.lock_path)
                self.manager.disabled.clear()
                self.manager.disabled.update(disabled_before)
            msg = str(exc) or type(exc).__name__
            if isinstance(exc, InstallerError) and exc.output:
                job.log.append(exc.output[-4000:])
            done = [c for c in changes if c["to"]]
            if done:
                msg += (". These Python packages were already changed and remain installed: "
                        + ", ".join(f"{c['name']}=={c['to']}" for c in done))
            if not isinstance(exc, (ExtensionServiceError, InstallerError, SourceError, OSError)):
                log.error("install job %s crashed:\n%s", job.id, traceback.format_exc())
            job.error = msg
            job.result = {"python_changes": changes, "rolled_back": [str(d) for d, _ in copied]}
            job.finished = time.time()
            self._say(job, "failed", msg, "failed")
        finally:
            shutil.rmtree(p.staging, ignore_errors=True)  # editable sources live outside staging
            self._plans.pop(p.token, None)
            self._mutex.release()

    def _status(self, ext_id: str) -> dict:
        r = self.manager.active().get(ext_id)
        if r is None:
            return {"status": "not_found", "error": None}
        return {"status": r.status, "error": r.error}

    def _sync_manager_paths(self) -> None:
        if self.manager.managed_dir is None:
            self.manager.managed_dir = self.managed_dir
        for path in linked_paths(self.lock()):
            if all(Path(p).resolve() != path.resolve() for p in self.manager.linked):
                self.manager.linked.append(path)

    def get_job(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if job is None:
            raise ExtensionServiceError("unknown job")
        return job

    # ------------------------------------------------------------------ enable / disable / uninstall
    def _record(self, ext_id: str) -> ExtensionRecord:
        rec = self.manager.active().get(ext_id)
        if rec is None or rec.manifest is None:
            raise ExtensionServiceError(f"extension '{ext_id}' is not installed")
        return rec

    def enable(self, ext_id: str) -> dict:
        rec = self._record(ext_id)
        blocked = [d for d in rec.manifest.requires if d in self.manager.disabled]
        if blocked:
            raise ExtensionServiceError(f"'{ext_id}' requires {', '.join(blocked)}; enable it first",
                                        {"requires": blocked})
        with self._exclusive():
            self.manager.disabled.discard(ext_id)
            self._save_lock(self.lock())
            self.call_in_main(self.manager.refresh)  # checks dependencies before importing
        return {"extension": self._status(ext_id), "restart_required": False}

    def disable(self, ext_id: str, cascade: bool = False) -> dict:
        """Unregister an extension's nodes and types. Python packages are never touched."""
        self._record(ext_id)
        dependents = self.manager.dependents(ext_id, loaded_only=True)
        if dependents and not cascade:
            raise ExtensionServiceError(f"{_require(dependents)} '{ext_id}'; disable them as well "
                                        "(cascade) or keep it enabled", {"dependents": dependents})
        targets = dependents + [ext_id]
        with self._exclusive():
            def work():
                for d in targets:
                    self.manager.unload(d)
            self.call_in_main(work)
            self.manager.disabled.update(targets)
            self._save_lock(self.lock())
        return {"disabled": targets, "restart_required": False,
                "note": "Python packages were kept; already imported modules stay in memory until restart"}

    def uninstall(self, ext_id: str) -> dict:
        """Remove a managed copy or a link. Shared Python packages are never removed here."""
        rec = self._record(ext_id)
        if rec.location == "bundled":
            raise ExtensionServiceError(f"'{ext_id}' is bundled with QUANTA ({rec.path}); disable it instead")
        dependents = sorted(r.id for r in self._active().values() if ext_id in r.manifest.requires)
        if dependents:
            raise ExtensionServiceError(f"{_require(dependents)} '{ext_id}'; uninstall them first",
                                        {"dependents": dependents})
        with self._exclusive():
            was_imported = rec.imported
            self.call_in_main(lambda: self.manager.unload(ext_id, status="uninstalled"))
            if rec.location == "managed":
                shutil.rmtree(rec.path)
            else:
                self.manager.linked = [p for p in self.manager.linked if Path(p).resolve() != rec.path.resolve()]
            lock = self.lock()
            lock["extensions"].pop(ext_id, None)
            self.manager.disabled.discard(ext_id)
            self._save_lock(lock)
            self.call_in_main(self.manager.refresh)  # a bundled copy it shadowed may take over
        return {"uninstalled": ext_id, "restart_required": False,
                "note": ("its modules stay in memory until restart; " if was_imported else "")
                + "Python packages were kept; review them under removable packages",
                "removable_packages": self.removable_packages()["removable"]}

    # ------------------------------------------------------------------ repairing one extension
    def missing_requirements(self, ext_id: str) -> list[str]:
        """Requirements from the extension's manifest (and nothing else) that the environment lacks."""
        rec = self._record(ext_id)
        installed = self.backend.installed()
        out = []
        for dep in rec.manifest.python_dependencies:
            req = Requirement(dep)
            if applies(req) and not satisfied_by(req, installed.get(norm(req.name))):
                out.append(dep)
        return out

    def install_dependencies(self, ext_id: str, approve: bool = False, background: bool = True) -> Job:
        """Install the Python packages an installed extension declares but the environment lacks.
        The package list always comes from the extension's manifest, never from the caller."""
        if approve is not True:
            raise ApprovalRequired("installing packages requires explicit approval")
        needed = self.missing_requirements(ext_id)
        if not needed:
            raise ExtensionServiceError(f"'{ext_id}' has no missing Python dependencies")
        job = Job(uuid.uuid4().hex[:12], "", kind="install_deps", extension=ext_id)
        if self.backend.available():
            job.error_kind = "no_uv"
            raise ExtensionServiceError(DEPS_MESSAGES["no_uv"], {"error_kind": "no_uv",
                                                                 "output": self.backend.available()})
        if not self._mutex.acquire(blocking=False):
            raise ExtensionServiceError("another extension operation is in progress")
        self.jobs[job.id] = job
        if background:
            threading.Thread(target=self._run_deps_job, args=(job, needed), name=f"quanta-deps-{job.id}",
                             daemon=True).start()
        else:
            self._run_deps_job(job, needed)
        return job

    def _fail_deps(self, job: Job, kind: str, output: str = "") -> None:
        if output:
            job.log.append(output[-4000:])
        job.error_kind, job.error = kind, DEPS_MESSAGES[kind]
        job.finished = time.time()
        self._say(job, "failed", job.error, "failed")

    def _run_deps_job(self, job: Job, needed: list[str]) -> None:
        ext_id = job.extension
        changes: list[dict] = []
        try:
            self._say(job, "verify", f"packages for {ext_id}: {', '.join(needed)}")
            constraints, keep = self._constraints({ext_id})
            unbuilt = [d for d in needed if needs_build(Requirement(d))]
            if unbuilt:
                return self._fail_deps(job, "build", "; ".join(f"{d} {BUILD_REQUIRED}" for d in unbuilt))
            self._say(job, "resolve", "checking that the packages fit with the rest of QUANTA")
            res = self.backend.resolve(needed, constraints)
            if not res.ok:
                kind = "build" if res.build_required else classify_install_failure(res.output + (res.error or ""))
                return self._fail_deps(job, kind, res.output or res.error or "")
            closure = requirement_closure([r for reqs in keep.values() for r in reqs], self.backend.requires())
            harmed = []
            for ch in res.changes:
                roots = closure.get(norm(ch.name), set())
                users = sorted(o for o, reqs in keep.items() if roots & set(reqs))
                if ch.action in ("downgrade", "remove") and users:
                    harmed.append(f"{ch.name} would change from {ch.old} to {ch.new or 'none'}, "
                                  f"but {', '.join(users)} use it")
            if harmed:
                return self._fail_deps(job, "conflict", "\n".join(harmed) + "\n" + res.output)
            imported = imported_distributions()
            restart = [f"{c.name} {c.old} is already imported; the {c.action} needs a restart"
                       for c in res.changes if c.old is not None and norm(c.name) in imported]

            self._say(job, "python", f"installing with {self.backend.name}: {', '.join(needed)}")
            ins = self.backend.install(needed, constraints, log=lambda line: self._say(job, "python", line))
            changes = [c.to_dict() for c in ins.changes]
            if not ins.ok:
                return self._fail_deps(job, classify_install_failure(ins.output + (ins.error or "")),
                                       ins.output or ins.error or "")

            lock = self.lock()
            for c in ins.changes:
                key = norm(c.name)
                if c.new is None:
                    lock["packages"].pop(key, None)
                    continue
                entry = lock["packages"].setdefault(key, {"installed_for": []})
                entry["version"] = c.new
                entry["installed_for"] = sorted(set(entry["installed_for"]) | {ext_id})
            self._save_lock(lock)

            self.restart_reasons += restart
            self._say(job, "load", f"loading {ext_id}")
            rec = self.manager.active().get(ext_id)
            if rec is not None and rec.status != LOADED:
                loaded = self.call_in_main(self.manager.refresh)
            else:
                loaded = []
            st = self._status(ext_id)
            if st["status"] != LOADED and st["status"] != "disabled":
                self._say(job, "load", f"{ext_id}: {st['status']}" + (f" ({st['error']})" if st["error"] else ""))
            job.result = {"installed": [c["name"] for c in changes], "python_changes": changes, "loaded": loaded,
                          "extension": st, "restart_required": bool(restart), "restart_reasons": restart}
            job.finished = time.time()
            self._say(job, "done", "packages installed" + ("; restart required" if restart else ""), "succeeded")
        except Exception as exc:
            log.error("dependency job %s crashed:\n%s", job.id, traceback.format_exc())
            job.log.append(f"{type(exc).__name__}: {exc}")
            self._fail_deps(job, "other")
        finally:
            self._mutex.release()

    def retry(self) -> list[str]:
        with self._exclusive():
            return self.call_in_main(self.manager.refresh)

    # ------------------------------------------------------------------ packages
    def _requirement_roots(self) -> dict[str, list[str]]:
        roots: dict[str, list[str]] = {"QUANTA core": core_requirements()}
        for r in self._active().values():  # installed extensions, enabled or not
            roots[r.id] = list(r.manifest.python_dependencies)
        for ext_id, e in self.lock()["extensions"].items():
            roots.setdefault(ext_id, list(e.get("python_requirements", [])))
        return roots

    def removable_packages(self) -> dict:
        """Packages QUANTA installed for extensions that no installed extension (or the core) needs.
        Packages QUANTA did not install are never offered."""
        lock = self.lock()
        installed = self.backend.installed()
        roots = self._requirement_roots()
        closure = requirement_closure([q for reqs in roots.values() for q in reqs], self.backend.requires())
        removable, kept = [], []
        for name, info in sorted(lock["packages"].items()):
            if name not in installed:
                continue
            row = {"name": name, "version": installed[name], "installed_for": info.get("installed_for", [])}
            via = closure.get(name, set())
            users = sorted(o for o, reqs in roots.items() if via & set(reqs))
            if users or name in PROTECTED:
                kept.append(dict(row, required_by=users or ["protected"]))
            else:
                removable.append(row)
        return {"removable": removable, "kept": kept}

    def remove_packages(self, names: list[str], approve: bool = False) -> dict:
        if approve is not True:
            raise ApprovalRequired("removing packages requires explicit approval")
        info = self.removable_packages()
        allowed = {r["name"] for r in info["removable"]}
        kept = {r["name"]: r["required_by"] for r in info["kept"]}
        wanted = sorted({norm(n) for n in names})
        refused = {n: (f"required by {', '.join(kept[n])}" if n in kept else "not installed by QUANTA")
                   for n in wanted if n not in allowed}
        if refused:
            raise ExtensionServiceError("refusing to remove: " + "; ".join(f"{k} ({v})" for k, v in refused.items()),
                                        {"refused": refused})
        if not wanted:
            return {"removed": [], "restart_required": False, "output": ""}
        problem = self.backend.available()
        if problem:
            raise ExtensionServiceError(problem)
        with self._exclusive():
            output: list[str] = []
            res = self.backend.uninstall(wanted, log=output.append)
            if not res.ok:
                raise ExtensionServiceError(f"package removal failed: {res.error}", {"output": res.output})
            lock = self.lock()
            for n in wanted:
                lock["packages"].pop(n, None)
            self._save_lock(lock)
        restart = sorted(set(wanted) & imported_distributions())
        if restart:
            self.restart_reasons.append(f"removed packages are still imported: {', '.join(restart)}")
        return {"removed": wanted, "restart_required": bool(restart), "output": "\n".join(output)}

    # ------------------------------------------------------------------ inventory
    def inventory(self) -> dict:
        installed = self.backend.installed()
        lock = self.lock()
        active = self.manager.active()
        out = []
        for key, r in self.manager.records.items():
            d = r.to_dict()
            d["active"] = key == r.id
            d["enabled"] = r.id not in self.manager.disabled
            d["version"] = r.manifest.version if r.manifest else None
            m = r.manifest
            if m is not None:
                py = []
                for dep in m.python_dependencies:
                    req = Requirement(dep)
                    have = installed.get(norm(req.name))
                    py.append({"requirement": dep, "installed": have,
                               "status": "not_applicable" if not applies(req) else "missing" if have is None
                               else "satisfied" if satisfied_by(req, have) else "incompatible"})
                ext = []
                for dep_id, spec in list(m.requires.items()) + list(m.optional_requires.items()):
                    opt = dep_id in m.optional_requires
                    other = active.get(dep_id)
                    v = other.manifest.version if other and other.manifest else None
                    if v is None:
                        status = "not_installed" if opt else "missing"
                    elif not _spec_ok(spec, v):
                        status = "incompatible"
                    else:
                        status = "satisfied" if other.status == LOADED else other.status
                    ext.append({"id": dep_id, "spec": spec, "optional": opt, "installed_version": v,
                                "status": status})
                d["dependencies"] = {"python": py, "extensions": ext,
                                     "system": [check_system(s) for s in m.system_dependencies]}
                d["compatibility"] = {"quanta": m.quanta or None, "python": m.python or None,
                                      "quanta_ok": _quanta_ok(m) is None, "python_ok": python_ok(m) is None}
                d["dependents"] = self.manager.dependents(r.id, loaded_only=False) if d["active"] else []
                d["installable_python"] = [p["requirement"] for p in py
                                           if p["status"] in ("missing", "incompatible")] if d["active"] else []
            d["lock"] = lock["extensions"].get(r.id) if d["active"] else None
            actions = []
            if d["active"] and m is not None:
                actions.append("enable" if r.id in self.manager.disabled else "disable")
                if r.location in ("managed", "linked"):
                    actions.append("uninstall")
                if r.status not in (LOADED, SHADOWED) and r.id not in self.manager.disabled:
                    actions.append("retry")
            d["actions"] = actions
            out.append(d)
        return {"extensions": out, "restart_required": bool(self.restart_reasons),
                "restart_reasons": list(self.restart_reasons),
                "installer": {"name": self.backend.name, "problem": self.backend.available()},
                "lock_file": str(self.lock_path), "managed_dir": str(self.managed_dir)}

    def freeze(self) -> dict:
        """The lock file plus bundled extensions and the exact versions of every required package."""
        lock = self.lock()
        bundled = {r.id: {"version": r.manifest.version, "path": str(r.path)}
                   for r in self._active().values() if r.location == "bundled"}
        roots = [q for reqs in self._requirement_roots().values() for q in reqs]
        closure = requirement_closure(roots, self.backend.requires())
        env = self.backend.installed()
        return dict(lock, bundled=bundled, quanta=quanta.__version__,
                    environment={n: env[n] for n in sorted(closure) if n in env})
