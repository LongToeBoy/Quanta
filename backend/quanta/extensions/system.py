"""System-level prerequisite checks. QUANTA detects; it never installs or executes them.

Checks are side-effect free: a PATH lookup, the OS library search (without loading the
library), an environment variable lookup, or a file-existence test.
"""
from __future__ import annotations

import ctypes.util
import os
import shutil
import sys
from pathlib import Path

from quanta.extensions.manifest import SystemDependency


def current_platform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def check(dep: SystemDependency) -> dict:
    target = dep.target
    found: str | None = None
    if dep.kind == "executable":
        found = shutil.which(target)
    elif dep.kind == "library":
        found = ctypes.util.find_library(target)
    elif dep.kind == "env":
        found = target if os.environ.get(target) else None
    elif dep.kind == "file":
        p = Path(os.path.expandvars(os.path.expanduser(target)))
        found = str(p) if p.exists() else None
    platform = current_platform()
    return {
        "name": dep.name, "kind": dep.kind, "check": target, "optional": dep.optional,
        "status": "found" if found else "missing", "found_at": found, "description": dep.description,
        "url": dep.url, "platform": platform, "instructions": dep.instructions(platform),
    }
