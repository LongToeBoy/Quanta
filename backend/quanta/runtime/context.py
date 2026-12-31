"""Execution context passed to node hooks."""
from __future__ import annotations

import logging
from typing import Any, Callable

from quanta.runtime.clock import Clock
from quanta.runtime.secrets import SecretStore


class ExecutionContext:
    def __init__(self, *, run_id: str, node_id: str, clock: Clock, secrets: SecretStore,
                 emit: Callable[[dict], None], is_cancelled: Callable[[], bool],
                 artifacts_dir: str | None = None, settings: dict | None = None) -> None:
        self.run_id = run_id
        self.node_id = node_id
        self.clock = clock
        self.tick = 0
        self.artifacts_dir = artifacts_dir
        self.settings = settings or {}
        self._secrets = secrets
        self._emit = emit
        self._is_cancelled = is_cancelled
        self.logger = logging.getLogger(f"quanta.node.{node_id}")

    @property
    def cancelled(self) -> bool:
        return self._is_cancelled()

    def secret(self, name: str) -> str:
        return self._secrets.get(name)

    def log(self, message: str, level: str = "info") -> None:
        getattr(self.logger, level if level in ("debug", "info", "warning", "error") else "info")(message)
        self._emit({"type": "node_log", "node": self.node_id, "level": level, "message": message, "tick": self.tick})

    def progress(self, fraction: float | None = None, message: str | None = None) -> None:
        self._emit({"type": "node_progress", "node": self.node_id, "fraction": fraction, "message": message,
                    "tick": self.tick})

    def publish(self, kind: str, data: Any) -> None:
        """Send bounded, JSON-friendly visualization data to observers (e.g. the UI)."""
        self._emit({"type": "node_publish", "node": self.node_id, "kind": kind, "data": data, "tick": self.tick})
