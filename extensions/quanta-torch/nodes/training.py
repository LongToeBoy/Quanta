"""Generic training primitives: optimizers, losses, backward, gradient clipping, metrics and a
model-, task- and dataset-agnostic Training Step.

Gradient lifecycle: Backward (or Training Step) accumulates into ``param.grad``; Optimizer Zero
Grad clears it; Optimizer Step reads it and updates the parameters in place. Models and
optimizers are shared live objects: updates take the per-object update lock (``exclusive``)."""
from __future__ import annotations

import math
import threading
import time
from collections import deque

import torch
from torch import nn
from torch.nn import functional as F

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import (BUSY_TIMEOUT, CAT, LOADER, METRICS, MODEL, OPTIMIZER, TENSOR, WHEN_BUSY, TrainingMetrics,
                     as_loader, as_model, as_optimizer, as_tensor, check_optimizer_for, exclusive, json_safe,
                     model_device, same_device, scalar)
from .data import split_batch
from .models import autocast_context

OCAT = f"{CAT}/Optimizer"
LCAT = f"{CAT}/Loss"
TCAT = f"{CAT}/Training"


def _holder(ctx, default: str) -> str:
    return getattr(ctx, "node_id", None) or default


# ----------------------------------------------------------------------------- optimizers
class _OptimizerNode(Node):
    category = OCAT
    inputs = {"model": Input(MODEL)}
    outputs = {"optimizer": Output(OPTIMIZER)}

    def params(self, m: nn.Module) -> list[nn.Parameter]:
        ps = [p for p in m.parameters() if p.requires_grad]
        if not ps:
            raise NodeError(f"{type(m).__name__} has no trainable parameters")
        return ps

    def make(self, params, p):
        raise NotImplementedError

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        model_device(m)  # mixed placement fails here, not at the first step
        try:
            return {"optimizer": self.make(self.params(m), self.parameters)}
        except ValueError as exc:
            raise NodeError(str(exc)) from None


_ADAM = {"lr": Parameter("float", default=1e-3, minimum=0.0),
         "beta1": Parameter("float", default=0.9, minimum=0.0, maximum=0.999999),
         "beta2": Parameter("float", default=0.999, minimum=0.0, maximum=0.999999),
         "eps": Parameter("float", default=1e-8, minimum=0.0),
         "amsgrad": Parameter("bool", default=False)}


class Adam(_OptimizerNode):
    """Adam over the model's trainable parameters. Create it after Model to Device."""
    identifier = "quanta.torch.adam"
    display_name = "Adam"
    parameters = {**_ADAM, "weight_decay": Parameter("float", default=0.0, minimum=0.0,
                                                     description="L2 penalty added to the gradient")}

    def make(self, params, p):
        return torch.optim.Adam(params, lr=p["lr"], betas=(p["beta1"], p["beta2"]), eps=p["eps"],
                                weight_decay=p["weight_decay"], amsgrad=p["amsgrad"])


class AdamW(_OptimizerNode):
    """AdamW (decoupled weight decay) over the model's trainable parameters."""
    identifier = "quanta.torch.adamw"
    display_name = "AdamW"
    parameters = {**_ADAM, "weight_decay": Parameter("float", default=0.01, minimum=0.0)}

    def make(self, params, p):
        return torch.optim.AdamW(params, lr=p["lr"], betas=(p["beta1"], p["beta2"]), eps=p["eps"],
                                 weight_decay=p["weight_decay"], amsgrad=p["amsgrad"])


class SGD(_OptimizerNode):
    """Stochastic gradient descent with optional momentum and Nesterov momentum."""
    identifier = "quanta.torch.sgd"
    display_name = "SGD"
    parameters = {"lr": Parameter("float", default=1e-2, minimum=0.0),
                  "momentum": Parameter("float", default=0.0, minimum=0.0),
                  "dampening": Parameter("float", default=0.0, minimum=0.0),
                  "weight_decay": Parameter("float", default=0.0, minimum=0.0),
                  "nesterov": Parameter("bool", default=False)}

    def make(self, params, p):
        return torch.optim.SGD(params, lr=p["lr"], momentum=p["momentum"], dampening=p["dampening"],
                               weight_decay=p["weight_decay"], nesterov=p["nesterov"])


