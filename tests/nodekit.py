"""Calling a node's process() directly, with a real ActivationContext, for unit tests."""
from __future__ import annotations

from quanta.runtime.context import ActivationContext
from quanta.types.values import Event, Meta


class Harness:
    """One node instance (reset like at run start) plus the events and counters it produced."""

    def __init__(self, app, identifier: str, **params):
        cls = app.nodes.get(app.nodes.canonical(identifier))
        assert cls is not None, identifier
        self.node = cls(params)
        self.node.reset()
        self.counters: dict[str, int] = {}
        self.fired: list[tuple[str, object]] = []
        self.fired_kw: list[dict] = []

    def __call__(self, inputs=None, *, event: str | None = None, payload=None, cause: str | None = None,
                 time: float | None = None, event_time: float | None = None, tick=None, domain=None,
                 metas: dict | None = None):
        ev = None
        if event is not None:
            ev = Event(name=event, payload=payload, time=event_time if event_time is not None else 0.0,
                       tick=tick, domain=domain, port=event)
        ctx = ActivationContext(cause=cause or ("event" if ev else "data"), event=ev,
                                metas={k: (v if isinstance(v, Meta) else Meta(seq=1, time=v))
                                       for k, v in (metas or {}).items()},
                                time=time, domain=domain, tick=tick, cause_seq=None, run_id="t",
                                node_id="n", secrets=None, emit_event=lambda e: None,
                                is_cancelled=lambda: False, counters=self.counters)
        out = self.node.process(dict(inputs or {}), ctx)
        self.fired.extend((p, pl) for p, pl, _ in ctx.fired)
        self.fired_kw.extend(kw for _, _, kw in ctx.fired)
        return out

    def take(self) -> list[tuple[str, object]]:
        f, self.fired = self.fired, []
        return f


def call(app, identifier: str, inputs=None, **params):
    """A stateless call: process() of a fresh instance."""
    return Harness(app, identifier, **params)(inputs)
