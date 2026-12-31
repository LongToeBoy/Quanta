"""Validation issue record (shared by validation and subgraph flattening)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Issue:
    severity: str  # "error" | "warning"
    code: str
    message: str
    node: str | None = None
    connection: str | None = None
    port: str | None = None
