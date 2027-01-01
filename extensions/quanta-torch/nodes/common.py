"""Type ids, type definitions and helpers shared by every node.

Conventions (see README):

* Torch objects travel by reference. Nothing is serialized or copied to move it between nodes.
* Tensor nodes never modify an input tensor in place. Models and optimizers are live, mutable
  objects: nodes that train, move or load them change them in place and publish the same object.
* Every failure a user can act on is a ``NodeError`` naming the device, dtype or shape involved.
"""
from __future__ import annotations

import math
import os
import threading
import weakref
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Iterator

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

from quanta.sdk import FileRef, Input, NodeError, Parameter, TypeDef

CAT = "Machine Learning/PyTorch"
TENSOR = "quanta.torch.tensor"
MODEL = "quanta.torch.model"
OPTIMIZER = "quanta.torch.optimizer"
DATASET = "quanta.torch.dataset"
LOADER = "quanta.torch.dataloader"
STATE = "quanta.torch.model_state"
METRICS = "quanta.torch.metrics"
ARRAY = "quanta.numpy.ndarray"

DTYPES: dict[str, torch.dtype] = {
    "float32": torch.float32, "float64": torch.float64, "float16": torch.float16, "bfloat16": torch.bfloat16,
    "int64": torch.int64, "int32": torch.int32, "int16": torch.int16, "int8": torch.int8, "uint8": torch.uint8,
    "bool": torch.bool, "complex64": torch.complex64, "complex128": torch.complex128}
FLOAT_DTYPES = ("float32", "float64", "float16", "bfloat16")
MAX_ELEMENTS = 200_000_000


def dtype_name(dt: torch.dtype) -> str:
    return str(dt).removeprefix("torch.")


def dtype_param(default: str = "auto", auto: bool = True, choices: tuple[str, ...] | None = None,
                description: str = "") -> Parameter:
    names = (("auto",) if auto else ()) + (choices or tuple(DTYPES))
    return Parameter("choice", default=default, choices=names,
                     description=description or ("element type; auto keeps or infers it" if auto else "element type"))


def dtype_of(name: str | None) -> torch.dtype | None:
    return None if name in (None, "", "auto", "keep") else DTYPES[name]


# ----------------------------------------------------------------------------- tensors
def tensor_nbytes(t: torch.Tensor) -> int:
    return int(t.numel()) * int(t.element_size())


def tensor_meta(t: torch.Tensor) -> dict:
    return {"shape": list(t.shape), "dtype": dtype_name(t.dtype), "device": str(t.device),
            "requires_grad": bool(t.requires_grad), "is_leaf": bool(t.is_leaf),
            "grad_fn": type(t.grad_fn).__name__ if t.grad_fn is not None else None,
            "numel": int(t.numel()), "nbytes": tensor_nbytes(t), "layout": str(t.layout).removeprefix("torch."),
            "contiguous": bool(t.is_contiguous()) if t.layout == torch.strided else None}


def tensor_preview(t: torch.Tensor) -> dict:
    head = f"tensor {dtype_name(t.dtype)} {tuple(t.shape)} on {t.device}"
    if t.requires_grad:
        head += " requires_grad"
    # Only CPU tensors show values: reading device memory would synchronize the device.
    if t.device.type == "cpu" and t.layout == torch.strided and t.numel() <= 100_000 and t.dtype != torch.bfloat16:
        body = np.array2string(t.detach().numpy(), threshold=60, edgeitems=3, precision=5, max_line_width=96)
        if len(body) > 800:
            body = body[:800] + " ..."
        return {"kind": "text", "text": f"{head}\n{body}"}
    return {"kind": "text", "text": head}


def _tensor_serialize(t: torch.Tensor):
    # Only used by recordings (ValueCodec); values never travel between nodes this way.
    if t.layout != torch.strided or dtype_name(t.dtype) not in DTYPES:
        raise TypeError(f"{t.layout} {t.dtype} tensors cannot be serialized")
    host = t.detach().to("cpu")
    if host.dtype == torch.bfloat16:
        host = host.to(torch.float32)
    return {"dtype": dtype_name(t.dtype), "requires_grad": bool(t.requires_grad), "array": host.numpy()}


