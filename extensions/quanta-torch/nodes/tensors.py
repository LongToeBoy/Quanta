"""Tensor construction, conversion and shape operations.

Memory behavior (README table): NumPy to Tensor shares memory by default; Tensor to NumPy shares
memory for CPU tensors; Reshape, Transpose, Slice and Detach return views; everything else allocates.
No node modifies its input in place."""
from __future__ import annotations

import warnings

import numpy as np
import torch

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import backends
from .common import (ARRAY, CAT, DTYPES, FLOAT_DTYPES, TENSOR, as_tensor, check_size, device_input, dtype_name,
                     dtype_of, dtype_param, parse_shape, same_device, scalar, tensor_meta, torch_error)

TCAT = f"{CAT}/Tensor"
SHAPE = Parameter("json", default=[2, 3], description="an integer or a list of integers")
REQUIRES_GRAD = Parameter("bool", default=False, description="track gradients (floating-point dtypes only)")
DEVICE = Parameter("string", default="cpu", description="device string; the device input overrides it")


def _device(inputs, params) -> torch.device:
    v = inputs.get("device")
    return backends.resolve_device(str(v) if v not in (None, "") else params["device"])


def _grad(t: torch.Tensor, requires_grad: bool) -> torch.Tensor:
    if requires_grad:
        if not (t.is_floating_point() or t.is_complex()):
            raise NodeError(f"requires_grad needs a floating-point dtype, not {dtype_name(t.dtype)}")
        t.requires_grad_(True)
    return t


class NumpyToTensor(Node):
    """A tensor from a NumPy array. With ``copy`` off the tensor shares the array's memory
    (``torch.from_numpy``, no copy). Read-only arrays (QUANTA marks shared arrays read-only) follow
    ``readonly``: ``copy`` (default) copies them, ``share`` shares anyway (the tensor must then be
    treated as read-only too), ``error`` fails. A dtype change always allocates."""
    identifier = "quanta.torch.from_numpy"
    display_name = "NumPy to Tensor"
    category = TCAT
    inputs = {"array": Input(ARRAY)}
    outputs = {"tensor": Output(TENSOR), "shares_memory": Output("core.bool")}
    parameters = {"copy": Parameter("bool", default=False, description="always copy into new memory"),
                  "readonly": Parameter("choice", default="copy", choices=("copy", "share", "error"),
                                        description="policy for read-only arrays"),
                  "dtype": dtype_param(), "requires_grad": REQUIRES_GRAD}

    def process(self, inputs, ctx):
        p = self.parameters
        a = inputs["array"]
        if not isinstance(a, np.ndarray):
            raise NodeError(f"array: expected a NumPy array, got {type(a).__name__}")
        if a.dtype.kind not in "biufc":
            raise NodeError(f"array: dtype {a.dtype} has no tensor equivalent")
        copy = p["copy"]
        if not a.flags.writeable and not copy:
            if p["readonly"] == "error":
                raise NodeError("array is read-only; set readonly = copy (or share) or copy = true")
            copy = p["readonly"] == "copy"
        if not a.dtype.isnative:  # torch needs native byte order: convert (a copy)
            a, copy = a.astype(a.dtype.newbyteorder("=")), False
            shared = False
        else:
            shared = not copy
        try:
            if copy:
                t = torch.from_numpy(np.array(a, copy=True, order="C"))
            else:
                with warnings.catch_warnings():  # the documented "share" policy for read-only arrays
                    warnings.filterwarnings("ignore", message=".*not writable.*")
                    t = torch.from_numpy(a)
        except TypeError as exc:
            raise NodeError(f"array: {exc}") from None
        dt = dtype_of(p["dtype"])
        if dt is not None and dt != t.dtype:
            t, shared = t.to(dt), False
        t = _grad(t, p["requires_grad"])
        return {"tensor": t, "shares_memory": shared}


class TensorToNumpy(Node):
    """A NumPy array from a tensor. CPU tensors share memory (the array is read-only, so the
    tensor cannot be changed through it); tensors on other devices are copied to the host;
    gradient tracking is dropped (detach). bfloat16 has no NumPy type and becomes float32."""
    identifier = "quanta.torch.to_numpy"
    display_name = "Tensor to NumPy"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"array": Output(ARRAY), "shares_memory": Output("core.bool")}
    parameters = {"copy": Parameter("bool", default=False, description="always return an independent, writable copy")}

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"]).detach()
        shared = t.device.type == "cpu"
        host = t if shared else t.to("cpu")
        if host.dtype == torch.bfloat16:
            host, shared = host.to(torch.float32), False
        host = host.resolve_conj().resolve_neg()
        shared = shared and host.data_ptr() == t.data_ptr()
        try:
            a = host.numpy()
        except (TypeError, RuntimeError) as exc:
            raise NodeError(f"tensor: {exc}") from None
        if self.parameters["copy"]:
            return {"array": a.copy(), "shares_memory": False}
        if shared:
            a = a.view()
            a.flags.writeable = False
        return {"array": a, "shares_memory": shared}


