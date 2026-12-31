"""Bytes values: constants, concatenation, slicing, splitting, hex and base64."""
from __future__ import annotations

import base64
import binascii

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import MAX_BYTES, as_bytes, as_int, parse_hex

CAT = "Binary/Bytes"


class BytesConstant(Node):
    """Publishes configured bytes, written as hex ("de ad be ef"), UTF-8 text or base64."""
    identifier = "quanta.binary.constant"
    display_name = "Bytes"
    category = CAT
    outputs = {"data": Output("core.bytes")}
    parameters = {"value": Parameter("string", default="", runtime_mutable=True),
                  "format": Parameter("choice", default="hex", choices=["hex", "text", "base64"])}
    run_in_thread = False

    def process(self, inputs, ctx):
        v, f = self.parameters["value"], self.parameters["format"]
        if f == "hex":
            return {"data": parse_hex(v, "value")}
        if f == "text":
            return {"data": v.encode("utf-8")}
        try:
            return {"data": base64.b64decode(v, validate=True)}
        except binascii.Error as exc:
            raise NodeError(f"invalid base64: {exc}") from None


class Concatenate(Node):
    """The inputs joined in port order. Add inputs in the port editor."""
    identifier = "quanta.binary.concat"
    display_name = "Bytes Concatenate"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"a": Input("core.bytes"), "b": Input("core.bytes")}
    outputs = {"data": Output("core.bytes")}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        parts = [as_bytes(inputs[p], p) for p in self.inputs]
        if sum(map(len, parts)) > MAX_BYTES:
            raise NodeError("result is too large")
        return {"data": b"".join(parts)}


class Slice(Node):
    """``data[start:stop]``; ``stop`` null means the end; negative values count from the end."""
    identifier = "quanta.binary.slice"
    display_name = "Bytes Slice"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"data": Output("core.bytes")}
    parameters = {"start": Parameter("int", default=0, runtime_mutable=True),
                  "stop": Parameter("json", default=None, description="an integer, or null for the end")}
    run_in_thread = False

    def process(self, inputs, ctx):
        stop = self.parameters["stop"]
        if stop is not None:
            stop = as_int(stop, "stop")
        return {"data": as_bytes(inputs["data"])[self.parameters["start"]:stop]}


class Split(Node):
    """Splits bytes into a list: at every occurrence of ``separator`` (hex), or into chunks of
    ``size`` bytes (the last may be shorter)."""
    identifier = "quanta.binary.split"
    display_name = "Bytes Split"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"parts": Output("core.list")}
    parameters = {"mode": Parameter("choice", default="separator", choices=["separator", "chunks"]),
                  "separator": Parameter("string", default="0a", description="hex, e.g. 0d0a for CRLF"),
                  "size": Parameter("int", default=1, minimum=1),
                  "keep_empty": Parameter("bool", default=True, description="keep empty parts between separators")}
    run_in_thread = False

    def process(self, inputs, ctx):
        data, p = as_bytes(inputs["data"]), self.parameters
        if p["mode"] == "chunks":
            n = p["size"]
            return {"parts": [data[i:i + n] for i in range(0, len(data), n)]}
        sep = parse_hex(p["separator"], "separator")
        if not sep:
            raise NodeError("separator must not be empty")
        parts = data.split(sep)
        return {"parts": parts if p["keep_empty"] else [x for x in parts if x]}


class HexEncode(Node):
    """Bytes as hexadecimal text, optionally with a separator between bytes."""
    identifier = "quanta.binary.hex_encode"
    display_name = "Hex Encode"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"text": Output("core.string")}
    parameters = {"separator": Parameter("string", default="", description="e.g. a space or ':'"),
                  "uppercase": Parameter("bool", default=False)}
    run_in_thread = False

    def process(self, inputs, ctx):
        sep = self.parameters["separator"]
        s = as_bytes(inputs["data"]).hex(sep) if sep else as_bytes(inputs["data"]).hex()
        return {"text": s.upper() if self.parameters["uppercase"] else s}


class HexDecode(Node):
    """Hexadecimal text to bytes. Spaces, ':', '-', '_' and a leading 0x are ignored."""
    identifier = "quanta.binary.hex_decode"
    display_name = "Hex Decode"
    category = CAT
    inputs = {"text": Input("core.string")}
    outputs = {"data": Output("core.bytes")}
    run_in_thread = False

    def process(self, inputs, ctx):
        if not isinstance(inputs["text"], str):
            raise NodeError("text must be a string")
        return {"data": parse_hex(inputs["text"], "text")}


class Base64Encode(Node):
    """Bytes as base64 text (standard or URL-safe alphabet)."""
    identifier = "quanta.binary.base64_encode"
    display_name = "Base64 Encode"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"text": Output("core.string")}
    parameters = {"url_safe": Parameter("bool", default=False), "padding": Parameter("bool", default=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        d = as_bytes(inputs["data"])
        s = (base64.urlsafe_b64encode(d) if self.parameters["url_safe"] else base64.b64encode(d)).decode("ascii")
        return {"text": s if self.parameters["padding"] else s.rstrip("=")}


class Base64Decode(Node):
    """Base64 text to bytes. Missing padding is tolerated; other invalid characters fail."""
    identifier = "quanta.binary.base64_decode"
    display_name = "Base64 Decode"
    category = CAT
    inputs = {"text": Input("core.string")}
    outputs = {"data": Output("core.bytes")}
    parameters = {"url_safe": Parameter("bool", default=False)}
    run_in_thread = False

    def process(self, inputs, ctx):
        s = inputs["text"]
        if not isinstance(s, str):
            raise NodeError("text must be a string")
        s = "".join(s.split())
        s += "=" * (-len(s) % 4)
        try:
            if self.parameters["url_safe"]:
                return {"data": base64.b64decode(s, altchars=b"-_", validate=True)}
            return {"data": base64.b64decode(s, validate=True)}
        except (binascii.Error, ValueError) as exc:
            raise NodeError(f"invalid base64: {exc}") from None


class Length(Node):
    """Number of bytes. (Collections' Length measures any sized value; this one keeps the binary
    extension usable on its own and rejects non-bytes.)"""
    identifier = "quanta.binary.length"
    display_name = "Bytes Length"
    category = CAT
    inputs = {"data": Input("core.bytes")}
    outputs = {"length": Output("core.int")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"length": len(as_bytes(inputs["data"], "data"))}


BYTES_NODES = [BytesConstant, Concatenate, Slice, Length, Split, HexEncode, HexDecode, Base64Encode, Base64Decode]
