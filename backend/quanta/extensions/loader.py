"""Extension discovery and loading. A broken extension never prevents startup."""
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
from quanta.registry.nodes import NodeRegistry
from quanta.types.registry import TypeRegistry

log = logging.getLogger("quanta.extensions")

LOADED, FAILED, DISABLED, INCOMPATIBLE, MISSING_DEPENDENCY = "loaded", "failed", "disabled", "incompatible", "missing_dependency"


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

    @property
    def id(self) -> str:
        return self.manifest.id if self.manifest else self.path.name

    def to_dict(self) -> dict:
        return {"id": self.id, "path": str(self.path), "status": self.status, "error": self.error,
                "traceback": self.traceback, "nodes": self.nodes, "types": self.types, "log": self.log,
                "manifest": self.manifest.to_dict() if self.manifest else None}


def _module_name(ext_id: str) -> str:
    return "quanta_ext_" + re.sub(r"[^a-z0-9_]", "_", ext_id)


def _missing_python_deps(deps: list[str]) -> list[str]:
    missing = []
    for d in deps:
        req = Requirement(d)
        if req.marker is not None and not req.marker.evaluate():
            continue
        try:
            installed = importlib.metadata.version(req.name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(f"{d} (not installed)")
            continue
        if req.specifier and not req.specifier.contains(installed, prereleases=True):
            missing.append(f"{d} (installed {installed})")
    return missing


class ExtensionManager:
    def __init__(self, nodes: NodeRegistry, types: TypeRegistry, search_paths: list[Path] | None = None,
                 disabled: set[str] | None = None, core_version: str = quanta.__version__) -> None:
        self.nodes, self.types = nodes, types
        self.search_paths = [Path(p) for p in (search_paths or [])]
        self.disabled = set(disabled or ())
        self.core_version = core_version
        self.records: dict[str, ExtensionRecord] = {}
        self._preview_undo: list = []

    def discover(self) -> list[ExtensionRecord]:
        found: list[ExtensionRecord] = []
        for root in self.search_paths:
            if not root.is_dir():
                continue
            for d in sorted(p for p in root.iterdir() if p.is_dir()):
                if not (d / MANIFEST_NAME).exists():
                    continue
                rec = ExtensionRecord(path=d)
                try:
                    rec.manifest = load_manifest(d)
                except ManifestError as exc:
                    rec.status, rec.error = FAILED, str(exc)
                found.append(rec)
        return found

    def load_all(self) -> list[ExtensionRecord]:
        records = self.discover()
        by_id: dict[str, ExtensionRecord] = {}
        for rec in records:
            if rec.manifest and rec.manifest.id in by_id:
                rec.status = FAILED
                rec.error = f"duplicate extension id '{rec.manifest.id}' (also at {by_id[rec.manifest.id].path})"
                continue
            by_id[rec.id] = rec

        order, state = [], {}

        def visit(ext_id: str, chain: tuple[str, ...]) -> None:
            if state.get(ext_id) == "done":
                return
            if ext_id in chain:
                rec = by_id[ext_id]
                rec.status, rec.error = FAILED, "circular extension dependency: " + " -> ".join(chain + (ext_id,))
                return
            rec = by_id[ext_id]
            if rec.manifest:
                for dep in rec.manifest.requires:
                    if dep in by_id:
                        visit(dep, chain + (ext_id,))
            state[ext_id] = "done"
            order.append(ext_id)

        for ext_id in list(by_id):
            visit(ext_id, ())

        for ext_id in order:
            self._load_one(by_id[ext_id], by_id)
        self.records = {}
        for r in records:  # a duplicate id must not shadow the copy that actually loaded
            key = r.id if r.id not in self.records else f"{r.id}@{r.path.name}"
            self.records[key] = r
        for rec in records:
            if rec.status in (FAILED, INCOMPATIBLE, MISSING_DEPENDENCY):
                log.warning("extension %s: %s: %s", rec.id, rec.status, rec.error)
        return records

    def _load_one(self, rec: ExtensionRecord, by_id: dict[str, ExtensionRecord]) -> None:
        if rec.status == FAILED or rec.manifest is None:
            return
        m = rec.manifest
        if m.id in self.disabled:
            rec.status = DISABLED
            return
        if m.quanta and not SpecifierSet(m.quanta).contains(Version(self.core_version), prereleases=True):
            rec.status, rec.error = INCOMPATIBLE, f"requires QUANTA {m.quanta}, this is {self.core_version}"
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
        missing = _missing_python_deps(m.python_dependencies)
        if missing:
            rec.status, rec.error = MISSING_DEPENDENCY, "missing Python dependencies: " + ", ".join(missing)
            return

        mod_name = _module_name(m.id)
        api = ExtensionAPI(m.id, m.path)
        try:
            module = self._import(mod_name, m)
            entry_mod, func_name = m.entry.split(":", 1)
            target = module if entry_mod in ("", "__init__") else importlib.import_module(f"{mod_name}.{entry_mod}")
            register = getattr(target, func_name, None)
            if not callable(register):
                raise ManifestError(f"entry point '{m.entry}' is not a callable")
            register(api)
            self._commit(api, rec)
            rec.status = LOADED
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

    def versions(self) -> dict[str, str]:
        return {r.id: r.manifest.version for r in self.records.values() if r.manifest and r.status == LOADED}
