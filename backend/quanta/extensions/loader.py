"""Extension discovery and loading. A broken extension never prevents startup.

Extension locations, by precedence (an extension id found in several keeps the highest one;
the others are reported as ``shadowed``):

  linked   directories loaded in place (editable installs), recorded in the lock file
  managed  copies installed by the extension manager (<data_dir>/extensions/<id>)
  bundled  the configured search paths (./extensions by default)
"""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import logging
import re
import sys
import traceback as tb
from dataclasses import dataclass, field
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

import quanta
from quanta.extensions.api import ExtensionAPI
from quanta.extensions.manifest import MANIFEST_NAME, Manifest, ManifestError, load_manifest
from quanta.extensions.packages import applies, satisfied_by
from quanta.extensions.system import check as check_system
from quanta.registry.nodes import NodeRegistry
from quanta.types.registry import TypeRegistry

log = logging.getLogger("quanta.extensions")

LOADED, FAILED, DISABLED, INCOMPATIBLE, MISSING_DEPENDENCY = "loaded", "failed", "disabled", "incompatible", "missing_dependency"
SHADOWED = "shadowed"
PRIORITY = {"linked": 3, "managed": 2, "bundled": 1}


@dataclass
class ExtensionRecord:
    path: Path
    manifest: Manifest | None = None
    status: str = "discovered"
    error: str | None = None
    traceback: str | None = None
    nodes: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    location: str = "bundled"
    imported: bool = False          # its Python code has run in this process
    _previews: list = field(default_factory=list, repr=False)

    @property
    def id(self) -> str:
        return self.manifest.id if self.manifest else self.path.name

    def to_dict(self) -> dict:
        return {"id": self.id, "path": str(self.path), "status": self.status, "error": self.error,
                "traceback": self.traceback, "nodes": self.nodes, "types": self.types, "log": self.log,
                "location": self.location, "imported": self.imported,
                "manifest": self.manifest.to_dict() if self.manifest else None}


def _module_name(ext_id: str) -> str:
    return "quanta_ext_" + re.sub(r"[^a-z0-9_]", "_", ext_id)


def missing_python_deps(deps: list[str], installed: dict[str, str] | None = None) -> list[str]:
    from quanta.extensions.packages import norm
    missing = []
    for d in deps:
        req = Requirement(d)
        if not applies(req):
            continue
        if installed is not None:
            version = installed.get(norm(req.name))
        else:
            try:
                version = importlib.metadata.version(req.name)
            except importlib.metadata.PackageNotFoundError:
                version = None
        if version is None:
            missing.append(f"{d} (not installed)")
        elif not satisfied_by(req, version):
            missing.append(f"{d} (installed {version})")
    return missing


_missing_python_deps = missing_python_deps  # backwards-compatible name


def missing_system_deps(m: Manifest) -> list[str]:
    out = []
    for dep in m.system_dependencies:
        if dep.optional:
            continue
        r = check_system(dep)
        if r["status"] != "found":
            hint = f": {r['instructions']}" if r["instructions"] else (f" (see {dep.url})" if dep.url else "")
            out.append(f"{dep.name} ({dep.kind} '{dep.target}' not found){hint}")
    return out


def python_ok(m: Manifest) -> str | None:
    if m.python:
        here = ".".join(map(str, sys.version_info[:3]))
        if not SpecifierSet(m.python).contains(Version(here), prereleases=True):
            return f"requires Python {m.python}, this is {here}"
    return None


