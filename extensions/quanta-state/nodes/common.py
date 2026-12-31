"""Helpers shared by the state nodes."""
from __future__ import annotations


class Fresh:
    """Tells whether the latched ``value`` is new in this activation. An event and a new value can
    arrive in the same activation (same tick); the value must still be taken exactly once."""

    def _reset_fresh(self):
        self._seen = None

    def _fresh(self, inputs, ctx, port: str = "value") -> bool:
        if port not in inputs:
            return False
        m = ctx.meta(port)
        if m is None:  # no metadata (direct call): new unless an event caused the activation
            return ctx.event is None
        if m.seq == self._seen:
            return False
        self._seen = m.seq
        return True
