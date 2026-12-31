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
    timing: dict[str, Any] = Field(default_factory=dict)  # auto, busy, queue_size, max_parallel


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
    subgraphs: dict[str, Any] = Field(default_factory=dict)

    def node(self, node_id: str) -> NodeInstance | None:
        return next((n for n in self.nodes if n.id == node_id), None)

    def to_dict(self) -> dict:
        return self.model_dump(mode="json", exclude_none=False)