class TensorConstructor(Node):
    """A new tensor from nested lists of numbers (``torch.tensor``, always a copy). The ``data``
    input, when connected, overrides the parameter."""
    identifier = "quanta.torch.tensor"
    display_name = "Tensor Constructor"
    category = TCAT
    inputs = {"data": Input("core.list", optional=True), "device": device_input()}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"data": Parameter("json", default=[[1.0, 2.0], [3.0, 4.0]], description="a number or nested lists"),
                  "dtype": dtype_param(), "device": DEVICE, "requires_grad": REQUIRES_GRAD}

    def process(self, inputs, ctx):
        p = self.parameters
        data = inputs.get("data", p["data"])
        if data is None:
            raise NodeError("data is empty")
        try:
            t = torch.tensor(data, dtype=dtype_of(p["dtype"]), device=_device(inputs, p))
        except (TypeError, ValueError, RuntimeError) as exc:
            raise torch_error(exc, "data") from None
        return {"tensor": _grad(t, p["requires_grad"])}


class TensorShape(Node):
    """Shape, rank, element count, dtype, device and gradient flag of a tensor. Reads metadata only."""
    identifier = "quanta.torch.shape"
    display_name = "Tensor Shape"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"shape": Output("core.list"), "ndim": Output("core.int"), "numel": Output("core.int"),
               "dtype": Output("core.string"), "device": Output("core.string"),
               "requires_grad": Output("core.bool"), "info": Output("core.dict")}
    run_in_thread = False

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        m = tensor_meta(t)
        return {"shape": m["shape"], "ndim": t.ndim, "numel": m["numel"], "dtype": m["dtype"],
                "device": m["device"], "requires_grad": m["requires_grad"], "info": m}


class Reshape(Node):
    """A tensor with a new shape (one dimension may be -1). A view when the memory layout allows it,
    a copy otherwise (``torch.reshape``). Keeps gradient tracking."""
    identifier = "quanta.torch.reshape"
    display_name = "Reshape"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"shape": Parameter("json", default=[-1], description="integers; one may be -1")}
    run_in_thread = False

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        try:
            return {"tensor": t.reshape(parse_shape(self.parameters["shape"], allow_infer=True))}
        except RuntimeError as exc:
            raise torch_error(exc, "reshape") from None


class Transpose(Node):
    """Swaps two dimensions, or reorders all of them with ``dims`` (a permutation). Always a view;
    keeps gradient tracking."""
    identifier = "quanta.torch.transpose"
    display_name = "Transpose"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"dim0": Parameter("int", default=0), "dim1": Parameter("int", default=1),
                  "dims": Parameter("json", default=None, description="optional full permutation, e.g. [2, 0, 1]")}
    run_in_thread = False

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        p = self.parameters
        try:
            if p["dims"] not in (None, []):
                return {"tensor": t.permute(*parse_shape(p["dims"], "dims"))}
            return {"tensor": t.transpose(p["dim0"], p["dim1"])}
        except (RuntimeError, IndexError) as exc:
            raise torch_error(exc, "transpose") from None


class Slice(Node):
    """Elements ``start:stop:step`` along ``dim`` (Python slice rules; step > 0). Always a view;
    keeps gradient tracking."""
    identifier = "quanta.torch.slice"
    display_name = "Slice"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"dim": Parameter("int", default=0), "start": Parameter("int", default=None),
                  "stop": Parameter("int", default=None), "step": Parameter("int", default=1, minimum=1)}
    run_in_thread = False

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        p = self.parameters
        if t.ndim == 0:
            raise NodeError("cannot slice a 0-dimensional tensor")
        if not -t.ndim <= p["dim"] < t.ndim:
            raise NodeError(f"dim {p['dim']} is out of range for a {t.ndim}-dimensional tensor")
        index = [slice(None)] * t.ndim
        index[p["dim"]] = slice(p["start"], p["stop"], p["step"])
        return {"tensor": t[tuple(index)]}


