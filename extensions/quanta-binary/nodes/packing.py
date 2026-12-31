"""struct-based packing and unpacking, integer <-> bytes, byte-order swapping.

Formats use Python's struct syntax: a byte-order prefix (``<`` little, ``>`` big, ``!`` network,
``=`` native order with standard sizes) and field codes (``b``/``B`` 8-bit, ``h``/``H`` 16-bit,
``i``/``I`` 32-bit, ``q``/``Q`` 64-bit signed/unsigned integers, ``e``/``f``/``d`` 16/32/64-bit
floats, ``?`` bool, ``Ns`` N bytes, ``x`` pad byte). A format without a prefix is rejected,
because native alignment differs between machines."""
from __future__ import annotations

import struct

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import MAX_BYTES, ORDER, as_bytes, as_int

CAT = "Binary/Packing"
PREFIXES = "<>!="


def compile_format(fmt: str) -> struct.Struct:
    if not isinstance(fmt, str) or not fmt or len(fmt) > 512:
        raise NodeError("format must be a non-empty struct format of at most 512 characters")
    if fmt[0] not in PREFIXES:
        raise NodeError("format must start with a byte order: '<' little, '>' big, '!' network or '=' native")
    try:
        s = struct.Struct(fmt)
    except struct.error as exc:
        raise NodeError(f"invalid format {fmt!r}: {exc}") from None
    if s.size > MAX_BYTES:
        raise NodeError("format describes too many bytes")
    return s


def _fields(s: struct.Struct) -> int:
    return len(s.unpack(bytes(s.size)))


class Pack(Node):
    """Packs the inputs (in port order) into bytes with a struct ``format``. Add inputs in the
    port editor, one per field. A single list input supplies all fields at once."""
    identifier = "quanta.binary.pack"
    display_name = "Binary Pack"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"a": Input("core.any"), "b": Input("core.any")}
    outputs = {"data": Output("core.bytes")}
    parameters = {"format": Parameter("string", default="<hh", description="struct format, e.g. <HhI")}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        s = compile_format(self.parameters["format"])
        values = [inputs[p] for p in self.inputs]
        n = _fields(s)
        if len(values) == 1 and isinstance(values[0], (list, tuple)) and n != 1:
            values = list(values[0])
        if len(values) != n:
            raise NodeError(f"format {s.format!r} has {n} field(s), got {len(values)} value(s)")
        try:
            return {"data": s.pack(*values)}
        except struct.error as exc:
            raise NodeError(f"cannot pack: {exc}") from None


class Unpack(Node):
    """Unpacks bytes with a struct ``format`` starting at ``offset``. Each output (in port order,
    except ``values``) receives one field; ``values`` receives all fields as a list. Add or
    retype outputs in the port editor to match the format.

    With ``repeat``, the data holds consecutive records: ``values`` is a list of records and each
    named output receives that field's column (a list)."""
    identifier = "quanta.binary.unpack"
    display_name = "Binary Unpack"
    category = CAT
    dynamic_interface = {"outputs": True}
    inputs = {"data": Input("core.bytes")}
    outputs = {"values": Output("core.list"), "a": Output("core.int"), "b": Output("core.int")}
    parameters = {"format": Parameter("string", default="<hh", description="struct format, e.g. <HhI"),
                  "offset": Parameter("int", default=0, minimum=0),
                  "repeat": Parameter("bool", default=False, description="data is a sequence of records"),
                  "trailing": Parameter("choice", default="error", choices=["error", "ignore"],
                                        description="bytes left over after the format")}
    run_in_thread = False

    def process(self, inputs, ctx):
        s = compile_format(self.parameters["format"])
        data = as_bytes(inputs["data"])[self.parameters["offset"]:]
        named = [p for p in self.outputs if p != "values"]
        n = _fields(s)
        if len(named) > n:
            raise NodeError(f"{len(named)} outputs but the format has only {n} field(s)")
        if self.parameters["repeat"]:
            usable = len(data) - len(data) % s.size if s.size else 0
            if usable != len(data) and self.parameters["trailing"] == "error":
                raise NodeError(f"{len(data)} bytes is not a whole number of {s.size}-byte records")
            recs = [list(r) for r in s.iter_unpack(data[:usable])] if s.size else []
            out = {name: [r[i] for r in recs] for i, name in enumerate(named)}
            if "values" in self.outputs:
                out["values"] = recs
            return out
        if len(data) < s.size:
            raise NodeError(f"need {s.size} bytes, got {len(data)}")
        if len(data) > s.size and self.parameters["trailing"] == "error":
            raise NodeError(f"{len(data) - s.size} trailing byte(s) after the format ({s.size} bytes)")
        vals = list(s.unpack_from(data))
        out = {name: vals[i] for i, name in enumerate(named)}
        if "values" in self.outputs:
            out["values"] = vals
        return out


class IntToBytes(Node):
    """An integer as ``length`` bytes with explicit byte order and signedness. Values that do not
    fit fail."""
    identifier = "quanta.binary.int_to_bytes"
    display_name = "Integer to Bytes"
    category = CAT
    inputs = {"value": Input("core.int")}
    outputs = {"data": Output("core.bytes")}
    parameters = {"length": Parameter("int", default=4, minimum=1, maximum=64), "byteorder": ORDER,
                  "signed": Parameter("bool", default=False)}
    run_in_thread = False

    def process(self, inputs, ctx):
        p = self.parameters
        try:
            return {"data": as_int(inputs["value"], "value").to_bytes(p["length"], p["byteorder"], signed=p["signed"])}
        except OverflowError:
            kind = "signed" if p["signed"] else "unsigned"
            raise NodeError(f"{inputs['value']} does not fit in {p['length']} {kind} byte(s)") from None


class BytesToInt(Node):
    """Bytes read as one integer with explicit byte order and signedness."""
    identifier = "quanta.binary.bytes_to_int"
    display_name = "Bytes to Integer"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"value": Output("core.int")}
    parameters = {"byteorder": ORDER, "signed": Parameter("bool", default=False)}
    run_in_thread = False

    def process(self, inputs, ctx):
        d = as_bytes(inputs["data"])
        if len(d) > 4096:
            raise NodeError("at most 4096 bytes")
        return {"value": int.from_bytes(d, self.parameters["byteorder"], signed=self.parameters["signed"])}


class ByteSwap(Node):
    """Byte-order conversion: reverses the byte order within each ``width``-byte word (2 for
    16-bit, 4 for 32-bit, 8 for 64-bit values). The length must be a multiple of the width."""
    identifier = "quanta.binary.byteswap"
    display_name = "Swap Byte Order"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"data": Output("core.bytes")}
    parameters = {"width": Parameter("choice", default=2, choices=[2, 4, 8])}
    run_in_thread = False

    def process(self, inputs, ctx):
        d, w = as_bytes(inputs["data"]), int(self.parameters["width"])
        if len(d) % w:
            raise NodeError(f"{len(d)} bytes is not a multiple of {w}")
        return {"data": b"".join(d[i:i + w][::-1] for i in range(0, len(d), w))}


PACKING_NODES = [Pack, Unpack, IntToBytes, BytesToInt, ByteSwap]
