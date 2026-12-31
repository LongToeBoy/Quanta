"""Live resources: handles to processes, connections, devices and streams.

A ``Resource`` wraps one native handle. It flows between nodes by reference like any other
value, but it is never serialized, copied or owned by the nodes that receive it:

* **Ownership.** The node that opens a resource calls ``context.own(resource)``. The engine
  closes every owned resource that is still open when the run ends (completed, failed or
  cancelled), after all ``teardown()`` hooks, newest first. Receiving a handle on an input
  never transfers ownership; an explicit Close node may still close it.
* **Validity.** ``closed`` and ``reason`` tell whether a handle is usable. ``check()`` raises
  ``ResourceClosed`` (a ``NodeError``) for a closed handle, so a node using one fails through
  the ordinary error path.
* **Concurrency.** ``use()`` holds the handle's lock for one operation and checks it first.
  Operations from several nodes on the same handle are therefore serialized; their order
  follows the graph. Long operations should work in short chunks so others can interleave.
* **Closing** is idempotent and thread-safe. ``_release()`` runs exactly once. If another
  thread is inside ``use()`` at that moment, ``close()`` calls ``interrupt()`` and the native
  release is deferred until that operation leaves ``use()``, so a handle is never freed under a
  running call (set ``release_waits_for_use = False`` for libraries whose close is the way to
  abort a blocked call, like pyserial).
  ``invalidate(reason)`` closes a handle after a failure (a device was unplugged).
* **Cancellation.** ``interrupt()`` asks a blocking operation to return early (default: no
  op). Nodes call it from ``cancel()``; it must not close the handle.
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from quanta.sdk.node import NodeError

log = logging.getLogger("quanta.resources")
_ids = itertools.count(1)


class ResourceClosed(NodeError):
    """An operation used a resource that is closed."""


class ResourceBusy(NodeError):
    """A resource lock could not be acquired in time."""


class Resource:
    kind: str = "resource"
    release_waits_for_use: bool = True

    def __init__(self, label: str = "") -> None:
        self.id = next(_ids)
        self.label = label
        self.opened_at = time.time()
        self.owner: str | None = None
        self.run_id: str | None = None
        self.reason: str | None = None
        self._closed = False
        self._released = False
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()

    # ----- state -----
    @property
    def closed(self) -> bool:
        return self._closed

    def check(self) -> None:
        if self._closed:
            why = f" ({self.reason})" if self.reason else ""
            raise ResourceClosed(f"{self} is closed{why}")

    @contextmanager
    def use(self, timeout: float | None = None) -> Iterator["Resource"]:
        """Exclusive access for one operation. Raises ``ResourceClosed`` or ``ResourceBusy``."""
        self.check()
        if not self._lock.acquire(timeout=-1 if timeout is None else timeout):
            raise ResourceBusy(f"{self} is busy")
        try:
            self.check()
            yield self
        finally:
            self._lock.release()
            if self._closed and not self._released and self._lock.acquire(blocking=False):
                try:  # a close() arrived during this operation and left the release to us
                    self._do_release()
                finally:
                    self._lock.release()

    def close(self, reason: str = "closed") -> bool:
        """Close the handle. Returns False when it was already closed. Errors are logged."""
        with self._state_lock:
            if self._closed:
                return False
            self._closed, self.reason = True, reason
        if not self.release_waits_for_use:
            self._do_release()
            return True
        if self._lock.acquire(blocking=False):  # no operation in flight (or it is ours)
            try:
                self._do_release()
            finally:
                self._lock.release()
            return True
        try:
            self.interrupt()
        except Exception:
            log.exception("interrupting %s failed", self)
        if self._lock.acquire(blocking=False):  # the operation ended meanwhile
            try:
                self._do_release()
            finally:
                self._lock.release()
        return True

    def _do_release(self) -> None:
        with self._state_lock:
            if self._released:
                return
            self._released = True
        try:
            self._release()
        except Exception:
            log.exception("releasing %s failed", self)

    def invalidate(self, reason: str) -> None:
        """Mark the handle unusable after a failure and release it."""
        self.close(reason)

    def interrupt(self) -> None:
        """Ask a blocking operation in another thread to return early. Must not close."""

    def _release(self) -> None:
        """Override: free the native handle. Called once, from any thread."""

    # ----- inspection -----
    def info(self) -> dict[str, Any]:
        """Extra JSON-friendly fields for the inspector (override and extend)."""
        return {}

    def describe(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id, "label": self.label, "owner": self.owner,
                "state": "closed" if self._closed else "open", "reason": self.reason, **self.info()}

    def __repr__(self) -> str:
        name = f" {self.label}" if self.label else ""
        return f"<{self.kind}{name} #{self.id}>"

    # Live handles are shared by reference and never serialized.
    def __copy__(self) -> "Resource":
        return self

    def __deepcopy__(self, memo: dict) -> "Resource":
        return self

    def __reduce__(self):
        raise TypeError(f"{self!r} is a live resource and cannot be serialized")


def resource_preview(value: Resource) -> dict:
    d = value.describe()
    state = "open" if d["state"] == "open" else f"closed: {d['reason']}"
    return {"kind": "text", "text": f"{value!r} {state}"}


def resource_type(id: str, cls: type[Resource], display_name: str, color: str = "#8d6e63",
                  description: str = "", validator: Callable[[Any], bool] | None = None):
    """A ``TypeDef`` for handles of ``cls``, a child of ``core.resource``."""
    from quanta.types.registry import TypeDef
    return TypeDef(id=id, display_name=display_name, color=color, description=description,
                   parent="core.resource", validator=validator or (lambda v: isinstance(v, cls)),
                   metadata=lambda v: v.describe(), preview=resource_preview)


class ResourceScope:
    """Resources owned in one run. Closed newest first by ``close_all()``."""

    def __init__(self) -> None:
        self._items: list[Resource] = []
        self._lock = threading.Lock()
        self._closed = False

    def own(self, resource: Resource, owner: str, run_id: str) -> Resource:
        if not isinstance(resource, Resource):
            raise TypeError("own() expects a quanta.sdk.Resource")
        with self._lock:
            if resource.owner is not None and resource.owner != owner:
                raise NodeError(f"{resource!r} is already owned by '{resource.owner}'")
            resource.owner, resource.run_id = owner, run_id
            late = self._closed
            if not late and resource not in self._items:
                self._items.append(resource)
        if late:  # owned after the run closed its resources: close it at once, never leak it
            resource.close("run ended")
        return resource

    @property
    def items(self) -> list[Resource]:
        with self._lock:
            return list(self._items)

    def close_all(self, reason: str = "run ended") -> int:
        with self._lock:
            items, self._items = self._items[::-1], []
            self._closed = True
        n = 0
        for r in items:
            n += r.close(reason)
        return n