def _tensor_deserialize(d):
    name = d.get("dtype")
    if name not in DTYPES:
        raise ValueError(f"tensor dtype {name!r} is not allowed")
    a = np.array(d["array"], copy=True)
    if a.dtype == object:
        raise ValueError("tensor data is not numeric")
    t = torch.from_numpy(a).to(DTYPES[name])
    if d.get("requires_grad") and t.is_floating_point():
        t.requires_grad_(True)
    return t


TENSOR_TYPE = TypeDef(
    TENSOR, "PyTorch tensor", "#ee4c2c",
    "A torch.Tensor on any device, passed by reference. Treat it as read-only. Metadata: shape, dtype, "
    "device, requires_grad and approximate memory.",
    validator=lambda v: isinstance(v, torch.Tensor), metadata=tensor_meta, preview=tensor_preview,
    serialize=_tensor_serialize, deserialize=_tensor_deserialize)


def as_tensor(v, name: str = "tensor") -> torch.Tensor:
    if isinstance(v, torch.Tensor):
        return v
    if v is None:
        raise NodeError(f"{name}: no value")
    raise NodeError(f"{name}: expected a torch tensor, got {type(v).__name__} (convert with NumPy to Tensor "
                    f"or Tensor Constructor)")


def parse_shape(v, name: str = "shape", allow_infer: bool = False) -> tuple[int, ...]:
    if isinstance(v, bool):
        raise NodeError(f"{name}: expected an integer or a list of integers")
    if isinstance(v, int):
        v = [v]
    if not isinstance(v, (list, tuple)) or not all(isinstance(x, int) and not isinstance(x, bool) for x in v):
        raise NodeError(f"{name}: expected an integer or a list of integers, got {v!r}")
    if allow_infer:
        if sum(1 for x in v if x == -1) > 1 or any(x < -1 for x in v):
            raise NodeError(f"{name}: dimensions must be >= 0 (one may be -1)")
    elif any(x < 0 for x in v):
        raise NodeError(f"{name}: dimensions must be >= 0")
    return tuple(v)


def check_size(shape: tuple[int, ...], what: str = "tensor") -> None:
    n = math.prod(shape)
    if n > MAX_ELEMENTS:
        raise NodeError(f"{what}: {n:,} elements is more than the limit of {MAX_ELEMENTS:,}")


def same_device(name_a: str, a: torch.Tensor, name_b: str, b: torch.Tensor) -> None:
    if a.device != b.device:
        raise NodeError(f"{name_a} is on {a.device} but {name_b} is on {b.device}; move one with Tensor to Device")


def torch_error(exc: Exception, what: str = "") -> NodeError:
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return NodeError(f"{what}: {msg}" if what else msg)


# ----------------------------------------------------------------------------- models
def model_devices(m: nn.Module) -> list[str]:
    seen: dict[str, None] = {}
    for t in _tensors(m):
        seen.setdefault(str(t.device), None)
    return list(seen)


def model_dtypes(m: nn.Module) -> list[str]:
    seen: dict[str, None] = {}
    for t in _tensors(m):
        seen.setdefault(dtype_name(t.dtype), None)
    return list(seen)


def _tensors(m: nn.Module) -> Iterator[torch.Tensor]:
    yield from m.parameters()
    yield from m.buffers()


def model_device(m: nn.Module) -> torch.device | None:
    """The device of the model's parameters and buffers; None when it has none. Mixed placement is an error."""
    devs = {t.device for t in _tensors(m)}
    if not devs:
        return None
    if len(devs) > 1:
        raise NodeError(f"{type(m).__name__} has tensors on several devices ({', '.join(sorted(map(str, devs)))}); "
                        "move it with Model to Device")
    return next(iter(devs))


def model_meta(m: nn.Module) -> dict:
    total = trainable = 0
    for p in m.parameters():
        n = p.numel()
        total += n
        trainable += n if p.requires_grad else 0
    return {"class": type(m).__name__, "training": bool(m.training), "parameters": total,
            "trainable_parameters": trainable, "devices": model_devices(m), "dtypes": model_dtypes(m)}


