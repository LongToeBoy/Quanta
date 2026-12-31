"""Contexts handed to node hooks. One ActivationContext per activation (so parallel
activations of a node never share mutable context state)."""
from __future__ import annotations

import logging
import asyncio
import threading
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from quanta.types.values import Event, Meta

if TYPE_CHECKING:
    from quanta.runtime.secrets import SecretStore
    from quanta.types.codec import ValueCodec
    from quanta.sdk.resources import Resource, ResourceScope


class _BaseContext:
    def __init__(self, *, run_id: str, node_id: str, secrets: "SecretStore", emit_event: Callable[[dict], None],
                 is_cancelled: Callable[[], bool], counters: dict[str, int], settings: dict | None = None,
                 resources: "ResourceScope | None" = None, codec: "ValueCodec | None" = None,
                 show: Callable[[str, str, Any, float | None], None] | None = None,
                 observed: Callable[[], bool] | None = None) -> None:
        self.run_id = run_id
        self._show = show
        self._observed = observed
        self._resources = resources
        self._codec = codec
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

    @property
    def codec(self) -> "ValueCodec":
        """Encode and decode values as JSON-safe data through the registered type serializers
        (``codec.encode(value, type_id=None)``, ``codec.decode(data)``). Never unpickles."""
        if self._codec is None:
            from quanta.types.builtin import register_builtin_types
            from quanta.types.codec import ValueCodec
            from quanta.types.registry import TypeRegistry
            reg = TypeRegistry()  # outside a run (unit tests): built-in types only
            register_builtin_types(reg)
            self._codec = ValueCodec(reg)
        return self._codec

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

    def own(self, resource: "Resource") -> "Resource":
        """Make this node the owner of ``resource``: the engine closes it when the run ends,
        unless it was closed before. Returns the resource."""
        if self._resources is None:
            resource.owner, resource.run_id = self.node_id, self.run_id
            return resource
        return self._resources.own(resource, self.node_id, self.run_id)

    @property
    def observed(self) -> bool:
        """Whether an observer (a UI, the CLI) receives this run's events. Lets a node skip work that
        only serves a display; headless runs report False."""
        return True if self._observed is None else self._observed()

    def show(self, kind: str, data: Any, *, rate: float | None = None) -> None:
        """Send bounded, JSON-friendly visualization data to observers (e.g. the UI).

        ``kind`` names the renderer ("text", "plot", "gauge"... see docs/VISUALIZATION.md).
        With ``rate`` (Hz) the engine keeps only the latest display of this node and sends it at
        most ``rate`` times per second, so a node updated at 10 kHz costs the UI ``rate`` messages;
        superseded displays count as ``display_coalesced``. ``data`` may then be a zero-argument
        callable, called on the engine's event loop only when the display is actually sent
        (once at the end of a headless run). Never blocks the caller."""
        if self._show is not None:
            self._show(self.node_id, kind, data, rate)
            return
        self._emit_event({"type": "node_display", "node": self.node_id, "kind": kind,
                          "data": data() if callable(data) else data})


class ActivationContext(_BaseContext):
    """Context for one activation of ``process()``."""

    def __init__(self, *, cause: str, event: Event | None, metas: dict[str, Meta], time: float | None,
                 domain: str | None, tick: int | None, cause_seq: int | None,
                 open_stream: Callable[..., "Stream"] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self._open_stream = open_stream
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

    def stream(self, fn: Callable[["StreamContext"], Awaitable[None]]) -> "Stream":
        """Start ``async fn(stream_context)`` in the background (``streaming = True`` nodes only).

        The stream publishes with ``await stream_context.emit(outputs, events)`` like a source,
        after this activation's own results. It ends when ``fn`` returns, when ``cancel()`` is
        called on the returned handle, or when the run stops. An exception fails the node and
        fires ``@error``. Callable from worker threads."""
        if self._open_stream is None:
            raise RuntimeError("stream() is only available to streaming nodes inside a run")
        return self._open_stream(fn)


class SourceContext(_BaseContext):
    """Context for a source's long-running ``generate()``."""

    def __init__(self, *, emit: Callable[..., Any], set_waiting: Callable[[bool], None] | None = None,
                 **kw: Any) -> None:
        super().__init__(**kw)
        self._emit = emit
        self._set_waiting = set_waiting

    async def wait_for(self, event: asyncio.Event, timeout: float | None = None) -> bool:
        """Wait until ``event`` is set, typically by this node's ``process()`` handling a control
        event (resume, step, a clock tick). Returns False after ``timeout`` seconds.

        Use this, not a bare ``event.wait()``, whenever a source pauses for input. In
        deterministic mode the engine otherwise holds every other source back until this one
        proposes its next emission; a waiting source is skipped instead, and the engine expects
        its next proposal (or another wait) after the next event delivered to it. A run whose
        sources all wait, with nothing else pending, is quiescent."""
        if self._set_waiting is not None:
            self._set_waiting(True)
        try:
            await asyncio.wait_for(event.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            if self._set_waiting is not None:
                self._set_waiting(False)

    async def emit(self, outputs: dict[str, Any] | None = None, events: dict[str, Any] | list[str] | None = None, *,
                   time: float | None = None, tick: int | None = None, domain: str | None = None) -> None:
        """Publish ``outputs`` then fire ``events`` (names, or name -> payload).

        Awaits until the engine has accepted the emission (backpressure; in deterministic mode,
        until all its consequences have been processed).
        """
        if isinstance(events, (list, tuple)):
            events = {e: None for e in events}
        await self._emit(outputs or {}, events or {}, time, tick, domain)


class StreamContext(SourceContext):
    """Context of a stream started with ``ActivationContext.stream()``."""

    def __init__(self, *, run_blocking: Callable[..., Awaitable[Any]], **kw: Any) -> None:
        super().__init__(**kw)
        self._run_blocking = run_blocking

    async def run_blocking(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run a blocking call in a worker thread that the engine waits for before teardown.
        Keep such calls short (use timeouts) so cancellation takes effect quickly."""
        return await self._run_blocking(fn, *args)


class Stream:
    """Handle of a background stream. ``cancel()`` is thread-safe and idempotent."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cancel_requested = False
        self._lock = threading.Lock()

    def _attach(self, task: asyncio.Task, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._task, self._loop = task, loop
            cancel = self._cancel_requested
        if cancel:
            task.cancel()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def cancel(self) -> None:
        with self._lock:
            self._cancel_requested = True
            task, loop = self._task, self._loop
        if task is None or task.done() or loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:  # loop already closed
            pass
