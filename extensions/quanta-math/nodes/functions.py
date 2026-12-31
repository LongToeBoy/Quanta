"""Real functions of floats: roots, exponentials, logarithms and trigonometry. Angles are in
radians; use Degrees to Radians / Radians to Degrees to convert. Inputs accept any number and the
result is always a float. Out-of-domain inputs (sqrt(-1), ln(0), asin(2)) fail the activation."""
from __future__ import annotations

import math

from quanta.sdk import Input, Node, NodeError, Output


def _num(v, name: str):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise NodeError(f"'{name}' must be a number, got {type(v).__name__}")
    return v


def _unary(ident: str, name: str, fn, doc: str, category: str):
    def process(self, inputs, ctx):
        x = _num(inputs["value"], "value")
        try:
            return {"result": float(fn(x))}
        except (ValueError, OverflowError) as exc:
            raise NodeError(f"{name}({x!r}): {exc}") from None

    return type(name.replace(" ", "").replace("-", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name, "category": category,
        "inputs": {"value": Input("core.number")}, "outputs": {"result": Output("core.float")},
        "run_in_thread": False, "process": process})


F, T = "Math/Functions", "Math/Trigonometry"
FUNCTION_NODES = [
    _unary("quanta.math.sqrt", "Square Root", math.sqrt, "Square root (value >= 0).", F),
    _unary("quanta.math.exp", "Exponential", math.exp, "e ** value.", F),
    _unary("quanta.math.ln", "Natural Logarithm", math.log, "ln(value), value > 0.", F),
    _unary("quanta.math.log10", "Base-10 Logarithm", math.log10, "log10(value), value > 0.", F),
    _unary("quanta.math.sin", "Sine", math.sin, "sin(value), value in radians.", T),
    _unary("quanta.math.cos", "Cosine", math.cos, "cos(value), value in radians.", T),
    _unary("quanta.math.tan", "Tangent", math.tan, "tan(value), value in radians.", T),
    _unary("quanta.math.asin", "Arcsine", math.asin, "asin(value) in radians, value in [-1, 1].", T),
    _unary("quanta.math.acos", "Arccosine", math.acos, "acos(value) in radians, value in [-1, 1].", T),
    _unary("quanta.math.atan", "Arctangent", math.atan, "atan(value) in radians.", T),
    _unary("quanta.math.radians", "Degrees to Radians", math.radians, "Converts degrees to radians.", T),
    _unary("quanta.math.degrees", "Radians to Degrees", math.degrees, "Converts radians to degrees.", T),
]


class Atan2(Node):
    """atan2(y, x): the angle of the point (x, y) in radians, in (-pi, pi]."""
    identifier = "quanta.math.atan2"
    display_name = "Atan2"
    category = T
    inputs = {"y": Input("core.number"), "x": Input("core.number")}
    outputs = {"result": Output("core.float")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"result": math.atan2(_num(inputs["y"], "y"), _num(inputs["x"], "x"))}


FUNCTION_NODES.append(Atan2)
