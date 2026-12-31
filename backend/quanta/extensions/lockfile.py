"""The extension lock file (<data_dir>/extensions.lock.json).

It records what the extension manager installed: extension versions and sources (including the
resolved Git commit), the Python distributions each extension resolved to, the packages QUANTA
installed on an extension's behalf, and which extensions the user disabled. It is the input for
reproducing an environment and the source of truth for linked (editable) installs.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import quanta

LOCK_NAME = "extensions.lock.json"
FORMAT = 1


def empty_lock() -> dict:
    return {"format": FORMAT, "extensions": {}, "packages": {}, "disabled": []}


def read_lock(path: Path) -> dict:
    path = Path(path)
    if not path.exists():
        return empty_lock()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_lock()
    if not isinstance(data, dict):
        return empty_lock()
    lock = empty_lock()
    for key in ("extensions", "packages"):
        if isinstance(data.get(key), dict):
            lock[key] = data[key]
    if isinstance(data.get("disabled"), list):
        lock["disabled"] = [str(x) for x in data["disabled"]]
    return lock


def write_lock(path: Path, lock: dict) -> None:
    """Atomic write: a crash never leaves a truncated lock file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = dict(lock, format=FORMAT, quanta=quanta.__version__,
               python=".".join(map(str, sys.version_info[:3])), platform=sys.platform)
    out["disabled"] = sorted(set(out.get("disabled", [])))
    fd, tmp = tempfile.mkstemp(prefix=".lock-", dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def linked_paths(lock: dict) -> list[Path]:
    return [Path(e["path"]) for e in lock.get("extensions", {}).values()
            if isinstance(e, dict) and e.get("location") == "linked"
            and isinstance(e.get("path"), str) and e["path"]]
