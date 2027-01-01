"""Datasets, data loaders and explicit, event-driven batch iteration."""
from __future__ import annotations

from collections.abc import Mapping

import torch
from torch.utils.data import DataLoader, Subset, TensorDataset

from quanta.sdk import EventInput, EventOutput, Input, Node, NodeError, Output, Parameter, Resource

from . import backends
from .common import (CAT, DATASET, DTYPES, FLOAT_DTYPES, LOADER, TENSOR, as_dataset, as_loader, as_tensor,
                     dataset_len, dtype_name, dtype_param, json_safe, loader_meta, tensor_meta)

DCAT = f"{CAT}/Data"


class SyntheticRegression(Node):
    """A synthetic linear regression problem for tests and examples: ``inputs`` (samples x
    features) drawn from a standard normal, ``targets = inputs @ weights + bias + noise``. Drawn
    from a seeded CPU generator, so a seed gives the same data everywhere."""
    identifier = "quanta.torch.synthetic_regression"
    display_name = "Synthetic Regression Data"
    category = DCAT
    outputs = {"inputs": Output(TENSOR), "targets": Output(TENSOR), "weights": Output(TENSOR),
               "bias": Output(TENSOR)}
    parameters = {"samples": Parameter("int", default=256, minimum=1, maximum=10_000_000),
                  "features": Parameter("int", default=4, minimum=1, maximum=100_000),
                  "outputs": Parameter("int", default=1, minimum=1, maximum=100_000),
                  "noise": Parameter("float", default=0.05, minimum=0.0),
                  "seed": Parameter("int", default=0, minimum=0),
                  "dtype": dtype_param("float32", auto=False, choices=FLOAT_DTYPES)}

    def process(self, inputs, ctx):
        p = self.parameters
        g = torch.Generator().manual_seed(p["seed"])
        x = torch.randn(p["samples"], p["features"], generator=g, dtype=torch.float64)
        w = torch.randn(p["features"], p["outputs"], generator=g, dtype=torch.float64)
        b = torch.randn(p["outputs"], generator=g, dtype=torch.float64)
        y = x @ w + b + p["noise"] * torch.randn(p["samples"], p["outputs"], generator=g, dtype=torch.float64)
        dt = DTYPES[p["dtype"]]
        return {"inputs": x.to(dt), "targets": y.to(dt), "weights": w.to(dt), "bias": b.to(dt)}


class TensorDatasetNode(Node):
    """A dataset of rows: sample ``i`` is ``(inputs[i], targets[i])`` (or ``(inputs[i],)``).
    Holds references to the tensors, no copy. Tensors on an accelerator work with num_workers = 0 only."""
    identifier = "quanta.torch.tensor_dataset"
    display_name = "Tensor Dataset"
    category = DCAT
    inputs = {"inputs": Input(TENSOR), "targets": Input(TENSOR, optional=True)}
    outputs = {"dataset": Output(DATASET), "length": Output("core.int")}
    run_in_thread = False

    def process(self, inputs, ctx):
        ts = [as_tensor(inputs["inputs"], "inputs")]
        if inputs.get("targets") is not None:
            ts.append(as_tensor(inputs["targets"], "targets"))
        if any(t.ndim == 0 for t in ts):
            raise NodeError("dataset tensors need a first (sample) dimension")
        if len({t.shape[0] for t in ts}) > 1:
            raise NodeError(f"inputs have {ts[0].shape[0]} rows but targets have {ts[1].shape[0]}")
        return {"dataset": TensorDataset(*ts), "length": int(ts[0].shape[0])}


class DataLoaderNode(Node):
    """Batching for a dataset. ``shuffle`` draws a new order each epoch from a generator seeded
    with ``seed`` (same seed, same orders); without shuffle batches follow the dataset order.
    ``pin_memory`` speeds host-to-accelerator copies and only takes effect when an accelerator
    backend supports it (``info.pin_memory_effective`` reports it). ``num_workers > 0`` loads in
    subprocesses; the dataset must then be picklable. The loader opens no workers itself."""
    identifier = "quanta.torch.dataloader"
    display_name = "DataLoader"
    category = DCAT
    inputs = {"dataset": Input(DATASET)}
    outputs = {"loader": Output(LOADER), "batches": Output("core.int"), "info": Output("core.dict")}
    parameters = {"batch_size": Parameter("int", default=32, minimum=1),
                  "shuffle": Parameter("bool", default=False),
                  "seed": Parameter("int", default=0, minimum=0,
                                    description="shuffling and worker seeds; empty: different each run"),
                  "drop_last": Parameter("bool", default=False, description="drop a final, smaller batch"),
                  "num_workers": Parameter("int", default=0, minimum=0, maximum=64),
                  "pin_memory": Parameter("choice", default="off", choices=("off", "auto", "on"),
                                          description="auto: when supported; on: request it (reported when ineffective)"),
                  "persistent_workers": Parameter("bool", default=False),
                  "prefetch_factor": Parameter("int", default=2, minimum=1, description="batches per worker, workers > 0")}
    run_in_thread = False

    def process(self, inputs, ctx):
        p = self.parameters
        ds = as_dataset(inputs["dataset"])
        iterable = isinstance(ds, torch.utils.data.IterableDataset)
        if iterable and p["shuffle"]:
            raise NodeError("an iterable dataset cannot be shuffled by the loader")
        pin_ok = any(b.pin_memory_supported() for b in backends.REGISTRY.available() if b.name != "cpu")
        pin = p["pin_memory"] != "off" and pin_ok
        if p["pin_memory"] == "on" and not pin_ok and ctx is not None:
            ctx.log("pin_memory requested but no available backend supports pinned memory; it has no effect",
                    "warning")
        g = torch.Generator()
        seed = p["seed"]
        g.manual_seed(seed) if seed is not None else g.seed()
        workers = p["num_workers"]
        kw = {}
        if workers > 0:
            kw.update(persistent_workers=p["persistent_workers"], prefetch_factor=p["prefetch_factor"])
        try:
            dl = DataLoader(ds, batch_size=p["batch_size"], shuffle=p["shuffle"], drop_last=p["drop_last"],
                            num_workers=workers, pin_memory=pin, generator=g, **kw)
        except (ValueError, TypeError) as exc:
            raise NodeError(f"DataLoader: {exc}") from None
        info = {**loader_meta(dl), "shuffle": p["shuffle"], "seed": seed, "pin_memory_requested": p["pin_memory"],
                "pin_memory_effective": pin}
        out = {"loader": dl, "info": json_safe(info)}
        if dataset_len(dl) is not None:
            out["batches"] = len(dl)
        return out


