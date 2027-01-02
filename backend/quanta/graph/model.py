"""Workflow model (quanta.workflow format). Unknown fields are preserved on every object."""
from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

FORMAT = "quanta.workflow"
SCHEMA_VERSION = 1


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class Position(_Open):
    x: float = 0.0
    y: float = 0.0


class NodeInstance(_Open):
    id: str
    type: str
    version: str | None = None
    title: str | None = None
    position: Position = Field(default_factory=Position)
    parameters: dict[str, Any] = Field(default_factory=dict)
    disabled: bool = False
    # Autonomous scheduling per instance (start at run, request on arming). Off still reacts to fresh upstream data and
    # explicit events. None (files older than the switch) behaves as true.
    auto_run: bool | None = None
    timing: dict[str, Any] = Field(default_factory=dict)  # auto, busy, queue_size, max_parallel
    # Per-instance ports for nodes with a dynamic interface (see quanta.sdk.interface). None = class default.
    interface: list[dict[str, Any]] | None = None
    # For core.subgraph instances: the key of the definition in Workflow.subgraphs.
    subgraph: str | None = None


class PortRef(_Open):
    node: str
    port: str


class Connection(_Open):
    id: str | None = None
    source: PortRef
    target: PortRef

    @property
    def key(self) -> str:
        return self.id or f"{self.source.node}.{self.source.port}->{self.target.node}.{self.target.port}"


class Requirements(_Open):
    extensions: dict[str, str] = Field(default_factory=dict)


class SubgraphDef(_Open):
    """A subgraph (composite node) definition. Its graph talks to the outside through
    core.group_input / core.group_output nodes whose ports are the definition's interface."""

    id: str = ""
    name: str = "Subgraph"
    description: str = ""
    category: str = "Subgraphs"
    version: str = "1.0.0"
    interface: list[dict[str, Any]] = Field(default_factory=list)
    # Exposed parameters: {"name", "node", "parameter", "display_name"?, "description"?}
    parameters: list[dict[str, Any]] = Field(default_factory=list)
    nodes: list[NodeInstance] = Field(default_factory=list)
    connections: list[Connection] = Field(default_factory=list)
    requirements: Requirements = Field(default_factory=Requirements)
    ui: dict[str, Any] = Field(default_factory=dict)
    # Where a reusable composite was copied from: {"composite": id, "version": v}
    source: dict[str, Any] | None = None

    def node(self, node_id: str) -> NodeInstance | None:
        return next((n for n in self.nodes if n.id == node_id), None)


def _drop_null_fields(nodes: list[dict]) -> None:
    for n in nodes:
        for key in ("interface", "subgraph"):
            if n.get(key) is None:
                n.pop(key, None)


class Workflow(_Open):
    format: Literal["quanta.workflow"] = FORMAT
    schema_version: int = SCHEMA_VERSION
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str = "Untitled workflow"
    description: str = ""
    settings: dict[str, Any] = Field(default_factory=dict)
    requirements: Requirements = Field(default_factory=Requirements)
    nodes: list[NodeInstance] = Field(default_factory=list)
    connections: list[Connection] = Field(default_factory=list)
    ui: dict[str, Any] = Field(default_factory=dict)
    subgraphs: dict[str, SubgraphDef] = Field(default_factory=dict)

    def node(self, node_id: str) -> NodeInstance | None:
        return next((n for n in self.nodes if n.id == node_id), None)

    def to_dict(self) -> dict:
        data = self.model_dump(mode="json", exclude_none=False)
        _drop_null_fields(data["nodes"])
        for d in data["subgraphs"].values():
            _drop_null_fields(d["nodes"])
            if d.get("source") is None:
                d.pop("source", None)
        if not data["subgraphs"]:
            data.pop("subgraphs")
        return data