def model_preview(m: nn.Module) -> dict:
    d = model_meta(m)
    text = (f"{d['class']} {d['parameters']:,} parameters on {', '.join(d['devices']) or 'no device'} "
            f"({'train' if d['training'] else 'eval'} mode)")
    body = repr(m)
    if len(body) > 800:
        body = body[:800] + " ..."
    return {"kind": "text", "text": f"{text}\n{body}"}


MODEL_TYPE = TypeDef(
    MODEL, "PyTorch model", "#c2185b",
    "A torch.nn.Module, passed by reference. It is a live, mutable object: training, placement and "
    "state-loading nodes change it in place and publish the same object.",
    validator=lambda v: isinstance(v, nn.Module), metadata=model_meta, preview=model_preview)


def as_model(v, name: str = "model") -> nn.Module:
    if isinstance(v, nn.Module):
        return v
    raise NodeError(f"{name}: expected a torch.nn.Module, got {type(v).__name__}")


# ----------------------------------------------------------------------------- optimizers
def optimizer_meta(o: torch.optim.Optimizer) -> dict:
    groups = o.param_groups
    return {"class": type(o).__name__, "param_groups": len(groups),
            "parameters": sum(len(g["params"]) for g in groups),
            "lr": [g.get("lr") for g in groups], "state_entries": len(o.state)}


OPTIMIZER_TYPE = TypeDef(
    OPTIMIZER, "PyTorch optimizer", "#6a1b9a",
    "A torch.optim.Optimizer bound to a model's parameters, passed by reference. It owns the optimizer "
    "state (moments, step counts) and changes the parameters in place.",
    validator=lambda v: isinstance(v, torch.optim.Optimizer), metadata=optimizer_meta,
    preview=lambda o: {"kind": "text", "text": f"{type(o).__name__} lr={[g.get('lr') for g in o.param_groups]}"})


def as_optimizer(v, name: str = "optimizer") -> torch.optim.Optimizer:
    if isinstance(v, torch.optim.Optimizer):
        return v
    raise NodeError(f"{name}: expected a torch.optim.Optimizer, got {type(v).__name__}")


def check_optimizer_for(model: nn.Module, opt: torch.optim.Optimizer) -> None:
    ids = {id(p) for p in model.parameters()}
    if not any(id(p) in ids for g in opt.param_groups for p in g["params"]):
        raise NodeError(f"the {type(opt).__name__} optimizer does not hold any parameter of this "
                        f"{type(model).__name__}; create the optimizer from the same model")


# ----------------------------------------------------------------------------- datasets
def dataset_len(ds) -> int | None:
    try:
        return len(ds)
    except TypeError:
        return None


def dataset_meta(ds) -> dict:
    return {"class": type(ds).__name__, "length": dataset_len(ds),
            "iterable": isinstance(ds, torch.utils.data.IterableDataset)}


DATASET_TYPE = TypeDef(
    DATASET, "PyTorch dataset", "#00838f",
    "A torch.utils.data.Dataset (map-style or iterable), passed by reference.",
    validator=lambda v: isinstance(v, Dataset), metadata=dataset_meta,
    preview=lambda d: {"kind": "text", "text": f"{type(d).__name__} length {dataset_len(d)}"})


def loader_meta(dl: DataLoader) -> dict:
    return {"batch_size": dl.batch_size, "num_workers": dl.num_workers, "drop_last": dl.drop_last,
            "pin_memory": bool(dl.pin_memory), "batches": dataset_len(dl),
            "dataset": type(dl.dataset).__name__, "samples": dataset_len(dl.dataset)}


LOADER_TYPE = TypeDef(
    LOADER, "PyTorch data loader", "#0277bd",
    "A torch.utils.data.DataLoader: batching, shuffling and worker configuration for a dataset. It holds no "
    "workers itself; Batch Iterator and Training Step open (and close) the iterators.",
    validator=lambda v: isinstance(v, DataLoader), metadata=loader_meta,
    preview=lambda d: {"kind": "text", "text": f"DataLoader batch {d.batch_size}, {dataset_len(d)} batches"})


def as_dataset(v, name: str = "dataset") -> Dataset:
    if isinstance(v, Dataset):
        return v
    raise NodeError(f"{name}: expected a torch Dataset, got {type(v).__name__}")


