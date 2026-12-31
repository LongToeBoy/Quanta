"""Calling a node's process() directly, with a real ActivationContext, for unit tests."""
from __future__ import annotations

import inspect

from quanta.runtime.context import ActivationContext
from quanta.sdk.resources import ResourceScope
from quanta.types.values import Event, Meta


class Harness:
    """One node instance (reset like at run start) plus the events and counters it produced."""

    def __init__(self, app, identifier: str, **params):
        cls = app.nodes.get(app.nodes.canonical(identifier))
        assert cls is not None, identifier
        self.node = cls(params)
        self.counters: dict[str, int] = {}
        self.fired: list[tuple[str, object]] = []
        self.fired_kw: list[dict] = []
        self.resources = ResourceScope()  # what the node owns; close() releases it
        from quanta.types.codec import ValueCodec
        self.codec = ValueCodec(app.types)
        if not inspect.iscoroutinefunction(self.node.setup):
            self.node.setup(self._ctx(None, "setup", None, None, None, None))
        self.node.reset()

    def _ctx(self, ev, cause, time, domain, tick, metas):
        return ActivationContext(cause=cause, event=ev,
                                 metas={k: (v if isinstance(v, Meta) else Meta(seq=1, time=v))
                                        for k, v in (metas or {}).items()},
                                 time=time, domain=domain, tick=tick, cause_seq=None, run_id="t",
                                 node_id="n", secrets=None, emit_event=lambda e: None,
                                 is_cancelled=lambda: False, counters=self.counters, resources=self.resources,
                                 codec=self.codec)

    def close(self) -> None:
        """Teardown (sync hooks only) and release owned resources, like the end of a run."""
        if not inspect.iscoroutinefunction(self.node.teardown):
            self.node.teardown(self._ctx(None, "teardown", None, None, None, None))
        self.resources.close_all()

    def __call__(self, inputs=None, *, event: str | None = None, payload=None, cause: str | None = None,
                 time: float | None = None, event_time: float | None = None, tick=None, domain=None,
                 metas: dict | None = None):
        ev = None
        if event is not None:
            ev = Event(name=event, payload=payload, time=event_time if event_time is not None else 0.0,
                       tick=tick, domain=domain, port=event)
        ctx = self._ctx(ev, cause or ("event" if ev else "data"), time, domain, tick, metas)
        out = self.node.process(dict(inputs or {}), ctx)
        self.fired.extend((p, pl) for p, pl, _ in ctx.fired)
        self.fired_kw.extend(kw for _, _, kw in ctx.fired)
        return out

    def take(self) -> list[tuple[str, object]]:
        f, self.fired = self.fired, []
        return f


def call(app, identifier: str, inputs=None, **params):
    """A stateless call: process() of a fresh instance, then its teardown."""
    h = Harness(app, identifier, **params)
    try:
        return h(inputs)
    finally:
        h.close()
