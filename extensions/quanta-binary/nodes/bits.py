"""Bitwise operations on integers. Python integers are unbounded; ``width`` (bits, 0 = no limit)
masks results to a fixed-size unsigned register, as hardware registers behave."""
from __future__ import annotations

import operator

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import as_int

CAT = "Binary/Bits"
WIDTH = Parameter("int", default=0, minimum=0, maximum=4096, description="register width in bits (0 = unbounded)")


def _mask(v: int, width: int) -> int:
    return v & ((1 << width) - 1) if width else v


def _binop(ident: str, name: str, op, doc: str):
    def process(self, inputs, ctx):
        return {"result": _mask(op(as_int(inputs["a"], "a"), as_int(inputs["b"], "b")), self.parameters["width"])}

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name, "category": CAT,
        "inputs": {"a": Input("core.int"), "b": Input("core.int")}, "outputs": {"result": Output("core.int")},
        "parameters": {"width": WIDTH}, "run_in_thread": False, "process": process})


BitAnd = _binop("quanta.binary.and", "Bitwise AND", operator.and_, "a & b.")
BitOr = _binop("quanta.binary.or", "Bitwise OR", operator.or_, "a | b.")
BitXor = _binop("quanta.binary.xor", "Bitwise XOR", operator.xor, "a ^ b.")


class BitNot(Node):
    """Inverts every bit of a ``width``-bit unsigned value (e.g. width 8: 0x0F -> 0xF0). With
    width 0 it is Python's ~value (-value - 1)."""
    identifier = "quanta.binary.not"
    display_name = "Bitwise NOT"
    category = CAT
    inputs = {"value": Input("core.int")}
    outputs = {"result": Output("core.int")}
    parameters = {"width": Parameter("int", default=8, minimum=0, maximum=4096,
                                     description="register width in bits (0 = Python ~x)")}
    run_in_thread = False

    def process(self, inputs, ctx):
        v, w = as_int(inputs["value"], "value"), self.parameters["width"]
        if w and not 0 <= v < (1 << w):
            raise NodeError(f"value {v} does not fit in an unsigned {w}-bit register")
        return {"result": _mask(~v, w)}


class _Shift(Node):
    inputs = {"value": Input("core.int")}
    outputs = {"result": Output("core.int")}
    parameters = {"bits": Parameter("int", default=1, minimum=0, maximum=4096, runtime_mutable=True), "width": WIDTH}
    run_in_thread = False
    _left = True

    def process(self, inputs, ctx):
        v, n = as_int(inputs["value"], "value"), self.parameters["bits"]
        return {"result": _mask(v << n if self._left else v >> n, self.parameters["width"])}


class ShiftLeft(_Shift):
    """value << bits, masked to ``width`` bits when set."""
    identifier = "quanta.binary.shift_left"
    display_name = "Left Shift"
    category = CAT


class ShiftRight(_Shift):
    """value >> bits (arithmetic: a negative value stays negative), masked to ``width`` when set."""
    identifier = "quanta.binary.shift_right"
    display_name = "Right Shift"
    category = CAT
    _left = False


class ExtractBits(Node):
    """Bit extraction: ``count`` bits starting at bit ``offset`` (bit 0 = least significant),
    as an unsigned integer. ``flag`` is true when the extracted value is non-zero."""
    identifier = "quanta.binary.extract_bits"
    display_name = "Extract Bits"
    category = CAT
    inputs = {"value": Input("core.int")}
    outputs = {"result": Output("core.int"), "flag": Output("core.bool")}
    parameters = {"offset": Parameter("int", default=0, minimum=0, maximum=4096, runtime_mutable=True),
                  "count": Parameter("int", default=1, minimum=1, maximum=4096, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        v = as_int(inputs["value"], "value")
        if v < 0:
            raise NodeError("value must not be negative (mask it to a width first)")
        r = (v >> self.parameters["offset"]) & ((1 << self.parameters["count"]) - 1)
        return {"result": r, "flag": r != 0}


BIT_NODES = [BitAnd, BitOr, BitXor, BitNot, ShiftLeft, ShiftRight, ExtractBits]