class DatasetLength(Node):
    """Number of samples of a map-style dataset."""
    identifier = "quanta.torch.dataset_length"
    display_name = "Dataset Length"
    category = DCAT
    inputs = {"dataset": Input(DATASET)}
    outputs = {"length": Output("core.int")}
    run_in_thread = False

    def process(self, inputs, ctx):
        n = dataset_len(as_dataset(inputs["dataset"]))
        if n is None:
            raise NodeError("this dataset has no length (an iterable dataset)")
        return {"length": n}


class DatasetSubset(Node):
    """A view of some samples of a dataset, by explicit ``indices`` or by the range
    ``start:stop:step``. No data is copied."""
    identifier = "quanta.torch.dataset_subset"
    display_name = "Dataset Subset"
    category = DCAT
    inputs = {"dataset": Input(DATASET), "indices": Input("core.list", optional=True)}
    outputs = {"dataset": Output(DATASET), "length": Output("core.int")}
    parameters = {"indices": Parameter("json", default=None, description="a list of sample indices; overrides the range"),
                  "start": Parameter("int", default=0), "stop": Parameter("int", default=None),
                  "step": Parameter("int", default=1, minimum=1)}
    run_in_thread = False

    def process(self, inputs, ctx):
        ds = as_dataset(inputs["dataset"])
        n = dataset_len(ds)
        if n is None:
            raise NodeError("an iterable dataset cannot be subset by index")
        idx = inputs.get("indices", self.parameters["indices"])
        if idx not in (None, []):
            if not isinstance(idx, (list, tuple)) or not all(isinstance(i, int) and not isinstance(i, bool) for i in idx):
                raise NodeError("indices: expected a list of integers")
            bad = [i for i in idx if not -n <= i < n]
            if bad:
                raise NodeError(f"index {bad[0]} is out of range for {n} samples")
            indices = [i % n for i in idx]
        else:
            p = self.parameters
            indices = list(range(n))[p["start"]:p["stop"]:p["step"]]
        return {"dataset": Subset(ds, indices), "length": len(indices)}


def _describe(v, depth=0):
    if isinstance(v, torch.Tensor):
        m = tensor_meta(v)
        return {"tensor": m["shape"], "dtype": m["dtype"], "device": m["device"]}
    if depth > 3:
        return type(v).__name__
    if isinstance(v, Mapping):
        return {str(k): _describe(x, depth + 1) for k, x in list(v.items())[:32]}
    if isinstance(v, (list, tuple)):
        return [_describe(x, depth + 1) for x in v[:32]]
    if isinstance(v, (int, float, bool, str)) or v is None:
        return type(v).__name__
    return type(v).__name__


class DatasetInformation(Node):
    """Class, length and the structure of the first sample (shapes, dtypes and devices)."""
    identifier = "quanta.torch.dataset_info"
    display_name = "Dataset Information"
    category = DCAT
    inputs = {"dataset": Input(DATASET)}
    outputs = {"info": Output("core.dict")}

    def process(self, inputs, ctx):
        ds = as_dataset(inputs["dataset"])
        n = dataset_len(ds)
        info = {"class": type(ds).__name__, "length": n,
                "iterable": isinstance(ds, torch.utils.data.IterableDataset)}
        if n:
            try:
                info["sample"] = _describe(ds[0])
            except Exception as exc:
                info["sample_error"] = str(exc)[:300]
        return {"info": json_safe(info)}


