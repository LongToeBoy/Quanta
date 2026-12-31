"""Elementwise arithmetic with broadcasting, functions, linear algebra and reductions."""
from __future__ import annotations

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import (ARRAY, AXIS, ERRORS, KEEPDIMS, RESULT_OUTPUTS, as_array, check_size, guarded,
                     parse_axis, result)

ARITH, LINALG, STATS = "NumPy/Arithmetic", "NumPy/Linear Algebra", "NumPy/Statistics"


def _check_broadcast(a, b):
    try:
        shape = np.broadcast_shapes(a.shape, b.shape)
    except ValueError:
        raise NodeError(f"shapes {a.shape} and {b.shape} cannot be broadcast together") from None
    check_size(int(np.prod(shape, dtype=np.float64)))


def _binary(ident, name, fn, doc, b_default):
    def process(self, inputs, ctx):
        a = as_array(inputs["a"], "a")
        b = as_array(inputs["b"] if inputs.get("b") is not None else self.parameters["b"], "b")
        _check_broadcast(a, b)
        return {"result": np.asarray(guarded(self.parameters["errors"], fn, a, b))}

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc + " Broadcasts: shapes are compared from the last axis, and axes of length 1 "
                         "stretch. ``b`` falls back to the parameter when not connected.",
        "__module__": __name__, "identifier": ident, "display_name": name, "category": ARITH,
        "inputs": {"a": Input(ARRAY), "b": Input(ARRAY, "array or number", optional=True)},
        "outputs": {"result": Output(ARRAY)},
        "parameters": {"b": Parameter("float", default=b_default, description="used when b is not connected"),
                       "errors": ERRORS},
        "process": process})


BINARY_OPS = {
    "add": np.add, "subtract": np.subtract, "multiply": np.multiply, "divide": np.divide,
    "floor_divide": np.floor_divide, "power": np.power, "mod": np.mod, "maximum": np.maximum,
    "minimum": np.minimum, "arctan2": np.arctan2, "hypot": np.hypot,
    "greater": np.greater, "greater_equal": np.greater_equal, "less": np.less, "less_equal": np.less_equal,
    "equal": np.equal, "not_equal": np.not_equal, "logical_and": np.logical_and, "logical_or": np.logical_or,
    "logical_xor": np.logical_xor,
}

UNARY_OPS = {
    "abs": np.abs, "negative": np.negative, "sqrt": np.sqrt, "square": np.square, "exp": np.exp,
    "log": np.log, "log10": np.log10, "log2": np.log2, "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "arcsin": np.arcsin, "arccos": np.arccos, "arctan": np.arctan, "sinh": np.sinh, "cosh": np.cosh,
    "tanh": np.tanh, "floor": np.floor, "ceil": np.ceil, "round": np.round, "sign": np.sign,
    "reciprocal": lambda a: np.reciprocal(a.astype(np.float64) if a.dtype.kind in "biu" else a),
    "conjugate": np.conjugate, "real": np.real, "imag": np.imag, "logical_not": np.logical_not,
    "isnan": np.isnan, "isfinite": np.isfinite, "deg2rad": np.deg2rad, "rad2deg": np.rad2deg,
}


class ElementwiseBinary(Node):
    """Any elementwise operation of two arrays with broadcasting: arithmetic, maximum/minimum,
    arctan2, hypot, comparisons (boolean result) and logical operations."""
    identifier = "quanta.numpy.binary"
    display_name = "Elementwise Binary"
    category = ARITH
    inputs = {"a": Input(ARRAY), "b": Input(ARRAY, "array or number", optional=True)}
    outputs = {"result": Output(ARRAY)}
    parameters = {"operation": Parameter("choice", default="add", choices=tuple(BINARY_OPS)),
                  "b": Parameter("float", default=0.0, description="used when b is not connected"),
                  "errors": ERRORS}

    def process(self, inputs, ctx):
        a = as_array(inputs["a"], "a")
        b = as_array(inputs["b"] if inputs.get("b") is not None else self.parameters["b"], "b")
        _check_broadcast(a, b)
        return {"result": np.asarray(guarded(self.parameters["errors"], BINARY_OPS[self.parameters["operation"]], a, b))}


class ElementwiseFunction(Node):
    """Applies a function to every element: abs, sqrt, exp, log, trigonometry (radians), rounding,
    sign, reciprocal, conjugate, real and imaginary parts, tests and angle conversions."""
    identifier = "quanta.numpy.function"
    display_name = "Elementwise Function"
    category = ARITH
    inputs = {"array": Input(ARRAY)}
    outputs = {"result": Output(ARRAY)}
    parameters = {"function": Parameter("choice", default="abs", choices=tuple(UNARY_OPS)), "errors": ERRORS}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        r = np.asarray(guarded(self.parameters["errors"], UNARY_OPS[self.parameters["function"]], a))
        if np.shares_memory(r, a):  # np.real of a real array returns the input itself
            r = r.copy()
        return {"result": r}


class Clip(Node):
    """Limits every element to [minimum, maximum]."""
    identifier = "quanta.numpy.clip"
    display_name = "Clip"
    category = ARITH
    inputs = {"array": Input(ARRAY)}
    outputs = {"result": Output(ARRAY)}
    parameters = {"minimum": Parameter("float", default=0.0), "maximum": Parameter("float", default=1.0)}

    def process(self, inputs, ctx):
        lo, hi = self.parameters["minimum"], self.parameters["maximum"]
        if lo > hi:
            raise NodeError("minimum is greater than maximum")
        return {"result": guarded("ignore", np.clip, as_array(inputs["array"]), lo, hi)}