def _opt_params(opt: torch.optim.Optimizer) -> list[torch.Tensor]:
    return [p for g in opt.param_groups for p in g["params"]]


class OptimizerZeroGrad(Node):
    """Clears the gradients of the optimizer's parameters (``set_to_none`` frees them)."""
    identifier = "quanta.torch.zero_grad"
    display_name = "Optimizer Zero Grad"
    category = OCAT
    inputs = {"optimizer": Input(OPTIMIZER)}
    outputs = {"optimizer": Output(OPTIMIZER)}
    parameters = {"set_to_none": Parameter("bool", default=True), "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        opt = as_optimizer(inputs["optimizer"])
        p = self.parameters
        with exclusive([opt], _holder(ctx, "zero_grad"), p["when_busy"], p["timeout"]):
            opt.zero_grad(set_to_none=p["set_to_none"])
        return {"optimizer": opt}


class OptimizerStep(Node):
    """Updates the parameters from their gradients (``optimizer.step()``), in place."""
    identifier = "quanta.torch.optimizer_step"
    display_name = "Optimizer Step"
    category = OCAT
    inputs = {"optimizer": Input(OPTIMIZER)}
    outputs = {"optimizer": Output(OPTIMIZER), "lr": Output("core.float")}
    parameters = {"require_grads": Parameter("bool", default=True, description="fail when no parameter has a gradient"),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        opt = as_optimizer(inputs["optimizer"])
        p = self.parameters
        if p["require_grads"] and all(t.grad is None for t in _opt_params(opt)):
            raise NodeError("no parameter has a gradient: run Backward before Optimizer Step")
        with exclusive([opt], _holder(ctx, "optimizer_step"), p["when_busy"], p["timeout"]):
            opt.step()
        return {"optimizer": opt, "lr": float(opt.param_groups[0]["lr"])}


class Backward(Node):
    """Backpropagates a scalar loss (``loss.backward()``): gradients accumulate into every
    parameter that contributed. Fails clearly when the loss has no graph (computed under no_grad
    or inference_mode, or from detached tensors)."""
    identifier = "quanta.torch.backward"
    display_name = "Backward"
    category = OCAT
    inputs = {"loss": Input(TENSOR)}
    outputs = {"value": Output("core.float")}
    parameters = {"retain_graph": Parameter("bool", default=False,
                                            description="keep the graph for another backward pass")}

    def process(self, inputs, ctx):
        loss = as_tensor(inputs["loss"], "loss")
        if loss.numel() != 1:
            raise NodeError(f"loss has {loss.numel()} elements; reduce it to a scalar (reduction = mean or sum)")
        if not loss.requires_grad:
            raise NodeError("loss does not require gradients: it was computed under no_grad or inference_mode, "
                            "or only from tensors without requires_grad")
        try:
            loss.backward(retain_graph=self.parameters["retain_graph"])
        except RuntimeError as exc:
            raise NodeError(f"backward failed: {str(exc).splitlines()[0]}") from None
        return {"value": scalar(loss)}


class GradientClipping(Node):
    """Scales gradients so their total norm is at most ``max_norm`` (``clip_grad_norm_``), or
    clamps each gradient element to ``[-max_norm, max_norm]`` with ``mode = value``. Publishes the
    total norm before clipping."""
    identifier = "quanta.torch.clip_gradients"
    display_name = "Gradient Clipping"
    category = OCAT
    inputs = {"model": Input(MODEL)}
    outputs = {"model": Output(MODEL), "grad_norm": Output("core.float")}
    parameters = {"mode": Parameter("choice", default="norm", choices=("norm", "value")),
                  "max_norm": Parameter("float", default=1.0, minimum=0.0),
                  "norm_type": Parameter("float", default=2.0, minimum=0.0),
                  "error_if_nonfinite": Parameter("bool", default=False),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        p = self.parameters
        params = [t for t in m.parameters() if t.grad is not None]
        with exclusive([m], _holder(ctx, "clip"), p["when_busy"], p["timeout"]):
            try:
                norm = torch.nn.utils.clip_grad_norm_(params, max_norm=math.inf if p["mode"] == "value" else p["max_norm"],
                                                      norm_type=p["norm_type"],
                                                      error_if_nonfinite=p["error_if_nonfinite"])
            except RuntimeError as exc:
                raise NodeError(str(exc).splitlines()[0]) from None
            if p["mode"] == "value":
                torch.nn.utils.clip_grad_value_(params, p["max_norm"])
        return {"model": m, "grad_norm": float(norm.item()) if params else 0.0}


# ----------------------------------------------------------------------------- losses
REDUCTION = Parameter("choice", default="mean", choices=("mean", "sum", "none"))


def _check_pair(pred: torch.Tensor, target: torch.Tensor, same_shape: bool = True) -> None:
    same_device("prediction", pred, "target", target)
    if same_shape and pred.shape != target.shape:
        raise NodeError(f"prediction has shape {tuple(pred.shape)} but target has {tuple(target.shape)}; "
                        "reshape one (broadcasting a loss silently averages the wrong pairs)")


def pinball(pred: torch.Tensor, target: torch.Tensor, quantiles: list[float], reduction: str = "mean") -> torch.Tensor:
    q = torch.as_tensor(quantiles, dtype=pred.dtype, device=pred.device)
    if len(quantiles) == 1:
        if pred.shape != target.shape:
            raise NodeError(f"prediction has shape {tuple(pred.shape)} but target has {tuple(target.shape)}")
        err = target - pred
        loss = torch.maximum(q * err, (q - 1) * err)
    else:
        k = len(quantiles)
        if pred.ndim == 0 or pred.shape[-1] != k:
            raise NodeError(f"prediction needs a last dimension of {k} (one per quantile); got {tuple(pred.shape)}")
        if target.shape == pred.shape[:-1]:
            target = target.unsqueeze(-1)
        elif target.shape != pred.shape[:-1] + (1,):
            raise NodeError(f"target shape {tuple(target.shape)} does not match prediction {tuple(pred.shape)} "
                            f"without its quantile dimension")
        err = target - pred
        loss = torch.maximum(q * err, (q - 1) * err)
    if reduction == "mean":
        return loss.mean()
    if reduction == "sum":
        return loss.sum()
    return loss


def _parse_quantiles(v) -> list[float]:
    qs = [v] if isinstance(v, (int, float)) and not isinstance(v, bool) else v
    if not isinstance(qs, list) or not qs or not all(isinstance(q, (int, float)) and not isinstance(q, bool)
                                                     and 0.0 < q < 1.0 for q in qs):
        raise NodeError("quantiles: expected a number or a list of numbers strictly between 0 and 1")
    return [float(q) for q in qs]


def loss_function(name: str, p: dict):
    """(prediction, target) -> loss tensor for a loss name; shared by the loss nodes and Training Step."""
    reduction = p.get("reduction", "mean")
    if name == "mse":
        return lambda a, b: (_check_pair(a, b), F.mse_loss(a, b, reduction=reduction))[1]
    if name == "mae":
        return lambda a, b: (_check_pair(a, b), F.l1_loss(a, b, reduction=reduction))[1]
    if name == "cross_entropy":
        return lambda a, b: (_check_pair(a, b, same_shape=False),
                             F.cross_entropy(a, b, reduction=reduction, label_smoothing=p.get("label_smoothing", 0.0)))[1]
    if name in ("bce", "bce_with_logits"):
        fn = F.binary_cross_entropy_with_logits if name == "bce_with_logits" else F.binary_cross_entropy
        return lambda a, b: (_check_pair(a, b), fn(a, b.to(a.dtype), reduction=reduction))[1]
    if name == "quantile":
        qs = _parse_quantiles(p.get("quantiles", 0.5))
        return lambda a, b: (same_device("prediction", a, "target", b), pinball(a, b, qs, reduction))[1]
    raise NodeError(f"unknown loss {name!r}")


class _LossNode(Node):
    category = LCAT
    inputs = {"prediction": Input(TENSOR), "target": Input(TENSOR)}
    outputs = {"loss": Output(TENSOR), "value": Output("core.float", description="the loss as a number, when scalar")}
    parameters = {"reduction": REDUCTION}
    loss = ""

    def loss_name(self) -> str:
        return self.loss

    def process(self, inputs, ctx):
        pred, target = as_tensor(inputs["prediction"], "prediction"), as_tensor(inputs["target"], "target")
        try:
            loss = loss_function(self.loss_name(), self.parameters)(pred, target)
        except (RuntimeError, ValueError) as exc:
            raise NodeError(f"{self.display_name}: {str(exc).splitlines()[0]}") from None
        out = {"loss": loss}
        v = scalar(loss)
        if v is not None:
            out["value"] = v
        return out


class MSELoss(_LossNode):
    """Mean squared error between prediction and target (same shapes)."""
    identifier = "quanta.torch.mse_loss"
    display_name = "MSE Loss"
    loss = "mse"


class MAELoss(_LossNode):
    """Mean absolute error (L1) between prediction and target (same shapes)."""
    identifier = "quanta.torch.mae_loss"
    display_name = "MAE Loss"
    loss = "mae"


class CrossEntropyLoss(_LossNode):
    """Cross entropy of class logits (N, C, ...) against class indices (N, ...) or class probabilities."""
    identifier = "quanta.torch.cross_entropy_loss"
    display_name = "Cross Entropy Loss"
    loss = "cross_entropy"
    parameters = {"reduction": REDUCTION, "label_smoothing": Parameter("float", default=0.0, minimum=0.0, maximum=1.0)}


class BCELoss(_LossNode):
    """Binary cross entropy against targets in [0, 1]. ``with_logits`` (default) takes raw scores
    and applies the sigmoid internally, which is numerically stable; without it the prediction
    must already be a probability."""
    identifier = "quanta.torch.bce_loss"
    display_name = "Binary Cross Entropy Loss"
    parameters = {"reduction": REDUCTION, "with_logits": Parameter("bool", default=True)}

    def loss_name(self) -> str:
        return "bce_with_logits" if self.parameters["with_logits"] else "bce"


class QuantileLoss(_LossNode):
    """Pinball (quantile) loss: ``max(q * e, (q - 1) * e)`` with ``e = target - prediction``. With
    several ``quantiles`` the prediction has one last-dimension entry per quantile."""
    identifier = "quanta.torch.quantile_loss"
    display_name = "Quantile (Pinball) Loss"
    loss = "quantile"
    parameters = {"reduction": REDUCTION,
                  "quantiles": Parameter("json", default=[0.5], description="a number or list of numbers in (0, 1)")}


# ----------------------------------------------------------------------------- metrics
class _Tracker:
    """Running training statistics: step, mean over a window (0 = all), min, first loss, throughput."""

    def __init__(self, window: int = 0):
        self.window = window
        self.recent: deque = deque(maxlen=window or None)
        self.total = 0.0
        self.count = 0
        self.step = 0
        self.samples = 0
        self.elapsed = 0.0
        self.min = None
        self.first = None
        self.last = None
        self.skipped = 0

    def add(self, loss: float | None, samples: int, seconds: float) -> None:
        self.step += 1
        self.samples += samples
        self.elapsed += seconds
        if loss is None:
            return
        self.last = loss
        if math.isfinite(loss):
            self.first = loss if self.first is None else self.first
            self.min = loss if self.min is None else min(self.min, loss)
            self.total += loss
            self.count += 1
            self.recent.append(loss)

    def mean(self) -> float | None:
        if self.window:
            return sum(self.recent) / len(self.recent) if self.recent else None
        return self.total / self.count if self.count else None

    def snapshot(self, epoch: int, grad_norm: float | None, lr: float | None) -> TrainingMetrics:
        e = self.elapsed
        return TrainingMetrics(step=self.step, epoch=epoch, loss=self.last, mean_loss=self.mean(), min_loss=self.min,
                               initial_loss=self.first, grad_norm=grad_norm, lr=lr, samples=self.samples,
                               samples_per_second=self.samples / e if e > 0 else None,
                               steps_per_second=self.step / e if e > 0 else None, elapsed=e, skipped=self.skipped)


def _batch_samples(b) -> int:
    if isinstance(b, torch.Tensor):
        return int(b.shape[0]) if b.ndim else 1
    if isinstance(b, (list, tuple)) and b and isinstance(b[0], torch.Tensor):
        return _batch_samples(b[0])
    return 0


class TrainingMetricsNode(Node):
    """Accumulates training statistics from any loss stream: step count, latest, running mean
    (over ``window`` steps, 0 = all), minimum and first loss, learning rate, gradient norm,
    samples and throughput (samples per wall-clock second between the first and latest update)."""
    identifier = "quanta.torch.training_metrics"
    display_name = "Training Metrics"
    category = TCAT
    inputs = {"loss": Input("core.any", description="a scalar tensor or a number"),
              "batch": Input("core.any", optional=True, description="counts samples"),
              "optimizer": Input(OPTIMIZER, optional=True), "grad_norm": Input("core.float", optional=True),
              "epoch": Input("core.int", optional=True)}
    outputs = {"metrics": Output(METRICS), "loss": Output("core.float"), "mean_loss": Output("core.float"),
               "step": Output("core.int")}
    parameters = {"window": Parameter("int", default=0, minimum=0, description="running-mean window; 0 = all steps")}
    stateful = True
    run_in_thread = False
    auto = "any_new"

    def reset(self):
        self._t = _Tracker(self.parameters["window"])
        self._start = None

    def process(self, inputs, ctx):
        loss = scalar(inputs["loss"])
        if loss is None:
            raise NodeError("loss: expected a number or a one-element tensor")
        now = time.perf_counter()
        start = self._start if self._start is not None else now
        self._start = start
        t = self._t
        t.add(loss, _batch_samples(inputs.get("batch")), 0.0)
        t.elapsed = now - start
        opt = inputs.get("optimizer")
        lr = float(opt.param_groups[0]["lr"]) if isinstance(opt, torch.optim.Optimizer) else None
        m = t.snapshot(int(inputs.get("epoch") or 0), inputs.get("grad_norm"), lr)
        out = {"metrics": m, "loss": loss, "step": m.step}
        if m.mean_loss is not None:
            out["mean_loss"] = m.mean_loss
        return out


class LearningRateInformation(Node):
    """The learning rate of every parameter group (and the first one as a number)."""
    identifier = "quanta.torch.lr_info"
    display_name = "Learning Rate Information"
    category = OCAT
    inputs = {"optimizer": Input(OPTIMIZER)}
    outputs = {"lr": Output("core.float"), "groups": Output("core.list")}
    run_in_thread = False

    def process(self, inputs, ctx):
        opt = as_optimizer(inputs["optimizer"])
        groups = [json_safe({k: v for k, v in g.items() if k != "params"} | {"parameters": len(g["params"])})
                  for g in opt.param_groups]
        return {"lr": float(opt.param_groups[0]["lr"]), "groups": groups}


# ----------------------------------------------------------------------------- training step
LOSSES = ("mse", "mae", "cross_entropy", "bce_with_logits", "bce", "quantile")


class TrainingStep(Node):
    """One generic optimization step: zero_grad, forward, loss, backward, optional gradient
    clipping, optimizer step. Takes a ``batch`` ([inputs, targets], as Batch Iterator publishes
    it) or ``inputs`` and ``targets``; with a ``loader`` connected instead it runs up to
    ``max_steps`` batches (0 = one epoch) in one activation, checking for cancellation between
    steps. ``loss_fn`` (any callable, such as an nn loss module) overrides ``loss``.

    The model and optimizer are locked for the whole update, so two nodes never update them at
    once: ``when_busy = error`` fails, ``wait`` queues. Batches on another device are moved to the
    model's device when ``move_batch`` is on. Without @exec it steps whenever a data input
    receives a new value; until a batch, inputs and targets, or a loader has arrived it does
    nothing (counted as ``no_batch``)."""
    identifier = "quanta.torch.training_step"
    display_name = "Training Step"
    category = TCAT
    inputs = {"model": Input(MODEL), "optimizer": Input(OPTIMIZER),
              "batch": Input("core.any", optional=True, description="[inputs, targets]"),
              "inputs": Input(TENSOR, optional=True), "targets": Input(TENSOR, optional=True),
              "loader": Input(LOADER, optional=True, description="train on several batches per activation"),
              "loss_fn": Input("core.any", optional=True, description="callable(prediction, target) -> loss"),
              "epoch": Input("core.int", optional=True, description="reported in the metrics")}
    outputs = {"model": Output(MODEL), "optimizer": Output(OPTIMIZER), "loss": Output("core.float"),
               "metrics": Output(METRICS), "grad_norm": Output("core.float"), "step": Output("core.int")}
    parameters = {"loss": Parameter("choice", default="mse", choices=LOSSES),
                  "quantiles": Parameter("json", default=[0.5], description="for loss = quantile"),
                  "clip_norm": Parameter("float", default=0.0, minimum=0.0, description="0 = no clipping"),
                  "track_grad_norm": Parameter("bool", default=True, description="compute the gradient norm when not clipping"),
                  "set_to_none": Parameter("bool", default=True, description="zero_grad frees gradients"),
                  "autocast": Parameter("choice", default="off", choices=("off", "bfloat16"),
                                        description="mixed precision where the device supports it (no loss scaling)"),
                  "nonfinite": Parameter("choice", default="error", choices=("error", "skip"),
                                         description="a NaN or infinite loss: fail, or skip the update"),
                  "move_batch": Parameter("bool", default=True, description="copy batches to the model's device"),
                  "max_steps": Parameter("int", default=0, minimum=0, description="with loader: batches per activation; 0 = one epoch"),
                  "window": Parameter("int", default=0, minimum=0, description="running-mean window; 0 = all steps"),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}
    stateful = True
    # The data inputs are alternatives, so all optional: a batch or loader arriving after the
    # model and optimizer must still trigger a step.
    auto = "any_new"

    def reset(self):
        self._t = _Tracker(self.parameters["window"])
        self._epochs = 0
        self._cancel = threading.Event()
        self._checked: tuple[int, int] | None = None

    def cancel(self):
        self._cancel.set()

    def _batches(self, inputs):
        loader = inputs.get("loader")
        if loader is not None:
            it = iter(as_loader(loader))
            limit = self.parameters["max_steps"]
            try:
                i = 0
                while not limit or i < limit:
                    try:
                        b = next(it)
                    except StopIteration:
                        self._epochs += 1
                        return
                    yield b
                    i += 1
            finally:
                stop = getattr(it, "_shutdown_workers", None)  # never leave loader worker processes behind
                if stop is not None:
                    stop()
            return
        b = inputs.get("batch")
        if b is not None:
            yield b
            return
        if inputs.get("inputs") is not None and inputs.get("targets") is not None:
            yield [inputs["inputs"], inputs["targets"]]

    def _split(self, b, dev):
        parts = split_batch(b)
        x, y = parts.get("inputs"), parts.get("targets")
        if x is None or y is None:
            raise NodeError("a batch needs inputs and targets, e.g. [inputs, targets]")
        if dev is not None and (x.device != dev or y.device != dev):
            if not self.parameters["move_batch"]:
                raise NodeError(f"the batch is on {x.device} but the model is on {dev}; set move_batch or move it")
            x, y = x.to(dev, non_blocking=True), y.to(dev, non_blocking=True)
        return x, y, int(x.shape[0]) if x.ndim else 1

    def process(self, inputs, ctx):
        m, opt = as_model(inputs["model"]), as_optimizer(inputs["optimizer"])
        p = self.parameters
        if not any(inputs.get(k) is not None for k in ("batch", "loader")) and \
                (inputs.get("inputs") is None or inputs.get("targets") is None):
            ctx.count("no_batch")  # the data has not arrived yet; the next value triggers the step
            return None
        if self._checked != (id(m), id(opt)):
            check_optimizer_for(m, opt)
            self._checked = (id(m), id(opt))
        fn = inputs.get("loss_fn")
        if fn is not None and not callable(fn):
            raise NodeError(f"loss_fn: expected a callable, got {type(fn).__name__}")
        loss_fn = fn or loss_function(p["loss"], p)
        params = [t for g in opt.param_groups for t in g["params"]]
        dev = model_device(m)
        grad_norm = None
        last = None
        with exclusive([m, opt], _holder(ctx, "training_step"), p["when_busy"], p["timeout"]):
            for b in self._batches(inputs):
                if self._cancel.is_set() or (ctx is not None and ctx.cancelled):
                    if ctx is not None:
                        ctx.count("cancelled_between_steps")
                    break
                started = time.perf_counter()
                x, y, n = self._split(b, dev)
                opt.zero_grad(set_to_none=p["set_to_none"])
                with torch.enable_grad(), autocast_context(dev or x.device, p["autocast"]):
                    try:
                        loss = loss_fn(m(x), y)
                    except RuntimeError as exc:
                        raise NodeError(f"forward or loss failed: {str(exc).splitlines()[0]}") from None
                if not isinstance(loss, torch.Tensor) or loss.numel() != 1:
                    raise NodeError("the loss must be a scalar tensor (reduction mean or sum)")
                value = float(loss.detach().item())
                if not math.isfinite(value):
                    if p["nonfinite"] == "error":
                        raise NodeError(f"the loss is {value} at step {self._t.step + 1}; lower the learning rate, "
                                        "clip gradients or check the data (nonfinite = skip ignores such steps)")
                    self._t.skipped += 1
                    self._t.add(None, 0, time.perf_counter() - started)
                    continue
                loss.backward()
                if p["clip_norm"] > 0:
                    grad_norm = float(torch.nn.utils.clip_grad_norm_(params, p["clip_norm"]).item())
                elif p["track_grad_norm"]:
                    grads = [t.grad for t in params if t.grad is not None]
                    grad_norm = float(torch.linalg.vector_norm(
                        torch.stack([torch.linalg.vector_norm(g.detach().float()) for g in grads])).item()) if grads else 0.0
                opt.step()
                self._t.add(value, n, time.perf_counter() - started)
                last = value
        epoch = int(inputs["epoch"]) if inputs.get("epoch") is not None else self._epochs
        metrics = self._t.snapshot(epoch, grad_norm, float(opt.param_groups[0]["lr"]))
        out = {"model": m, "optimizer": opt, "metrics": metrics, "step": self._t.step}
        if last is not None:
            out["loss"] = last
        if grad_norm is not None:
            out["grad_norm"] = grad_norm
        return out


NODES = [Adam, AdamW, SGD, OptimizerZeroGrad, OptimizerStep, Backward, GradientClipping, MSELoss, MAELoss,
         CrossEntropyLoss, BCELoss, QuantileLoss, TrainingMetricsNode, LearningRateInformation, TrainingStep]
