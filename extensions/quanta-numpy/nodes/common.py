"""Shared pieces: the array type, input coercion, parameter helpers and output conventions.

Conventions (see README):

* Arrays travel by reference. A node never modifies an input array in place.
* Nodes whose result shares memory with an input (Reshape, Flatten, Transpose, Slice, Broadcast
  To, Bytes to Array) return a read-only view, so a consumer cannot change the producer's data
  by accident. Use Copy for an independent, writable array.
* Every other node returns a fresh array that nobody else references.
* Lists and numbers are accepted wherever an array is expected (converted with ``np.asarray``).
* A result with a single value is also published on ``value`` as a Python number.
"""
from __future__ import annotations

import math

import numpy as np

from quanta.sdk import NodeError, Output, Parameter, TypeDef

ARRAY = "quanta.numpy.ndarray"
MAX_ELEMENTS = 200_000_000  # upper bound for arrays created from parameters (about 1.6 GB of float64)
DTYPES = ("float64", "float32", "float16", "int64", "int32", "int16", "int8",
          "uint64", "uint32", "uint16", "uint8", "bool", "complex128", "complex64")


def _meta(a: np.ndarray) -> dict:
    return {"shape": list(a.shape), "dtype": str(a.dtype), "ndim": a.ndim, "size": int(a.size),
            "nbytes": int(a.nbytes), "writeable": bool(a.flags.writeable),
            "c_contiguous": bool(a.flags.c_contiguous)}


def _preview(a: np.ndarray) -> dict:
    body = np.array2string(a, threshold=60, edgeitems=3, precision=5, max_line_width=96)
    if len(body) > 800:
        body = body[:800] + " ..."
    return {"kind": "text", "text": f"ndarray {a.dtype} {tuple(a.shape)}\n{body}"}


def _serialize(a: np.ndarray):
    if a.dtype.kind not in "biufc":
        raise TypeError(f"arrays of dtype {a.dtype} cannot be serialized")
    out = {"dtype": str(a.dtype), "shape": list(a.shape)}
    if a.size > 64:  # large arrays (audio, images): raw little-endian bytes, base64 in JSON
        le = a.astype(a.dtype.newbyteorder("<"), copy=False)
        out["bytes"] = np.ascontiguousarray(le).tobytes()
        return out
    if a.dtype.kind == "c":
        out.update(real=a.real.ravel().tolist(), imag=a.imag.ravel().tolist())
    else:
        out["data"] = a.ravel().tolist()
    return out


def _deserialize(d):
    if "bytes" in d:
        dt = np.dtype(d["dtype"])
        if dt.kind not in "biufc":
            raise ValueError(f"dtype {dt} is not allowed")
        raw = d["bytes"]
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("bytes: expected binary data")
        a = np.frombuffer(bytes(raw), dtype=dt.newbyteorder("<")).astype(dt, copy=False)
        return a.reshape(d["shape"])  # read-only, like other shared arrays
    if "real" in d:
        a = np.asarray(d["real"], dtype=np.float64) + 1j * np.asarray(d["imag"], dtype=np.float64)
        return a.astype(d["dtype"]).reshape(d["shape"])
    return np.asarray(d["data"], dtype=d["dtype"]).reshape(d["shape"])


ARRAY_TYPE = TypeDef(
    ARRAY, "NumPy array", "#26a69a",
    "An n-dimensional NumPy array (numpy.ndarray), passed by reference. Treat it as read-only; "
    "nodes that return views mark them read-only.",
    validator=lambda v: isinstance(v, np.ndarray), metadata=_meta, preview=_preview,
    serialize=_serialize, deserialize=_deserialize)


def as_array(v, name: str = "array") -> np.ndarray:
    """An ndarray from an array, list, tuple or number, without copying an ndarray."""
    if isinstance(v, np.ndarray):
        return v
    if isinstance(v, (bytes, bytearray, memoryview)):
        raise NodeError(f"{name}: bytes are not an array; use Bytes to Array")
    if isinstance(v, (bool, int, float, complex, list, tuple, np.generic)):
        try:
            a = np.asarray(v)
        except (ValueError, TypeError):
            raise NodeError(f"{name}: the list is ragged or holds non-numeric items") from None
        if a.dtype == object:
            raise NodeError(f"{name}: the list is ragged or holds non-numeric items")
        if a.dtype.kind in "US":
            raise NodeError(f"{name}: the list holds strings, not numbers")
        return a
    if v is None:
        raise NodeError(f"{name}: no value")
    raise NodeError(f"{name}: expected an array, list or number, got {type(v).__name__}")