def as_loader(v, name: str = "loader") -> DataLoader:
    if isinstance(v, DataLoader):
        return v
    raise NodeError(f"{name}: expected a torch DataLoader, got {type(v).__name__}")


# ----------------------------------------------------------------------------- model state
class ModelState(Mapping):
    """A read-only mapping of parameter and buffer names to tensors (a state_dict)."""

    def __init__(self, tensors: Mapping[str, torch.Tensor], metadata: dict | None = None):
        self._d = dict(tensors)
        self.metadata = dict(metadata or {})

    def __getitem__(self, k):
        return self._d[k]

    def __iter__(self):
        return iter(self._d)

    def __len__(self):
        return len(self._d)

    def describe(self) -> dict:
        tensors = [v for v in self._d.values() if isinstance(v, torch.Tensor)]
        return {"entries": len(self._d), "numel": sum(int(t.numel()) for t in tensors),
                "nbytes": sum(tensor_nbytes(t) for t in tensors),
                "devices": sorted({str(t.device) for t in tensors}),
                "dtypes": sorted({dtype_name(t.dtype) for t in tensors}), **self.metadata}

    def __repr__(self):
        d = self.describe()
        return f"<ModelState {d['entries']} tensors, {d['numel']:,} values on {', '.join(d['devices']) or '-'}>"


def as_state(v, name: str = "state") -> ModelState:
    if isinstance(v, ModelState):
        return v
    if isinstance(v, Mapping):
        bad = [k for k, t in v.items() if not isinstance(k, str) or not isinstance(t, torch.Tensor)]
        if bad:
            raise NodeError(f"{name}: a model state maps names to tensors; {bad[0]!r} is not a tensor entry")
        return ModelState(v)
    raise NodeError(f"{name}: expected a model state (state_dict), got {type(v).__name__}")


def _state_deserialize(d):
    if not isinstance(d, Mapping):
        raise ValueError("model state: expected a mapping")
    tensors = d.get("tensors", {})
    if not all(isinstance(k, str) and isinstance(t, torch.Tensor) for k, t in tensors.items()):
        raise ValueError("model state: every entry must be a tensor")
    return ModelState(tensors, d.get("metadata") or {})


STATE_TYPE = TypeDef(
    STATE, "PyTorch model state", "#ad1457",
    "A model's state_dict: parameter and buffer names mapped to tensors. Independent of the architecture "
    "object; load it into a model built separately.",
    validator=lambda v: isinstance(v, ModelState), metadata=lambda s: s.describe(),
    preview=lambda s: {"kind": "text", "text": repr(s)},
    serialize=lambda s: {"tensors": dict(s), "metadata": s.metadata}, deserialize=_state_deserialize)


# ----------------------------------------------------------------------------- metrics
@dataclass(frozen=True)
class TrainingMetrics:
    step: int = 0
    epoch: int = 0
    loss: float | None = None
    mean_loss: float | None = None
    min_loss: float | None = None
    initial_loss: float | None = None
    grad_norm: float | None = None
    lr: float | None = None
    samples: int = 0
    samples_per_second: float | None = None
    steps_per_second: float | None = None
    elapsed: float = 0.0
    skipped: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


_METRIC_FIELDS = {f.name for f in fields(TrainingMetrics)}


def _metrics_deserialize(d):
    if not isinstance(d, Mapping) or not set(d) <= _METRIC_FIELDS:
        raise ValueError("training metrics: unknown fields")
    return TrainingMetrics(**d)


def _fmt(v):
    return "-" if v is None else (f"{v:.6g}" if isinstance(v, float) else str(v))


METRICS_TYPE = TypeDef(
    METRICS, "Training metrics", "#558b2f",
    "Step, epoch, latest and running mean loss, gradient norm, learning rate, samples and throughput.",
    validator=lambda v: isinstance(v, TrainingMetrics), metadata=lambda m: m.to_dict(),
    preview=lambda m: {"kind": "text", "text": f"step {m.step} epoch {m.epoch} loss {_fmt(m.loss)} "
                                               f"mean {_fmt(m.mean_loss)} lr {_fmt(m.lr)}"},
    serialize=lambda m: m.to_dict(), deserialize=_metrics_deserialize)

