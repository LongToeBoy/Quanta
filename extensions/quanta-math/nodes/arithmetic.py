"""Constants and arithmetic. Binary operators are generic: ``$T`` is bound per instance to the
connected number types (int + int -> int, float + float -> float, mixed -> core.number)."""
from __future__ import annotations

import math
import operator

from quanta.sdk import Input, Node, NodeError, Output, Parameter, ParameterError, TypeVar

NUM = {"T": TypeVar("core.number", description="int or float, from the connected inputs")}


def _num(v, name: str):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise NodeError(f"'{name}' must be a number, got {type(v).__name__}")
    return v


class IntConstant(Node):
    """Publishes a configured integer."""
    identifier = "quanta.math.int_constant"
    display_name = "Integer"
    category = "Math/Constants"
    outputs = {"value": Output("core.int")}
    parameters = {"value": Parameter("int", default=0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": self.parameters["value"]}


class FloatConstant(Node):
    """Publishes a configured float."""
    identifier = "quanta.math.float_constant"
    display_name = "Float"
    category = "Math/Constants"
    aliases = ("quanta.demo.constant",)
    outputs = {"value": Output("core.float")}
    parameters = {"value": Parameter("float", default=0.0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": float(self.parameters["value"])}


CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau, "sqrt2": math.sqrt(2.0),
             "ln2": math.log(2.0), "ln10": math.log(10.0), "phi": (1 + math.sqrt(5.0)) / 2}


class MathConstant(Node):
    """A mathematical constant: pi, e, tau (2 pi), sqrt(2), ln 2, ln 10 or the golden ratio phi."""
    identifier = "quanta.math.constant"
    display_name = "Math Constant"
    category = "Math/Constants"
    outputs = {"value": Output("core.float")}
    parameters = {"name": Parameter("choice", default="pi", choices=list(CONSTANTS))}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": CONSTANTS[self.parameters["name"]]}


def _binary(ident: str, name: str, op, doc: str, *, out: str = "$T", alias: tuple = (), check=None):
    def process(self, inputs, ctx):
        a, b = _num(inputs["a"], "a"), _num(inputs["b"], "b")
        if check:
            check(a, b)
        try:
            r = op(a, b)
        except ZeroDivisionError:
            raise NodeError("division by zero") from None
        except (OverflowError, ValueError) as exc:
            raise NodeError(f"{name}: {exc}") from None
        return {"result": float(r) if out == "core.float" else r}

    return type(ident.rsplit(".", 1)[1].title().replace("_", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name,
        "category": "Math/Arithmetic", "aliases": alias, "type_vars": NUM,
        "inputs": {"a": Input("$T"), "b": Input("$T")}, "outputs": {"result": Output(out)},
        "run_in_thread": False, "process": process})


def _no_negative_int_power(a, b):
    if isinstance(a, int) and isinstance(b, int) and b < 0:
        raise NodeError("an integer raised to a negative integer power is not an integer; use float inputs")


class Add(Node):
    """a + b."""
    identifier = "quanta.math.add"
    display_name = "Add"
    category = "Math/Arithmetic"
    aliases = ("quanta.demo.add",)
    type_vars = NUM
    inputs = {"a": Input("$T"), "b": Input("$T")}
    outputs = {"result": Output("$T")}
    run_in_thread = False

    @classmethod
    def migrate(cls, old_type, parameters):
        scale = parameters.pop("scale", 1.0)
        if scale != 1:
            raise ParameterError(f"the old 'scale' parameter ({scale}) is gone; follow Add with a Multiply")
        return parameters

    def process(self, inputs, ctx):
        return {"result": _num(inputs["a"], "a") + _num(inputs["b"], "b")}


Subtract = _binary("quanta.math.subtract", "Subtract", operator.sub, "a - b.")
Multiply = _binary("quanta.math.multiply", "Multiply", operator.mul, "a * b.", alias=("quanta.demo.multiply",))
Divide = _binary("quanta.math.divide", "Divide", operator.truediv, "a / b (always a float). Fails on b = 0.",
                 out="core.float")
FloorDivide = _binary("quanta.math.floor_divide", "Floor Divide", operator.floordiv,
                      "a // b, rounded toward negative infinity. Fails on b = 0.")
Modulo = _binary("quanta.math.modulo", "Modulo", operator.mod,
                 "a mod b, with the sign of b (Python's %). Fails on b = 0.")
Power = _binary("quanta.math.power", "Power", operator.pow,
                "a ** b. Integer inputs need a non-negative exponent.", check=_no_negative_int_power)
Minimum = _binary("quanta.math.min", "Minimum", min, "The smaller of a and b.")
Maximum = _binary("quanta.math.max", "Maximum", max, "The larger of a and b.")


def _unary_generic(ident: str, name: str, op, doc: str):
    def process(self, inputs, ctx):
        return {"result": op(_num(inputs["value"], "value"))}

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name,
        "category": "Math/Arithmetic", "type_vars": NUM,
        "inputs": {"value": Input("$T")}, "outputs": {"result": Output("$T")},
        "run_in_thread": False, "process": process})


Absolute = _unary_generic("quanta.math.abs", "Absolute Value", abs, "|value|.")
Negate = _unary_generic("quanta.math.negate", "Negate", operator.neg, "-value.")


class Clamp(Node):
    """Limits value to [low, high]. The bounds come from the inputs when connected, else from the
    parameters (converted to the value's type: integer parameters for an int value)."""
    identifier = "quanta.math.clamp"
    display_name = "Clamp"
    category = "Math/Arithmetic"
    type_vars = NUM
    inputs = {"value": Input("$T"), "low": Input("$T", optional=True), "high": Input("$T", optional=True)}
    outputs = {"result": Output("$T")}
    parameters = {"low": Parameter("float", default=0.0, runtime_mutable=True),
                  "high": Parameter("float", default=1.0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        v = _num(inputs["value"], "value")
        lo, hi = inputs.get("low", self.parameters["low"]), inputs.get("high", self.parameters["high"])
        if isinstance(v, int):
            if (isinstance(lo, float) and not lo.is_integer()) or (isinstance(hi, float) and not hi.is_integer()):
                raise NodeError("an integer value needs integer bounds")
            lo, hi = int(lo), int(hi)
        if lo > hi:
            raise NodeError(f"low ({lo}) is greater than high ({hi})")
        return {"result": min(max(v, lo), hi)}


class Lerp(Node):
    """Linear interpolation a + (b - a) * t. t = 0 gives a, t = 1 gives b; t is not clamped."""
    identifier = "quanta.math.lerp"
    display_name = "Linear Interpolation"
    category = "Math/Arithmetic"
    inputs = {"a": Input("core.number"), "b": Input("core.number"), "t": Input("core.number")}
    outputs = {"result": Output("core.float")}
    run_in_thread = False

    def process(self, inputs, ctx):
        a, b, t = (_num(inputs[k], k) for k in ("a", "b", "t"))
        return {"result": float(a + (b - a) * t)}


class MapRange(Node):
    """Maps value from [in_low, in_high] onto [out_low, out_high] linearly, optionally clamped."""
    identifier = "quanta.math.map_range"
    display_name = "Map Range"
    category = "Math/Arithmetic"
    inputs = {"value": Input("core.number")}
    outputs = {"result": Output("core.float")}
    parameters = {"in_low": Parameter("float", default=0.0, runtime_mutable=True),
                  "in_high": Parameter("float", default=1.0, runtime_mutable=True),
                  "out_low": Parameter("float", default=0.0, runtime_mutable=True),
                  "out_high": Parameter("float", default=1.0, runtime_mutable=True),
                  "clamp": Parameter("bool", default=False, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        p = self.parameters
        v = _num(inputs["value"], "value")
        if p["in_high"] == p["in_low"]:
            raise NodeError("the input range is empty (in_low = in_high)")
        f = (v - p["in_low"]) / (p["in_high"] - p["in_low"])
        if p["clamp"]:
            f = min(max(f, 0.0), 1.0)
        return {"result": float(p["out_low"] + (p["out_high"] - p["out_low"]) * f)}


class Round(Node):
    """Rounds to ``digits`` decimal places (half to even, like Python's round). Always a float;
    use Floor, Ceiling or To Integer for an integer."""
    identifier = "quanta.math.round"
    display_name = "Round"
    category = "Math/Arithmetic"
    inputs = {"value": Input("core.number")}
    outputs = {"result": Output("core.float")}
    parameters = {"digits": Parameter("int", default=0, minimum=-15, maximum=15)}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"result": float(round(_num(inputs["value"], "value"), self.parameters["digits"]))}


def _to_int(ident: str, name: str, op, doc: str, alias: tuple = ()):
    def process(self, inputs, ctx):
        v = _num(inputs["value"], "value")
        if isinstance(v, float) and not math.isfinite(v):
            raise NodeError(f"cannot convert {v} to an integer")
        return {"result": op(v)}

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name,
        "category": "Math/Arithmetic", "aliases": alias,
        "inputs": {"value": Input("core.number")}, "outputs": {"result": Output("core.int")},
        "run_in_thread": False, "process": process})


Floor = _to_int("quanta.math.floor", "Floor", math.floor, "Largest integer <= value.")
Ceil = _to_int("quanta.math.ceil", "Ceiling", math.ceil, "Smallest integer >= value.")
ToInt = _to_int("quanta.math.to_int", "To Integer", math.trunc, "Drops the fractional part (toward zero).")


class ToFloat(Node):
    """Explicit conversion of a number to a float."""
    identifier = "quanta.math.to_float"
    display_name = "To Float"
    category = "Math/Arithmetic"
    aliases = ("quanta.demo.to_float",)
    inputs = {"value": Input("core.number")}
    outputs = {"value": Output("core.float")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": float(_num(inputs["value"], "value"))}


ARITHMETIC_NODES = [IntConstant, FloatConstant, MathConstant, Add, Subtract, Multiply, Divide, FloorDivide, Modulo,
                    Power, Minimum, Maximum, Absolute, Negate, Clamp, Lerp, MapRange, Round, Floor, Ceil, ToInt,
                    ToFloat]