_JOIN_INPUTS = {"a": Input(TENSOR), "b": Input(TENSOR), "c": Input(TENSOR, optional=True),
                "d": Input(TENSOR, optional=True),
                "tensors": Input("core.list", optional=True, description="more tensors, appended after a to d")}


def _joined(inputs) -> list[torch.Tensor]:
    ts = [as_tensor(inputs[k], k) for k in ("a", "b", "c", "d") if inputs.get(k) is not None]
    ts += [as_tensor(t, "tensors") for t in inputs.get("tensors") or []]
    for t in ts[1:]:
        same_device("a", ts[0], "every input", t)
    return ts


class Concatenate(Node):
    """Joins tensors along an existing dimension (``torch.cat``). Allocates; keeps gradient tracking."""
    identifier = "quanta.torch.concatenate"
    display_name = "Concatenate"
    category = TCAT
    inputs = _JOIN_INPUTS
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"dim": Parameter("int", default=0)}

    def process(self, inputs, ctx):
        try:
            return {"tensor": torch.cat(_joined(inputs), dim=self.parameters["dim"])}
        except (RuntimeError, IndexError) as exc:
            raise torch_error(exc, "concatenate") from None


class Stack(Node):
    """Joins equal-shaped tensors along a new dimension (``torch.stack``). Allocates; keeps gradient tracking."""
    identifier = "quanta.torch.stack"
    display_name = "Stack"
    category = TCAT
    inputs = _JOIN_INPUTS
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"dim": Parameter("int", default=0)}

    def process(self, inputs, ctx):
        try:
            return {"tensor": torch.stack(_joined(inputs), dim=self.parameters["dim"])}
        except (RuntimeError, IndexError) as exc:
            raise torch_error(exc, "stack") from None


class Cast(Node):
    """Converts the element type. Allocates unless the dtype is already right (then the input
    passes through). Float-to-float casts keep gradient tracking; casts to integers cannot."""
    identifier = "quanta.torch.cast"
    display_name = "Cast"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"dtype": dtype_param("float32", auto=False)}

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        dt = DTYPES[self.parameters["dtype"]]
        if dt == t.dtype:
            return {"tensor": t}
        if dtype_name(dt) in FLOAT_DTYPES and t.device.type != "cpu":
            from .devices import _check_dtype_on
            _check_dtype_on(t.device, dt)
        try:
            return {"tensor": t.to(dt)}
        except RuntimeError as exc:
            raise torch_error(exc, f"cast to {dtype_name(dt)}") from None


class Detach(Node):
    """The same data without gradient tracking (``detach``): a view that shares memory; gradients
    no longer flow back through it."""
    identifier = "quanta.torch.detach"
    display_name = "Detach"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"tensor": Output(TENSOR)}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"tensor": as_tensor(inputs["tensor"]).detach()}


class Clone(Node):
    """An independent copy in new memory. Keeps gradient tracking (gradients flow back to the
    source) unless ``detach`` is set."""
    identifier = "quanta.torch.clone"
    display_name = "Clone"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"detach": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        return {"tensor": (t.detach() if self.parameters["detach"] else t).clone()}


class _Fill(Node):
    category = TCAT
    inputs = {"device": device_input()}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"shape": SHAPE, "dtype": dtype_param("float32", auto=False), "device": DEVICE,
                  "requires_grad": REQUIRES_GRAD}
    fill = staticmethod(torch.zeros)

    def process(self, inputs, ctx):
        p = self.parameters
        shape = parse_shape(p["shape"])
        check_size(shape)
        try:
            t = self.fill(shape, dtype=DTYPES[p["dtype"]], device=_device(inputs, p))
        except RuntimeError as exc:
            raise torch_error(exc, self.display_name) from None
        return {"tensor": _grad(t, p["requires_grad"])}


class Zeros(_Fill):
    """A new tensor filled with 0."""
    identifier = "quanta.torch.zeros"
    display_name = "Zeros"
    fill = staticmethod(torch.zeros)


class Ones(_Fill):
    """A new tensor filled with 1."""
    identifier = "quanta.torch.ones"
    display_name = "Ones"
    fill = staticmethod(torch.ones)