ALL_TYPES = (TENSOR_TYPE, MODEL_TYPE, OPTIMIZER_TYPE, DATASET_TYPE, LOADER_TYPE, STATE_TYPE, METRICS_TYPE)


# ----------------------------------------------------------------------------- update locks
class _Lock:
    __slots__ = ("lock", "holder")

    def __init__(self):
        self.lock = threading.RLock()
        self.holder: str | None = None


_locks: "weakref.WeakKeyDictionary[Any, _Lock]" = weakref.WeakKeyDictionary()
_locks_guard = threading.Lock()


def _lock_for(obj) -> _Lock:
    with _locks_guard:
        entry = _locks.get(obj)
        if entry is None:
            entry = _locks[obj] = _Lock()
        return entry


def holder_of(obj) -> str | None:
    with _locks_guard:
        entry = _locks.get(obj)
    return entry.holder if entry is not None else None


@contextmanager
def exclusive(objs, holder: str, when_busy: str = "error", timeout: float | None = None):
    """Hold the update lock of every object (models, optimizers) for one update.

    Locks are keyed by object identity and taken in a fixed order, so two nodes updating the same
    model and optimizer never interleave or deadlock. ``when_busy = "error"`` fails at once when
    another node holds a lock; ``"wait"`` queues for up to ``timeout`` seconds (None: no limit)."""
    taken: list[tuple[_Lock, str | None]] = []
    try:
        for obj in sorted({id(o): o for o in objs if o is not None}.values(), key=id):
            entry = _lock_for(obj)
            if when_busy == "error":
                ok = entry.lock.acquire(blocking=False)
            else:
                ok = entry.lock.acquire(timeout=-1 if timeout is None else timeout)
            if not ok:
                who = entry.holder or "another node"
                what = type(obj).__name__
                if when_busy == "error":
                    raise NodeError(f"the {what} is being updated by '{who}'; overlapping updates of one model "
                                    "are refused (set when_busy = wait to queue)")
                raise NodeError(f"the {what} stayed busy in '{who}' for more than {timeout} s")
            taken.append((entry, entry.holder))
            entry.holder = holder
        yield
    finally:
        for entry, previous in reversed(taken):
            entry.holder = previous
            entry.lock.release()


WHEN_BUSY = Parameter("choice", default="error", choices=("error", "wait"),
                      description="another node is updating the same model or optimizer: error fails at once, "
                                  "wait queues until it finishes")
BUSY_TIMEOUT = Parameter("float", default=60.0, minimum=0.0, unit="s", description="wait at most this long")


# ----------------------------------------------------------------------------- numbers and paths
def scalar(t) -> float | None:
    """A Python float for a one-element tensor or a number (reads the value: synchronizes a device)."""
    if isinstance(t, torch.Tensor):
        return float(t.detach().reshape(()).item()) if t.numel() == 1 else None
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        return float(t)
    return None


def base_directory(ctx) -> Path:
    base = ((getattr(ctx, "settings", None) or {}).get("files") or {}).get("base_directory") if ctx else None
    return Path(os.path.expanduser(base)).resolve() if base else Path.cwd()


def resolve_path(value, ctx, what: str = "path") -> Path:
    """``~`` expands; relative paths use settings.files.base_directory (like the files extension)."""
    if isinstance(value, FileRef):
        value = value.path
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise NodeError(f"{what} is empty")
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else base_directory(ctx) / p


def path_input() -> Input:
    return Input("core.string", optional=True, description="overrides the path parameter")


def device_input() -> Input:
    return Input("core.string", optional=True, description="device string (from Device Selector); overrides the parameter")


def json_safe(v):
    if isinstance(v, Mapping):
        return {str(k): json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [json_safe(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if v is None or isinstance(v, bool):
        return v
    for t in (int, float, str):  # plain builtins: subclasses such as TorchVersion cannot be loaded safely
        if isinstance(v, t):
            return t(v)
    if isinstance(v, torch.Tensor) and v.numel() == 1:
        return scalar(v)
    return str(v)
