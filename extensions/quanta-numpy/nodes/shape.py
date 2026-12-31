"""Shape and layout: Reshape, Flatten, Transpose, Concatenate, Stack, Slice, Broadcast To, Cast,
Array Information. Results that share memory with the input are read-only views."""
from __future__ import annotations

import re

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import (ARRAY, RESULT_OUTPUTS, as_array, check_size, dtype_of, dtype_param, guarded,
                     parse_axis, parse_shape, readonly, result)

CAT = "NumPy/Shape"
ORDER = Parameter("choice", default="C", choices=("C", "F"), description="C: row-major, F: column-major")


class _View(Node):
    category = CAT
    run_in_thread = False
    inputs = {"array": Input(ARRAY)}
    outputs = {"array": Output(ARRAY)}

    def transform(self, a):
        raise NotImplementedError

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        return {"array": readonly(guarded("ignore", self.transform, a), a)}


class Reshape(_View):
    """A new shape with the same number of elements; one dimension may be -1 (inferred).
    A view when the memory layout allows it, otherwise a copy."""
    identifier = "quanta.numpy.reshape"
    display_name = "Reshape"
    inputs = {"array": Input(ARRAY), "shape": Input("core.any", "overrides the parameter", optional=True)}
    parameters = {"shape": Parameter("json", default=[-1], description="an integer or a list of integers"),
                  "order": ORDER}

    def process(self, inputs, ctx):
        self._shape = parse_shape(inputs["shape"] if inputs.get("shape") is not None else self.parameters["shape"])
        return super().process(inputs, ctx)

    def transform(self, a):
        return a.reshape(self._shape, order=self.parameters["order"])


class Flatten(_View):
    """A 1-D array of all elements (a view when possible)."""
    identifier = "quanta.numpy.flatten"
    display_name = "Flatten"
    parameters = {"order": ORDER}

    def transform(self, a):
        return a.ravel(order=self.parameters["order"])


class Transpose(_View):
    """Permutes the axes: reversed by default, or in the order given by ``axes``."""
    identifier = "quanta.numpy.transpose"
    display_name = "Transpose"
    parameters = {"axes": Parameter("json", default=None, description="new axis order, e.g. [1, 0, 2]; empty reverses")}

    def transform(self, a):
        axes = self.parameters["axes"]
        return a.transpose() if axes in (None, []) else a.transpose(tuple(parse_shape(axes, "axes")))


class BroadcastTo(_View):
    """A read-only view of the array broadcast to ``shape`` (NumPy broadcasting rules)."""
    identifier = "quanta.numpy.broadcast_to"
    display_name = "Broadcast To"
    inputs = {"array": Input(ARRAY), "shape": Input("core.any", "overrides the parameter", optional=True)}
    parameters = {"shape": Parameter("json", default=[3], description="an integer or a list of integers")}

    def process(self, inputs, ctx):
        self._shape = parse_shape(inputs["shape"] if inputs.get("shape") is not None else self.parameters["shape"])
        return super().process(inputs, ctx)

    def transform(self, a):
        return np.broadcast_to(a, self._shape)


_PART = re.compile(r"^(-?\d+)?(?::(-?\d+)?)?(?::(-?\d+)?)?$")


def parse_index(text: str):
    """NumPy basic indexing from text: ``0``, ``1:5``, ``::2``, ``...``, ``None`` (new axis),
    comma separated, e.g. ``:, 0, ::-1``."""
    out = []
    for part in (p.strip() for p in text.split(",")):
        if part in ("...", "Ellipsis"):
            out.append(Ellipsis)
        elif part in ("None", "newaxis"):
            out.append(None)
        else:
            m = _PART.match(part.replace(" ", ""))
            if not m or part == "":
                raise NodeError(f"index: cannot parse {part!r} (use integers, start:stop:step, ... or None)")
            if ":" not in part:
                out.append(int(m.group(1)))
            else:
                start, stop, step = (int(g) if g is not None else None for g in m.groups())
                if step == 0:
                    raise NodeError("index: slice step must not be 0")
                out.append(slice(start, stop, step))
    return tuple(out)


