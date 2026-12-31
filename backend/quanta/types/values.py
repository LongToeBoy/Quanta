"""Small value classes for built-in types that have no natural Python equivalent."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Event:
    """A discrete occurrence. ``payload`` is optional and arbitrary."""

    name: str = "event"
    payload: Any = None
    timestamp: float = field(default_factory=time.time)


@dataclass(frozen=True)
class FileRef:
    """A reference to a file on the local filesystem (the file is not loaded)."""

    path: str
    media_type: str | None = None