class MatrixMultiply(Node):
    """Matrix product ``a @ b``. 2-D arrays are matrices; higher dimensions are stacks of
    matrices; a 1-D operand is treated as a vector. A vector times a vector gives a 0-D result
    (also output as ``value``)."""
    identifier = "quanta.numpy.matmul"
    display_name = "Matrix Multiply"
    category = LINALG
    inputs = {"a": Input(ARRAY), "b": Input(ARRAY)}
    outputs = dict(RESULT_OUTPUTS)

    def process(self, inputs, ctx):
        a, b = as_array(inputs["a"], "a"), as_array(inputs["b"], "b")
        if a.ndim == 0 or b.ndim == 0:
            raise NodeError("Matrix Multiply needs arrays with at least one dimension; use Multiply for scalars")
        return result(guarded("ignore", np.matmul, a, b))


class Dot(Node):
    """``numpy.dot``: the inner product of vectors, the matrix product of 2-D arrays, a sum product
    over the last axis of ``a`` and the second-to-last of ``b`` otherwise. With ``conjugate`` the
    first operand is conjugated (``vdot`` for flattened arrays)."""
    identifier = "quanta.numpy.dot"
    display_name = "Dot Product"
    category = LINALG
    inputs = {"a": Input(ARRAY), "b": Input(ARRAY)}
    outputs = dict(RESULT_OUTPUTS)
    parameters = {"conjugate": Parameter("bool", default=False, description="vdot: conjugate a and flatten both")}

    def process(self, inputs, ctx):
        a, b = as_array(inputs["a"], "a"), as_array(inputs["b"], "b")
        fn = np.vdot if self.parameters["conjugate"] else np.dot
        return result(guarded("ignore", fn, a, b))


NORM_ORDERS = {"2": None, "1": 1, "inf": np.inf, "-inf": -np.inf, "fro": "fro", "nuc": "nuc", "0": 0, "-1": -1, "-2": -2}


class Norm(Node):
    """Vector or matrix norm (``numpy.linalg.norm``). Default: the Euclidean norm of the flattened
    array; with ``axis`` set, one norm per slice (two axes give matrix norms)."""
    identifier = "quanta.numpy.norm"
    display_name = "Norm"
    category = LINALG
    inputs = {"array": Input(ARRAY)}
    outputs = dict(RESULT_OUTPUTS)
    parameters = {"order": Parameter("choice", default="2", choices=tuple(NORM_ORDERS),
                                     description="2: Euclidean, 1: sum of absolute values, inf: largest absolute value; "
                                                 "fro and nuc need two axes or a 2-D array"),
                  "axis": AXIS, "keepdims": KEEPDIMS}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        axis = parse_axis(self.parameters["axis"])
        order = NORM_ORDERS[self.parameters["order"]]
        if order is not None and axis is None and a.ndim > 2:
            raise NodeError("this order needs axis for arrays with more than 2 dimensions")
        return result(guarded("ignore", np.linalg.norm, a, ord=order, axis=axis, keepdims=self.parameters["keepdims"]))


def _reduction(ident, name, fn, nanfn, doc, *, ddof=False, empty_ok=True):
    params = {"axis": AXIS, "keepdims": KEEPDIMS,
              "ignore_nan": Parameter("bool", default=False, description="skip NaN values")}
    if ddof:
        params["ddof"] = Parameter("int", default=0, minimum=0,
                                   description="delta degrees of freedom: 0 population, 1 sample")

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        if a.size == 0 and not empty_ok:
            raise NodeError(f"{name} of an empty array is undefined")
        p = self.parameters
        kw = {"axis": parse_axis(p["axis"]), "keepdims": p["keepdims"]}
        if ddof:
            kw["ddof"] = p["ddof"]
        f = nanfn if p["ignore_nan"] else fn
        return result(guarded("ignore", f, a, **kw))

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc + " Over all elements by default, or along ``axis``; a 0-D result is also "
                         "output as ``value``.",
        "__module__": __name__, "identifier": ident, "display_name": name, "category": STATS,
        "inputs": {"array": Input(ARRAY)}, "outputs": dict(RESULT_OUTPUTS), "parameters": params,
        "process": process})


MATH_NODES = [
    _binary("quanta.numpy.add", "Array Add", np.add, "a + b, element by element.", 0.0),
    _binary("quanta.numpy.subtract", "Array Subtract", np.subtract, "a - b, element by element.", 0.0),
    _binary("quanta.numpy.multiply", "Array Multiply", np.multiply, "a * b, element by element.", 1.0),
    _binary("quanta.numpy.divide", "Array Divide", np.divide, "a / b (true division), element by element; "
            "division by zero gives inf or nan unless errors is raise.", 1.0),
    _binary("quanta.numpy.power", "Array Power", np.power, "a ** b, element by element.", 2.0),
    ElementwiseBinary, ElementwiseFunction, Clip, MatrixMultiply, Dot, Norm,
    _reduction("quanta.numpy.mean", "Array Mean", np.mean, np.nanmean, "Arithmetic mean.", empty_ok=False),
    _reduction("quanta.numpy.std", "Array Standard Deviation", np.std, np.nanstd,
               "Standard deviation (population by default; ddof 1 for the sample estimate).", ddof=True,
               empty_ok=False),
    _reduction("quanta.numpy.min", "Array Minimum", np.min, np.nanmin, "Smallest element.", empty_ok=False),
    _reduction("quanta.numpy.max", "Array Maximum", np.max, np.nanmax, "Largest element.", empty_ok=False),
    _reduction("quanta.numpy.sum", "Array Sum", np.sum, np.nansum, "Sum of the elements (0 for an empty array)."),
]
