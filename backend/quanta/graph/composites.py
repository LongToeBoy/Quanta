"""Reusable composite definitions: subgraph definitions saved outside any workflow.

A composite file holds one :class:`SubgraphDef` plus every definition it depends on (nested
subgraphs), so it is self-contained. Using a composite copies it into the workflow's
``subgraphs`` under ``<id>@<version>`` with ``source = {"composite": id, "version": v}``: the
workflow stays runnable without the library and is pinned to the version it was built with.
Saving a newer version never changes existing workflows; :func:`instantiate` with the new
version adds a separate definition.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from quanta.graph.model import NodeInstance, Position, SubgraphDef, Workflow
from quanta.graph.subgraph import SUBGRAPH, SubgraphError

COMPOSITE_FORMAT = "quanta.composite"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,63}$")
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.\-+]{0,31}$")


def dependencies(subgraphs: dict[str, SubgraphDef], root: str) -> list[str]:
    """Definitions reachable from ``root`` (excluding it). Raises SubgraphError on recursion or a missing one."""
    order: list[str] = []

    def visit(key: str, stack: list[str]) -> None:
        d = subgraphs.get(key)
        if d is None:
            raise SubgraphError(f"subgraph definition '{key}' is missing")
        for n in d.nodes:
            if n.type != SUBGRAPH:
                continue
            ref = n.subgraph or ""
            if ref in stack or ref == key:
                raise SubgraphError("recursive subgraph: " + " -> ".join([*stack, key, ref]))
            if ref not in order:
                visit(ref, [*stack, key])
                order.append(ref)

    visit(root, [])
    return order


def _rewrite(defn: SubgraphDef, mapping: dict[str, str]) -> SubgraphDef:
    d = defn.model_copy(deep=True)
    for n in d.nodes:
        if n.type == SUBGRAPH and n.subgraph in mapping:
            n.subgraph = mapping[n.subgraph]
    return d


class CompositeStore:
    """Composite files in ``<root>/<id>@<version>.json``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, cid: str, version: str) -> Path:
        if not ID_RE.match(cid or ""):
            raise SubgraphError("composite id must be lowercase letters, digits, '.', '_' or '-'")
        if not VERSION_RE.match(version or ""):
            raise SubgraphError(f"invalid composite version '{version}'")
        return self.root / f"{cid}@{version}.json"

    def save(self, workflow: Workflow, def_id: str, *, composite_id: str | None = None,
             version: str | None = None, overwrite: bool = False) -> dict:
        """Save ``workflow.subgraphs[def_id]`` (with its nested definitions) as a composite."""
        defn = workflow.subgraphs.get(def_id)
        if defn is None:
            raise SubgraphError(f"unknown subgraph definition '{def_id}'")
        deps = dependencies(workflow.subgraphs, def_id)
        cid = composite_id or (defn.source or {}).get("composite") or \
            re.sub(r"[^a-z0-9_.\-]+", "_", defn.name.lower()).strip("_.-") or "composite"
        ver = version or defn.version or "1.0.0"
        path = self._path(cid, ver)
        if path.exists() and not overwrite:
            raise FileExistsError(f"composite '{cid}' version {ver} already exists; use a new version")
        main = defn.model_copy(deep=True, update={"id": cid, "version": ver, "source": None})
        reqs = dict(main.requirements.extensions)
        reqs.update(workflow.requirements.extensions)  # conservative: the workflow's known extensions
        main.requirements.extensions = reqs
        data = {"format": COMPOSITE_FORMAT, "definition": main.model_dump(mode="json"),
                "subgraphs": {k: workflow.subgraphs[k].model_dump(mode="json") for k in deps}}
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
        return self.summary(data)

    @staticmethod
    def summary(data: dict) -> dict:
        d = data["definition"]
        return {"id": d["id"], "version": d.get("version", "1.0.0"), "name": d.get("name", d["id"]),
                "description": d.get("description", ""), "category": d.get("category", "Subgraphs"),
                "interface": d.get("interface", []), "parameters": d.get("parameters", []),
                "requirements": d.get("requirements", {}).get("extensions", {})}

    def load(self, cid: str, version: str | None = None) -> dict:
        if version is None:
            versions = [s["version"] for s in self.list() if s["id"] == cid]
            if not versions:
                raise KeyError(f"no composite '{cid}'")
            version = max(versions, key=_version_key)
        path = self._path(cid, version)
        if not path.exists():
            raise KeyError(f"no composite '{cid}' version {version}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("format") != COMPOSITE_FORMAT:
            raise SubgraphError(f"{path.name} is not a QUANTA composite")
        return data

    def list(self) -> list[dict]:
        out = []
        if self.root.is_dir():
            for p in sorted(self.root.glob("*@*.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if data.get("format") == COMPOSITE_FORMAT:
                        out.append(self.summary(data))
                except (OSError, ValueError, KeyError):
                    continue
        return out

    def delete(self, cid: str, version: str) -> bool:
        path = self._path(cid, version)
        if path.exists():
            path.unlink()
            return True
        return False

    def instantiate(self, workflow: Workflow, cid: str, version: str | None = None, *,
                    container: str | None = None, node_id: str | None = None,
                    position: tuple[float, float] = (0.0, 0.0)) -> tuple[Workflow, str, str]:
        """Copy a composite into the workflow and add an instance. Returns (workflow, def key, node id)."""
        data = self.load(cid, version)
        return add_composite(workflow, data, container=container, node_id=node_id, position=position)


def _version_key(v: str):
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.\-+]", v)]


def add_composite(workflow: Workflow, data: dict, *, container: str | None = None, node_id: str | None = None,
                  position: tuple[float, float] = (0.0, 0.0)) -> tuple[Workflow, str, str]:
    main = SubgraphDef.model_validate(data["definition"])
    key = f"{main.id}@{main.version}"
    nested = {k: SubgraphDef.model_validate(v) for k, v in (data.get("subgraphs") or {}).items()}
    mapping = {k: f"{key}:{k}" for k in nested}
    w = workflow.model_copy(deep=True)
    for k, d in nested.items():
        w.subgraphs.setdefault(mapping[k], _rewrite(d, mapping))
    pinned = _rewrite(main, mapping)
    pinned.source = {"composite": main.id, "version": main.version}
    existing = w.subgraphs.get(key)
    if existing is None:
        w.subgraphs[key] = pinned
    temp = {**w.subgraphs}
    dependencies(temp, key)  # recursion / missing checks on what was added
    g = w if container is None else w.subgraphs.get(container)
    if g is None:
        raise SubgraphError(f"unknown subgraph definition '{container}'")
    if container is not None and (container == key or container in [key, *dependencies(w.subgraphs, key)]):
        raise SubgraphError("a composite cannot be placed inside itself")
    taken = {n.id for n in g.nodes}
    base = node_id or re.sub(r"[^A-Za-z0-9_\-]", "_", main.id)
    nid, i = base, 2
    while nid in taken:
        nid, i = f"{base}{i}", i + 1
    g.nodes.append(NodeInstance(id=nid, type=SUBGRAPH, subgraph=key, title=main.name,
                                position=Position(x=position[0], y=position[1])))
    if container is not None:
        dependencies(w.subgraphs, container)
    return w, key, nid
