"""Conversions between arrays and lists, numbers and bytes."""
from __future__ import annotations

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import ARRAY, DTYPES, as_array, parse_shape, readonly

CAT = "NumPy/Convert"
BYTE_ORDER = Parameter("choice", default="native", choices=("native", "little", "big"))
_ORDER = {"native": "=", "little": "<", "big": ">"}


def _dtype(name: str, order: str) -> np.dtype:
    dt = np.dtype(name)
    return dt.newbyteorder(_ORDER[order]) if dt.itemsize > 1 and dt.kind != "b" else dt


class ToList(Node):
    """Nested Python lists of Python numbers (``tolist``). Complex values become [real, imag]."""
    identifier = "quanta.numpy.to_list"
    display_name = "Array to List"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"list": Output("core.list"), "value": Output("core.number", description="for a 0-D array")}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        if a.dtype.kind == "c":
            a = np.stack([a.real, a.imag], axis=-1)
        if a.ndim == 0:
            v = a.item()
            return {"list": [v], "value": int(v) if isinstance(v, bool) else v}
        return {"list": a.tolist()}


class BytesToArray(Node):
    """Interprets bytes as an array of ``dtype`` without copying (``numpy.frombuffer``): a
    read-only view of the bytes. ``offset`` skips leading bytes, ``count`` limits the number of
    elements (0 = all), ``shape`` reshapes the result."""
    identifier = "quanta.numpy.from_bytes"
    display_name = "Bytes to Array"
    category = CAT
    run_in_thread = False
    inputs = {"data": Input("core.bytes")}
    outputs = {"array": Output(ARRAY)}
    parameters = {"dtype": Parameter("choice", default="float32", choices=DTYPES), "byte_order": BYTE_ORDER,
                  "offset": Parameter("int", default=0, minimum=0), "count": Parameter("int", default=0, minimum=0),
                  "shape": Parameter("json", default=None, description="optional; an integer or a list of integers")}

    def process(self, inputs, ctx):
        p = self.parameters
        data = inputs["data"]
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise NodeError(f"data: expected bytes, got {type(data).__name__}")
        dt = _dtype(p["dtype"], p["byte_order"])
        avail = (len(memoryview(data).cast("B")) - p["offset"])
        if avail < 0:
            raise NodeError(f"offset {p['offset']} is beyond the {avail + p['offset']} bytes of data")
        count = p["count"] or avail // dt.itemsize
        if count * dt.itemsize > avail:
            raise NodeError(f"{count} x {dt.itemsize} bytes needed after offset, {avail} available")
        if p["count"] == 0 and avail % dt.itemsize:
            raise NodeError(f"{avail} bytes is not a multiple of the {dt.itemsize}-byte {p['dtype']}; set count")
        a = np.frombuffer(data, dtype=dt, count=count, offset=p["offset"])
        if p["shape"] not in (None, []):
            try:
                a = a.reshape(parse_shape(p["shape"]))
            except ValueError as exc:
                raise NodeError(f"shape: {exc}") from None
        return {"array": readonly(a)}


class ArrayToBytes(Node):
    """The raw element bytes (C order) in the chosen byte order; ``dtype`` converts first."""
    identifier = "quanta.numpy.to_bytes"
    display_name = "Array to Bytes"
    category = CAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"data": Output("core.bytes")}
    parameters = {"dtype": Parameter("choice", default="auto", choices=("auto",) + DTYPES), "byte_order": BYTE_ORDER}

    def process(self, inputs, ctx):
        a = as_array(inputs["array"])
        p = self.parameters
        dt = _dtype(str(a.dtype) if p["dtype"] == "auto" else p["dtype"], p["byte_order"])
        if a.dtype.kind not in "biufc":
            raise NodeError(f"arrays of dtype {a.dtype} have no raw byte form")
        return {"data": a.astype(dt, copy=False).tobytes(order="C")}


CONVERT_NODES = [ToList, BytesToArray, ArrayToBytes]