class ExtensionManager:
    def __init__(self, nodes: NodeRegistry, types: TypeRegistry, search_paths: list[Path] | None = None,
                 disabled: set[str] | None = None, core_version: str = quanta.SDK_COMPATIBILITY_VERSION,
                 managed_dir: Path | None = None, linked: list[Path] | None = None) -> None:
        self.nodes, self.types = nodes, types
        self.search_paths = [Path(p) for p in (search_paths or [])]
        self.managed_dir = Path(managed_dir) if managed_dir else None
        self.linked = [Path(p) for p in (linked or [])]
        self.disabled = set(disabled or ())
        self.core_version = core_version
        self.records: dict[str, ExtensionRecord] = {}
        self._preview_undo: list = []
        # distribution name -> version provider for dependency checks (default: this interpreter)
        self.package_versions = None

    # ----- discovery -----
    def _scan(self, root: Path, location: str) -> list[ExtensionRecord]:
        if not root.is_dir():
            return []
        dirs = [root] if (root / MANIFEST_NAME).exists() else sorted(p for p in root.iterdir() if p.is_dir())
        out = []
        for d in dirs:
            if not (d / MANIFEST_NAME).exists():
                continue
            rec = ExtensionRecord(path=d, location=location)
            try:
                rec.manifest = load_manifest(d)
            except ManifestError as exc:
                rec.status, rec.error = FAILED, str(exc)
            out.append(rec)
        return out

    def discover(self) -> list[ExtensionRecord]:
        found: list[ExtensionRecord] = []
        for p in self.linked:
            found += self._scan(p, "linked")
        if self.managed_dir is not None:
            found += self._scan(self.managed_dir, "managed")
        for root in self.search_paths:
            found += self._scan(root, "bundled")
        return found

    def _select(self, records: list[ExtensionRecord]) -> dict[str, ExtensionRecord]:
        """Pick one record per id: highest location precedence wins; same precedence is an error."""
        by_id: dict[str, ExtensionRecord] = {}
        for rec in records:
            if rec.manifest is None:
                continue
            cur = by_id.get(rec.id)
            if cur is None:
                by_id[rec.id] = rec
            elif PRIORITY[rec.location] > PRIORITY[cur.location]:
                cur.status, cur.error = SHADOWED, f"shadowed by the {rec.location} copy at {rec.path}"
                by_id[rec.id] = rec
            elif PRIORITY[rec.location] < PRIORITY[cur.location]:
                rec.status, rec.error = SHADOWED, f"shadowed by the {cur.location} copy at {cur.path}"
            else:
                rec.status = FAILED
                rec.error = f"duplicate extension id '{rec.id}' (also at {cur.path})"
        return by_id

    def _order(self, by_id: dict[str, ExtensionRecord]) -> list[str]:
        order, state = [], {}

        def visit(ext_id: str, chain: tuple[str, ...]) -> None:
            if state.get(ext_id) == "done":
                return
            if ext_id in chain:
                cycle = chain[chain.index(ext_id):] + (ext_id,)
                for member in cycle[:-1]:
                    r = by_id[member]
                    if r.status not in (FAILED,):
                        r.status, r.error = FAILED, "circular extension dependency: " + " -> ".join(cycle)
                return
            rec = by_id[ext_id]
            if rec.manifest:
                for dep in list(rec.manifest.requires) + list(rec.manifest.optional_requires):
                    if dep in by_id:
                        visit(dep, chain + (ext_id,))
            state[ext_id] = "done"
            order.append(ext_id)

        for ext_id in list(by_id):
            visit(ext_id, ())
        return order

    def _store(self, records: list[ExtensionRecord]) -> None:
        self.records = {}
        for r in records:  # a duplicate id must not shadow the copy that actually loaded
            key = r.id if r.id not in self.records else f"{r.id}@{r.path.name}"
            if r.id in self.records and r.status not in (FAILED, SHADOWED) and \
                    self.records[r.id].status in (FAILED, SHADOWED):
                old = self.records.pop(r.id)
                self.records[f"{old.id}@{old.path.name}"] = old
                key = r.id
            self.records[key] = r

    def load_all(self) -> list[ExtensionRecord]:
        records = self.discover()
        by_id = self._select(records)
        for ext_id in self._order(by_id):
            self._load_one(by_id[ext_id], by_id)
        self._store(records)
        for rec in records:
            if rec.status in (FAILED, INCOMPATIBLE, MISSING_DEPENDENCY):
                log.warning("extension %s: %s: %s", rec.id, rec.status, rec.error)
        return records

    def active(self) -> dict[str, ExtensionRecord]:
        """The record that represents each extension id (not shadowed or duplicate copies)."""
        return {r.id: r for k, r in self.records.items() if k == r.id}

    # ----- hot (re)loading -----
    def refresh(self) -> list[str]:
        """Rediscover and load every extension that is not loaded yet (newly installed or newly
        enabled). Loaded extensions are left untouched. Returns the ids that were loaded."""
        old = self.active()
        records = self.discover()
        for i, rec in enumerate(records):  # keep the existing record objects of loaded extensions
            prev = old.get(rec.id)
            if prev is not None and prev.status == LOADED and prev.path.resolve() == rec.path.resolve():
                records[i] = prev
        by_id = self._select(records)
        loaded = []
        for ext_id in self._order(by_id):
            rec = by_id[ext_id]
            if rec.status == LOADED:
                continue
            self._load_one(rec, by_id)  # fresh records from discover(); failures keep their reason
            if rec.status == LOADED:
                loaded.append(ext_id)
        self._store(records)
        return loaded

    def unload(self, ext_id: str, status: str = DISABLED, reason: str | None = None) -> None:
        """Remove an extension's registrations. Its Python modules stay imported until restart."""
        rec = self.active().get(ext_id)
        if rec is None:
            raise KeyError(ext_id)
        if rec.status == LOADED:
            for td, old in reversed(rec._previews):
                td.preview = old
            rec._previews = []
            self.nodes.unregister_owner(ext_id)
            self.types.unregister_owner(ext_id)
            rec.nodes, rec.types = [], []
        rec.status, rec.error = status, reason

    def dependents(self, ext_id: str, loaded_only: bool = True) -> list[str]:
        """Extensions that (transitively) require ext_id."""
        act = self.active()
        out: list[str] = []
        frontier = [ext_id]
        while frontier:
            cur = frontier.pop()
            for r in act.values():
                if r.manifest and cur in r.manifest.requires and r.id not in out and r.id != ext_id:
                    if not loaded_only or r.status == LOADED:
                        out.append(r.id)
                        frontier.append(r.id)
        return out

    # ----- loading one extension -----
    def _load_one(self, rec: ExtensionRecord, by_id: dict[str, ExtensionRecord]) -> None:
        if rec.status in (FAILED, SHADOWED) or rec.manifest is None:
            return
        m = rec.manifest
        if m.id in self.disabled:
            rec.status = DISABLED
            return
        if m.quanta and not SpecifierSet(m.quanta).contains(Version(self.core_version), prereleases=True):
            rec.status, rec.error = INCOMPATIBLE, f"requires QUANTA {m.quanta}, this is {self.core_version}"
            return
        bad_py = python_ok(m)
        if bad_py:
            rec.status, rec.error = INCOMPATIBLE, bad_py
            return
        for dep_id, spec in m.requires.items():
            dep = by_id.get(dep_id)
            if dep is None or dep.status != LOADED:
                why = "not installed" if dep is None else f"status '{dep.status}'"
                rec.status, rec.error = MISSING_DEPENDENCY, f"requires extension '{dep_id}' ({why})"
                return
            if spec and not SpecifierSet(spec).contains(Version(dep.manifest.version), prereleases=True):
                rec.status = MISSING_DEPENDENCY
                rec.error = f"requires '{dep_id}' {spec}, installed {dep.manifest.version}"
                return
        missing = missing_python_deps(m.python_dependencies,
                                      self.package_versions() if self.package_versions else None)
        if missing:
            rec.status, rec.error = MISSING_DEPENDENCY, "missing Python dependencies: " + ", ".join(missing)
            return
        missing = missing_system_deps(m)
        if missing:
            rec.status, rec.error = MISSING_DEPENDENCY, "missing system prerequisites: " + "; ".join(missing)
            return

        mod_name = _module_name(m.id)
        api = ExtensionAPI(m.id, m.path)
        try:
            for name in [k for k in sys.modules if k == mod_name or k.startswith(mod_name + ".")]:
                del sys.modules[name]  # a re-enabled extension imports fresh
            rec.imported = True
            module = self._import(mod_name, m)
            entry_mod, func_name = m.entry.split(":", 1)
            target = module if entry_mod in ("", "__init__") else importlib.import_module(f"{mod_name}.{entry_mod}")
            register = getattr(target, func_name, None)
            if not callable(register):
                raise ManifestError(f"entry point '{m.entry}' is not a callable")
            register(api)
            self._commit(api, rec)
            rec.status, rec.error, rec.traceback = LOADED, None, None
            rec.log.append(f"loaded {len(rec.nodes)} nodes, {len(rec.types)} types")
        except Exception as exc:
            for td, old in reversed(self._preview_undo):
                td.preview = old
            self.nodes.unregister_owner(m.id)
            self.types.unregister_owner(m.id)
            for name in [k for k in sys.modules if k == mod_name or k.startswith(mod_name + ".")]:
                del sys.modules[name]
            rec.status, rec.error = FAILED, f"{type(exc).__name__}: {exc}"
            rec.traceback = "".join(tb.format_exception(exc))
            rec.nodes, rec.types = [], []

    @staticmethod
    def _import(mod_name: str, m: Manifest):
        init = m.path / "__init__.py"
        spec = importlib.util.spec_from_file_location(mod_name, init, submodule_search_locations=[str(m.path)])
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot import {init}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        return module

    def _commit(self, api: ExtensionAPI, rec: ExtensionRecord) -> None:
        ext_id = api.extension_id
        self._preview_undo = []
        for td in api.staged_types:
            if not td.id.startswith(ext_id + "."):
                raise ValueError(f"type id '{td.id}' must start with '{ext_id}.'")
            self.types.register(td)
            rec.types.append(td.id)
        for src, dst in api.staged_rules:
            self.types.add_compatibility(src, dst, owner=ext_id)
        for type_id, fn in api.staged_previews:
            td = self.types.get(type_id)
            if td.owner != ext_id and td.preview is not None:
                raise ValueError(f"type '{type_id}' already has a preview handler")
            self._preview_undo.append((td, td.preview))
            td.preview = fn
        for cls in api.staged_nodes:
            self.nodes.register(cls, owner=ext_id)
            rec.nodes.append(cls.identifier)
        rec._previews = [(td, old) for td, old in self._preview_undo if td.owner != ext_id]

    def versions(self) -> dict[str, str]:
        return {r.id: r.manifest.version for r in self.active().values() if r.manifest and r.status == LOADED}
