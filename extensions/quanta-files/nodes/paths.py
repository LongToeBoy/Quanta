"""Pure path manipulation. These nodes never touch the filesystem."""
from __future__ import annotations

import os
from pathlib import PurePath

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import CAT


def _str(v, what):
    if isinstance(v, os.PathLike):
        v = os.fspath(v)
    if not isinstance(v, str):
        raise NodeError(f"{what} must be a string, got {type(v).__name__}")
    return v


class PathJoin(Node):
    """Joins ``parts`` (a list) or ``a`` and ``b``. An absolute later part restarts the path, as in Python."""
    identifier = "quanta.files.path_join"
    display_name = "Path Join"
    category = CAT
    inputs = {"a": Input("core.string", optional=True), "b": Input("core.string", optional=True),
              "parts": Input("core.list", optional=True, description="used instead of a and b when connected")}
    outputs = {"path": Output("core.string")}
    parameters = {"separator": Parameter("choice", default="native", choices=["native", "forward"],
                                         description="forward: always use /")}

    def process(self, inputs, ctx):
        parts = inputs.get("parts")
        if parts is None:
            parts = [p for p in (inputs.get("a"), inputs.get("b")) if p not in (None, "")]
        parts = [_str(p, "each part") for p in parts]
        if not parts:
            raise NodeError("nothing to join")
        out = str(PurePath(*parts))
        return {"path": out.replace("\\", "/") if self.parameters["separator"] == "forward" else out}


class PathSplit(Node):
    """Splits a path into its parent folder, name, stem, suffix and parts."""
    identifier = "quanta.files.path_split"
    display_name = "Path Split"
    category = CAT
    inputs = {"path": Input("core.string")}
    outputs = {"parent": Output("core.string"), "name": Output("core.string"), "stem": Output("core.string"),
               "suffix": Output("core.string", description="the last extension with its dot, e.g. .csv"),
               "parts": Output("core.list")}

    def process(self, inputs, ctx):
        p = PurePath(_str(inputs["path"], "path"))
        return {"parent": str(p.parent), "name": p.name, "stem": p.stem, "suffix": p.suffix,
                "parts": list(p.parts)}


PATH_NODES = [PathJoin, PathSplit]