# ----------------------------------------------------------------------------- iteration
class BatchCursor(Resource):
    """A live iterator over a DataLoader. Closing it shuts down loader worker processes."""
    kind = "torch-batch-iterator"

    def __init__(self, loader: DataLoader, label: str):
        super().__init__(label)
        self.loader = loader
        self.iterator = iter(loader)

    def restart(self) -> None:
        self.check()
        self._shutdown()
        self.iterator = iter(self.loader)

    def _shutdown(self) -> None:
        it, self.iterator = self.iterator, None
        stop = getattr(it, "_shutdown_workers", None)  # multiprocess iterators own worker processes
        if stop is not None:
            stop()

    def _release(self) -> None:
        self._shutdown()

    def info(self) -> dict:
        return {"num_workers": self.loader.num_workers}


def split_batch(b) -> dict:
    """Standard outputs of a collated batch: list/tuple -> inputs, targets; tensor -> inputs; mapping -> fields."""
    out: dict = {}
    if isinstance(b, torch.Tensor):
        out.update(batch=[b], inputs=b)
    elif isinstance(b, (list, tuple)):
        out["batch"] = list(b)
        if b and isinstance(b[0], torch.Tensor):
            out["inputs"] = b[0]
        if len(b) > 1 and isinstance(b[1], torch.Tensor):
            out["targets"] = b[1]
    elif isinstance(b, Mapping):
        out["fields"] = dict(b)
    else:
        raise NodeError(f"unsupported batch type {type(b).__name__}")
    first = out.get("inputs")
    if first is not None and first.ndim > 0:
        out["size"] = int(first.shape[0])
    return out


class BatchIterator(Node):
    """Explicit iteration over a DataLoader: every ``@exec`` event publishes the next batch and
    fires ``ready``. At the end of an epoch it fires ``epoch_end`` (payload: the finished epoch)
    and continues with the next epoch in the same activation; after ``epochs`` epochs it fires
    ``end`` and publishes nothing more until ``reset``. ``continuous`` never ends. The iterator
    (and its worker processes) is closed when the run ends or is cancelled."""
    identifier = "quanta.torch.batch_iterator"
    display_name = "Batch Iterator"
    category = DCAT
    inputs = {"loader": Input(LOADER)}
    outputs = {"batch": Output("core.list", description="the collated batch, e.g. [inputs, targets]"),
               "inputs": Output(TENSOR, description="first element of the batch"),
               "targets": Output(TENSOR, description="second element of the batch"),
               "fields": Output("core.dict", description="for datasets whose samples are dicts"),
               "size": Output("core.int"), "index": Output("core.int", description="batch index within the epoch"),
               "epoch": Output("core.int", description="epoch of this batch, from 0"),
               "step": Output("core.int", description="batches published since the start or reset")}
    event_inputs = {"reset": EventInput("start again from epoch 0")}
    event_outputs = {"ready": EventOutput("a batch was published"),
                     "epoch_end": EventOutput("payload: the epoch that finished"),
                     "end": EventOutput("all epochs done; payload: number of epochs")}
    parameters = {"epochs": Parameter("int", default=1, minimum=1, description="passes over the data before end"),
                  "continuous": Parameter("bool", default=False, description="start a new epoch forever; never end")}
    stateful = True

    def setup(self, ctx):
        self._cursor: BatchCursor | None = None

    def reset(self):
        self._cursor = getattr(self, "_cursor", None)
        self._loader = None
        self._epoch = self._index = self._step = 0
        self._ended = False

    def _close(self) -> None:
        if self._cursor is not None:
            self._cursor.close("iterator finished")
            self._cursor = None

    def process(self, inputs, ctx):
        loader = as_loader(inputs["loader"])
        if ctx is not None and ctx.event is not None and ctx.event.port == "reset":
            self._close()
            self.reset()
            return None
        if loader is not self._loader:  # a new loader starts over
            self._close()
            self._loader, self._epoch, self._index, self._ended = loader, 0, 0, False
        if self._ended:
            if ctx is not None:
                ctx.count("after_end")
            return None
        if self._cursor is None:
            self._cursor = BatchCursor(loader, f"batches of {type(loader.dataset).__name__}")
            if ctx is not None:
                ctx.own(self._cursor)
        restarts = 0
        while True:
            try:
                batch = next(self._cursor.iterator)
                break
            except StopIteration:
                if self._index == 0 and restarts:
                    raise NodeError("the loader produced no batches (dataset smaller than batch_size with drop_last?)")
                finished = self._epoch
                if ctx is not None:
                    ctx.fire("epoch_end", finished)
                self._epoch, self._index = self._epoch + 1, 0
                if not self.parameters["continuous"] and self._epoch >= self.parameters["epochs"]:
                    self._ended = True
                    self._close()
                    if ctx is not None:
                        ctx.fire("end", self._epoch)
                    return {"epoch": finished}
                self._cursor.restart()
                restarts += 1
        out = split_batch(batch)
        out.update(index=self._index, epoch=self._epoch, step=self._step)
        self._index += 1
        self._step += 1
        if ctx is not None:
            ctx.fire("ready", self._step)
        return out

    def teardown(self, ctx):
        self._close()


NODES = [SyntheticRegression, TensorDatasetNode, DataLoaderNode, DatasetLength, DatasetSubset,
         DatasetInformation, BatchIterator]
