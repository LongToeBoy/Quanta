"""Loading, saving and migrating workflow files."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from quanta.graph.model import FORMAT, SCHEMA_VERSION, Workflow


class WorkflowFormatError(Exception):
    pass


# MIGRATIONS[n] upgrades a raw dict from schema_version n to n + 1.
MIGRATIONS: dict[int, Callable[[dict], dict]] = {}


def migrate(data: dict) -> dict:
    if not isinstance(data, dict):
        raise WorkflowFormatError("workflow must be a JSON object")
    fmt = data.get("format", FORMAT)
    if fmt != FORMAT:
        raise WorkflowFormatError(f"not a QUANTA workflow (format={fmt!r})")
    version = data.get("schema_version", 1)
    if not isinstance(version, int) or version < 1:
        raise WorkflowFormatError(f"invalid schema_version {version!r}")
    if version > SCHEMA_VERSION:
        raise WorkflowFormatError(
            f"workflow uses schema_version {version}, this QUANTA supports up to {SCHEMA_VERSION}; upgrade QUANTA")
    while version < SCHEMA_VERSION:
        data = MIGRATIONS[version](dict(data))
        version += 1
        data["schema_version"] = version
    return data


def workflow_from_dict(data: dict) -> Workflow:
    return Workflow.model_validate(migrate(data))


def load_workflow(path: str | Path) -> Workflow:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise WorkflowFormatError(f"{path}: invalid JSON: {exc}") from None
    return workflow_from_dict(data)


def save_workflow(workflow: Workflow, path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(workflow.to_dict(), indent=2), encoding="utf-8")
    tmp.replace(p)


def update_requirements(workflow: Workflow, nodes, extension_versions: dict[str, str]) -> None:
    """Record which extensions (and versions) the workflow's nodes come from.

    Requirements for nodes whose definitions are missing are kept as they were.
    """
    reqs = dict(workflow.requirements.extensions)
    for inst in [*workflow.nodes, *(n for d in workflow.subgraphs.values() for n in d.nodes)]:
        cls = nodes.get(inst.type)
        if cls is None:
            continue
        inst.version = cls.version
        owner = nodes.owner(inst.type)
        if owner and owner != "core":
            reqs[owner] = extension_versions.get(owner, reqs.get(owner, ""))
    workflow.requirements.extensions = reqs
