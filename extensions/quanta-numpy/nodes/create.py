"""Array construction: Array, Zeros, Ones, Full, Arange, Linspace, Copy."""
from __future__ import annotations

import math

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import ARRAY, as_array, check_size, dtype_of, dtype_param, guarded, parse_shape

CAT = "NumPy/Create"


class ArrayConstructor(Node):
    """Builds an array from the ``values`` input (a list, nested lists, a number or an array) or,
    when it is not connected, from the ``values`` parameter. An array input is passed through
    unchanged unless a dtype or ``copy`` asks for a new one."""
    identifier = "quanta.numpy.array"
    display_name = "Array"
    category = CAT
    inputs = {"values": Input("core.any", "list, nested lists, number or array", optional=True)}
    outputs = {"array": Output(ARRAY)}
    parameters = {"values": Parameter("json", default=[], description="used when the input is not connected"),
                  "dtype": dtype_param(), "copy": Parameter("bool", default=False)}
    run_in_thread = False

    def process(self, inputs, ctx):
        v = inputs.get("values")
        a = as_array(self.parameters["values"] if v is None else v, "values")
        dt = dtype_of(self.parameters["dtype"])
        if dt is not None and a.dtype != dt:
            a = guarded("ignore", a.astype, dt)
        elif self.parameters["copy"] and a is v:
            a = a.copy()
        return {"array": a}


SHAPE = Parameter("json", default=[3], description="an integer or a list of integers")


def _shape(self, inputs):
    s = parse_shape(inputs["shape"] if inputs.get("shape") is not None else self.parameters["shape"])
    if -1 in s:
        raise NodeError("shape: -1 is not allowed here")
    check_size(math.prod(s))
    return s


def _filled(ident, name, fn, doc, fill=False):
    params = {"shape": SHAPE, "dtype": dtype_param("float64", auto=False)}
    if fill:
        params["fill_value"] = Parameter("float", default=0.0)

    def process(self, inputs, ctx):
        s = _shape(self, inputs)
        dt = dtype_of(self.parameters["dtype"])
        if fill:
            v = inputs.get("fill_value", self.parameters["fill_value"])
            return {"array": guarded("ignore", np.full, s, v, dtype=dt)}
        return {"array": guarded("ignore", fn, s, dtype=dt)}

    ins = {"shape": Input("core.any", "overrides the shape parameter", optional=True)}
    if fill:
        ins["fill_value"] = Input("core.number", "overrides the fill_value parameter", optional=True)
    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name, "category": CAT,
        "inputs": ins, "outputs": {"array": Output(ARRAY)}, "parameters": params, "process": process})


class Arange(Node):
    """Evenly spaced values in the half-open interval [start, stop) with the given step."""
    identifier = "quanta.numpy.arange"
    display_name = "Arange"
    category = CAT
    outputs = {"array": Output(ARRAY)}
    parameters = {"start": Parameter("float", default=0.0), "stop": Parameter("float", default=10.0),
                  "step": Parameter("float", default=1.0), "dtype": dtype_param()}

    def process(self, inputs, ctx):
        p = self.parameters
        if p["step"] == 0:
            raise NodeError("step must not be 0")
        check_size(max(0.0, math.ceil((p["stop"] - p["start"]) / p["step"])))
        dt = dtype_of(p["dtype"])
        if dt is None and all(float(p[k]).is_integer() for k in ("start", "stop", "step")):
            dt = np.dtype(np.int64)
        return {"array": guarded("ignore", np.arange, p["start"], p["stop"], p["step"], dtype=dt)}


class Linspace(Node):
    """``num`` evenly spaced values from start to stop (stop included unless ``endpoint`` is off).
    ``step`` is the spacing."""
    identifier = "quanta.numpy.linspace"
    display_name = "Linspace"
    category = CAT
    outputs = {"array": Output(ARRAY), "step": Output("core.float")}
    parameters = {"start": Parameter("float", default=0.0), "stop": Parameter("float", default=1.0),
                  "num": Parameter("int", default=50, minimum=0), "endpoint": Parameter("bool", default=True),
                  "dtype": dtype_param("float64", auto=False)}

    def process(self, inputs, ctx):
        p = self.parameters
        check_size(p["num"])
        a, step = np.linspace(p["start"], p["stop"], p["num"], endpoint=p["endpoint"], retstep=True,
                              dtype=dtype_of(p["dtype"]))
        return {"array": a, "step": float(step) if math.isfinite(step) else 0.0}


class Copy(Node):
    """An independent, writable copy (C order). Use it before handing an array to code that
    modifies it."""
    identifier = "quanta.numpy.copy"
    display_name = "Copy Array"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"array": Output(ARRAY)}

    def process(self, inputs, ctx):
        return {"array": np.array(as_array(inputs["array"]), copy=True, order="C")}


CREATE_NODES = [
    ArrayConstructor,
    _filled("quanta.numpy.zeros", "Zeros", np.zeros, "An array of zeros with the given shape and dtype."),
    _filled("quanta.numpy.ones", "Ones", np.ones, "An array of ones with the given shape and dtype."),
    _filled("quanta.numpy.full", "Full", None, "An array filled with ``fill_value``.", fill=True),
    Arange, Linspace, Copy,
]
