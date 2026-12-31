"""Value classes for built-in types and runtime metadata."""
from __future__ import annotations

import time as _time
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Event:
    """A discrete occurrence delivered to event ports (and usable as a ``core.event`` value).

    ``seq``/``domain``/``tick``/``source``/``port`` are filled in by the engine on delivery.
    """

    name: str = "event"
    payload: Any = None
    time: float = field(default_factory=_time.time)
    seq: int | None = None
    domain: str | None = None
    tick: int | None = None
    source: str | None = None
    port: str | None = None  # the receiving port, set on delivery


@dataclass(frozen=True)
class Meta:
    """Metadata travelling beside every published value. The value itself is never wrapped."""

    seq: int
    time: float | None = None
    domain: str | None = None
    tick: int | None = None
    source: str | None = None  # "node.port"
    cause: int | None = None
    wall: float = field(default_factory=_time.time)

    def to_dict(self) -> dict:
        return {"seq": self.seq, "time": self.time, "domain": self.domain, "tick": self.tick,
                "source": self.source, "cause": self.cause, "wall": self.wall}


@dataclass(frozen=True)
class FileRef:
    """A reference to a file on the local filesystem (the file is not loaded)."""

    path: str
    media_type: str | None = None