def readonly(a: np.ndarray, base: np.ndarray | None = None) -> np.ndarray:
    """``a`` itself when it owns its memory; a read-only view when it shares ``base``'s memory."""
    if base is not None and not np.shares_memory(a, base):
        return a
    v = a.view()
    v.flags.writeable = False
    return v


def check_size(n: float, what: str = "array") -> int:
    if not math.isfinite(n) or n < 0:
        raise NodeError(f"{what}: invalid size")
    if n > MAX_ELEMENTS:
        raise NodeError(f"{what}: {int(n):,} elements is more than the limit of {MAX_ELEMENTS:,}")
    return int(n)


def parse_shape(v, name: str = "shape") -> tuple[int, ...]:
    if isinstance(v, np.ndarray):
        v = v.tolist()
    if isinstance(v, bool):
        raise NodeError(f"{name}: expected an integer or a list of integers")
    if isinstance(v, int):
        v = [v]
    if not isinstance(v, (list, tuple)) or not all(isinstance(x, int) and not isinstance(x, bool) for x in v):
        raise NodeError(f"{name}: expected an integer or a list of integers, got {v!r}")
    if sum(1 for x in v if x == -1) > 1 or any(x < -1 for x in v):
        raise NodeError(f"{name}: dimensions must be >= 0 (one may be -1)")
    return tuple(v)


def parse_axis(v, name: str = "axis"):
    """None (all axes), an int, or a tuple of ints."""
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, bool):
        raise NodeError(f"{name}: expected an integer, a list of integers or empty")
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return parse_axis([int(x) for x in v.replace(" ", "").split(",") if x], name)
        except ValueError:
            raise NodeError(f"{name}: expected integers, got {v!r}") from None
    if isinstance(v, (list, tuple)) and all(isinstance(x, int) and not isinstance(x, bool) for x in v):
        return v[0] if len(v) == 1 else tuple(v)
    raise NodeError(f"{name}: expected an integer, a list of integers or empty, got {v!r}")


def dtype_of(name: str | None):
    return None if name in (None, "", "auto") else np.dtype(name)


def dtype_param(default: str = "auto", auto: bool = True, description: str = "") -> Parameter:
    choices = (("auto",) if auto else ()) + DTYPES
    return Parameter("choice", default=default, choices=choices, description=description or
                     ("element type; auto keeps or infers it" if auto else "element type"))


AXIS = Parameter("json", default=None, description="axis or list of axes; empty means all axes")
KEEPDIMS = Parameter("bool", default=False, description="keep reduced axes with length 1")
ERRORS = Parameter("choice", default="ignore", choices=("ignore", "raise"),
                   description="floating-point errors (division by zero, overflow, invalid): "
                               "ignore gives inf/nan, raise fails the node")


def py_value(a: np.ndarray):
    """A Python int or float for a single real value, else None."""
    if a.size != 1 or a.dtype.kind not in "biuf":
        return None
    x = a.reshape(()).item()
    return float(x) if isinstance(x, float) else int(x)


def result(a, **extra) -> dict:
    """The standard outputs: ``result`` (always an array) and ``value`` for a single real value."""
    a = np.asarray(a)
    out = {"result": a, **extra}
    v = py_value(a) if a.ndim == 0 else None
    if v is not None:
        out["value"] = v
    return out


RESULT_OUTPUTS = {"result": Output(ARRAY),
                  "value": Output("core.number", description="the result as a number, when it is a single value")}


def guarded(errors: str, fn, *args, **kw):
    """Run a NumPy call, turning NumPy's exceptions into node errors."""
    try:
        with np.errstate(all=errors):
            return fn(*args, **kw)
    except FloatingPointError as exc:
        raise NodeError(f"floating-point error: {exc}") from None
    except (ValueError, TypeError, IndexError, np.linalg.LinAlgError) as exc:
        raise NodeError(str(exc)) from None
    except MemoryError:
        raise NodeError("not enough memory for the result") from None
