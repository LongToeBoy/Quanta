"""Path resolution shared by every files node.

A path comes from the node's ``path`` input when it is connected and set, else from its
``path`` parameter. ``~`` expands to the user's home. A relative path is resolved against the
workflow setting ``settings.files.base_directory`` when it is set (itself relative to the
working directory), else against the working directory of the QUANTA process."""
from __future__ import annotations

import os
from pathlib import Path

from quanta.sdk import FileRef, Input, NodeError, Parameter

CAT = "System/Files"
MAX_READ = 256 * 1024 * 1024


def path_input(desc: str = "overrides the parameter"):
    return Input("core.string", optional=True, description=desc)


def path_param(kind: str = "file", desc: str = ""):
    return Parameter(kind, default="", description=desc or "relative to the base directory")


def base_directory(ctx) -> Path:
    base = ((ctx.settings or {}).get("files") or {}).get("base_directory") if ctx is not None else None
    return Path(os.path.expanduser(base)).resolve() if base else Path.cwd()


def to_path(value, ctx, what: str = "path") -> Path:
    if isinstance(value, FileRef):
        value = value.path
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise NodeError(f"{what} is empty")
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else base_directory(ctx) / p


def resolve(inputs, params, ctx, name: str = "path") -> Path:
    v = inputs.get(name)
    return to_path(v if v not in (None, "") else params.get(name, ""), ctx, name)


def os_error(exc: OSError, path) -> NodeError:
    reason = exc.strerror or str(exc)
    return NodeError(f"{reason}: {path}")