class Slice(Node):
    """Basic indexing with NumPy syntax, e.g. ``1:5``, ``:, 0``, ``::-1``, ``..., -1``, ``None``.
    The result is a read-only view; a single element is also output as ``value``."""
    identifier = "quanta.numpy.slice"
    display_name = "Slice"
    category = CAT
    run_in_thread = False
    inputs = {"array": Input(ARRAY), "index": Input("core.string", "overrides the parameter", optional=True)}
    outputs = dict(RESULT_OUTPUTS)
    parameters = {"index": Parameter("string", default=":", description="for example 1:5, :, 0 or ..., -1")}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        idx = parse_index(inputs.get("index") or self.parameters["index"])
        r = guarded("ignore", a.__getitem__, idx)
        return result(readonly(np.asarray(r), a) if isinstance(r, np.ndarray) else r)


def _arrays(inputs) -> list:
    arrays = inputs.get("arrays")
    if arrays is not None and not isinstance(arrays, (list, tuple)):
        raise NodeError("arrays: expected a list of arrays")
    items = list(arrays or [])
    items += [inputs[k] for k in ("a", "b", "c") if inputs.get(k) is not None]
    if not items:
        raise NodeError("nothing to join: connect arrays, a or b")
    return [as_array(x, f"array {i}") for i, x in enumerate(items)]


JOIN_INPUTS = {"arrays": Input("core.list", "a list of arrays (joined first)", optional=True),
               "a": Input(ARRAY, optional=True), "b": Input(ARRAY, optional=True),
               "c": Input(ARRAY, optional=True)}


class Concatenate(Node):
    """Joins arrays along an existing axis: the ``arrays`` list, then ``a``, ``b`` and ``c``."""
    identifier = "quanta.numpy.concatenate"
    display_name = "Concatenate"
    category = CAT
    inputs = JOIN_INPUTS
    outputs = {"array": Output(ARRAY)}
    parameters = {"axis": Parameter("int", default=0)}

    def process(self, inputs, ctx):
        xs = _arrays(inputs)
        check_size(sum(x.size for x in xs))
        return {"array": guarded("ignore", np.concatenate, xs, axis=self.parameters["axis"])}


class Stack(Node):
    """Joins same-shaped arrays along a new axis: the ``arrays`` list, then ``a``, ``b`` and ``c``."""
    identifier = "quanta.numpy.stack"
    display_name = "Stack"
    category = CAT
    inputs = JOIN_INPUTS
    outputs = {"array": Output(ARRAY)}
    parameters = {"axis": Parameter("int", default=0)}

    def process(self, inputs, ctx):
        xs = _arrays(inputs)
        check_size(sum(x.size for x in xs))
        return {"array": guarded("ignore", np.stack, xs, axis=self.parameters["axis"])}


class Cast(Node):
    """Converts to another dtype. ``casting`` limits lossy conversions: unsafe allows anything
    (float to int truncates), same_kind forbids for example float to int, safe forbids any loss."""
    identifier = "quanta.numpy.astype"
    display_name = "Cast"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"array": Output(ARRAY)}
    parameters = {"dtype": dtype_param("float64", auto=False),
                  "casting": Parameter("choice", default="unsafe", choices=("unsafe", "same_kind", "safe"))}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        return {"array": guarded("ignore", a.astype, dtype_of(self.parameters["dtype"]),
                                 casting=self.parameters["casting"])}


class ArrayInfo(Node):
    """Shape, dtype, number of dimensions, element count and size in bytes. Never copies."""
    identifier = "quanta.numpy.info"
    display_name = "Array Information"
    category = CAT
    run_in_thread = False
    inputs = {"array": Input(ARRAY)}
    outputs = {"shape": Output("core.list"), "dtype": Output("core.string"), "ndim": Output("core.int"),
               "size": Output("core.int"), "nbytes": Output("core.int"), "writeable": Output("core.bool")}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        return {"shape": list(a.shape), "dtype": str(a.dtype), "ndim": a.ndim, "size": int(a.size),
                "nbytes": int(a.nbytes), "writeable": bool(a.flags.writeable)}


SHAPE_NODES = [Reshape, Flatten, Transpose, Concatenate, Stack, Slice, BroadcastTo, Cast, ArrayInfo]