class RandomTensor(Node):
    """A random tensor from the node's own seeded generator: every activation draws the next
    values. Values are drawn on the CPU and then moved, so a seed gives the same numbers on every
    backend. An empty seed gives a new sequence each run."""
    identifier = "quanta.torch.random"
    display_name = "Random Tensor"
    category = TCAT
    inputs = {"device": device_input()}
    outputs = {"tensor": Output(TENSOR)}
    parameters = {"shape": SHAPE,
                  "distribution": Parameter("choice", default="normal", choices=("normal", "uniform", "integers")),
                  "mean": Parameter("float", default=0.0), "std": Parameter("float", default=1.0, minimum=0.0),
                  "low": Parameter("float", default=0.0, description="uniform and integers (inclusive)"),
                  "high": Parameter("float", default=1.0, description="uniform and integers (exclusive)"),
                  "seed": Parameter("int", default=0, minimum=0, description="empty: a new sequence each run"),
                  "dtype": dtype_param("float32", auto=False), "device": DEVICE, "requires_grad": REQUIRES_GRAD}
    stateful = True

    def reset(self):
        self._gen = torch.Generator(device="cpu")
        seed = self.parameters["seed"]
        self._seed = self._gen.seed() if seed is None else self._gen.manual_seed(seed).initial_seed()

    def process(self, inputs, ctx):
        p = self.parameters
        shape = parse_shape(p["shape"])
        check_size(shape)
        dt = DTYPES[p["dtype"]]
        dist = p["distribution"]
        if dist == "integers":
            t = torch.randint(int(p["low"]), int(p["high"]), shape, generator=self._gen, dtype=torch.int64)
            t = t.to(dt)
        else:
            if dtype_name(dt) not in FLOAT_DTYPES:
                raise NodeError(f"{dist} values need a floating-point dtype, not {dtype_name(dt)}")
            work = torch.float64 if dt == torch.float64 else torch.float32
            if dist == "normal":
                t = torch.randn(shape, generator=self._gen, dtype=work) * p["std"] + p["mean"]
            else:
                if p["high"] <= p["low"]:
                    raise NodeError("uniform: high must be greater than low")
                t = torch.rand(shape, generator=self._gen, dtype=work) * (p["high"] - p["low"]) + p["low"]
            t = t.to(dt)
        dev = _device(inputs, p)
        if dev.type != "cpu":
            t = t.to(dev)
        return {"tensor": _grad(t, p["requires_grad"])}


class TensorCompare(Node):
    """Compares two tensors: exact equality (same shape, dtype and values), closeness within
    ``rtol``/``atol`` and the largest absolute difference."""
    identifier = "quanta.torch.compare"
    display_name = "Tensor Compare"
    category = TCAT
    inputs = {"a": Input(TENSOR), "b": Input(TENSOR)}
    outputs = {"equal": Output("core.bool"), "close": Output("core.bool"), "max_abs_diff": Output("core.float")}
    parameters = {"rtol": Parameter("float", default=1e-5, minimum=0.0),
                  "atol": Parameter("float", default=1e-8, minimum=0.0)}

    def process(self, inputs, ctx):
        a, b = as_tensor(inputs["a"], "a").detach(), as_tensor(inputs["b"], "b").detach()
        same_device("a", a, "b", b)
        if a.shape != b.shape:
            raise NodeError(f"shapes differ: {tuple(a.shape)} and {tuple(b.shape)}")
        equal = bool(torch.equal(a, b)) and a.dtype == b.dtype
        common = torch.promote_types(a.dtype, b.dtype)
        if not (common.is_floating_point or common.is_complex):
            common = torch.float64
        x, y = a.to(common), b.to(common)
        close = bool(torch.allclose(x, y, rtol=self.parameters["rtol"], atol=self.parameters["atol"], equal_nan=True))
        diff = float((x - y).abs().max().item()) if a.numel() else 0.0
        return {"equal": equal, "close": close, "max_abs_diff": diff}


class TensorToNumber(Node):
    """The value of a one-element tensor as a Python number (reads it: waits for the device)."""
    identifier = "quanta.torch.item"
    display_name = "Tensor to Number"
    category = TCAT
    inputs = {"tensor": Input(TENSOR)}
    outputs = {"value": Output("core.float")}

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        v = scalar(t)
        if v is None:
            raise NodeError(f"tensor has {t.numel()} elements; Tensor to Number needs exactly one")
        return {"value": v}


NODES = [NumpyToTensor, TensorToNumpy, TensorConstructor, TensorShape, Reshape, Transpose, Slice, Concatenate,
         Stack, Cast, Detach, Clone, Zeros, Ones, RandomTensor, TensorCompare, TensorToNumber]
