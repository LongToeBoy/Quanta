"""Contexts handed to node hooks. One ActivationContext per activation (so parallel
activations of a node never share mutable context state)."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

from quanta.types.values import Event, Meta

if TYPE_CHECKING:
    from quanta.runtime.secrets import SecretStore


class _BaseContext:
    def __init__(self, *, run_id: str, node_id: str, secrets: "SecretStore", emit_event: Callable[[dict], None],
                 is_cancelled: Callable[[], bool], counters: dict[str, int], settings: dict | None = None) -> None:
        self.run_id = run_id
        self.node_id = node_id
        self.settings = settings or {}
        self._secrets = secrets
        self._emit_event = emit_event
        self._is_cancelled = is_cancelled
        self._counters = counters
        self.logger = logging.getLogger(f"quanta.node.{node_id}")

    @property
    def cancelled(self) -> bool:
        return self._is_cancelled()

    def secret(self, name: str) -> str:
        return self._secrets.get(name)

    def count(self, name: str, n: int = 1) -> None:
        """Increment a custom counter shown in the runtime inspector."""
        self._counters[name] = self._counters.get(name, 0) + n

    def log(self, message: str, level: str = "info") -> None:
        getattr(self.logger, level if level in ("debug", "info", "warning", "error") else "info")(message)
        self._emit_event({"type": "node_log", "node": self.node_id, "level": level, "message": message})

    def progress(self, fraction: float | None = None, message: str | None = None) -> None:
        self._emit_event({"type": "node_progress", "node": self.node_id, "fraction": fraction, "message": message})

    def show(self, kind: str, data: Any) -> None:
        """Send bounded, JSON-friendly visualization data to observers (e.g. the UI)."""
        self._emit_event({"type": "node_display", "node": self.node_id, "kind": kind, "data": data})


class ActivationContext(_BaseContext):
    """Context for one activation of ``process()``."""

    def __init__(self, *, cause: str, event: Event | None, metas: dict[str, Meta], time: float | None,
                 domain: str | None, tick: int | None, cause_seq: int | None, **kw: Any) -> None:
        super().__init__(**kw)
        self.cause = cause  # "exec" | "event" | "data" | "start" | "external"
        self.event = event
        self.time = time
        self.domain = domain
        self.tick = tick
        self.cause_seq = cause_seq
        self._metas = metas
        self.fired: list[tuple[str, Any, dict]] = []

    def meta(self, port: str) -> Meta | None:
        """Metadata of the value latched on input ``port`` (None if it had no value)."""
        return self._metas.get(port)

    def fire(self, port: str, payload: Any = None, *, time: float | None = None, domain: str | None = None,
             tick: int | None = None) -> None:
        """Fire a declared event output. Delivered after this activation's outputs are published.

        ``time``/``domain``/``tick`` default to the activation's own (override them for derived clocks).
        """
        self.fired.append((port, payload, {"time": time, "domain": domain, "tick": tick}))


class SourceContext(_BaseContext):
    """Context for a source's long-running ``generate()``."""

    def __init__(self, *, emit: Callable[..., Any], **kw: Any) -> None:
        super().__init__(**kw)
        self._emit = emit

    async def emit(self, outputs: dict[str, Any] | None = None, events: dict[str, Any] | list[str] | None = None, *,
                   time: float | None = None, tick: int | None = None, domain: str | None = None) -> None:
        """Publish ``outputs`` then fire ``events`` (names, or name -> payload).

        Awaits until the engine has accepted the emission (backpressure; in deterministic mode,
        until all its consequences have been processed).
        """
        if isinstance(events, (list, tuple)):
            events = {e: None for e in events}
        await self._emit(outputs or {}, events or {}, time, tick, domain)
