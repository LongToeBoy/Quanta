"""Clock abstraction: wall-clock, simulated, or replay time. No domain clock is built in."""
from __future__ import annotations

import time


class Clock:
    def now(self) -> float:
        raise NotImplementedError

    def on_tick(self, tick: int) -> None:
        """Called by the engine at the start of every tick."""


class WallClock(Clock):
    def now(self) -> float:
        return time.time()


class SimulatedClock(Clock):
    """Time advances only with ticks: now = start + tick * step."""

    def __init__(self, start: float = 0.0, step: float = 1.0) -> None:
        self.start, self.step, self._tick = start, step, 0

    def on_tick(self, tick: int) -> None:
        self._tick = tick

    def now(self) -> float:
        return self.start + self._tick * self.step
