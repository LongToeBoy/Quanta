"""Model infrastructure: a small generic builder, inspection, forward passes and train/eval mode.
Any torch.nn.Module works, including models produced by other extensions or Python Code nodes."""
from __future__ import annotations

import contextlib
import math

import torch
from torch import nn

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import backends
from .common import (CAT, DTYPES, FLOAT_DTYPES, MODEL, TENSOR, as_model, as_tensor, dtype_name, dtype_param,
                     exclusive, json_safe, model_device, model_meta)

MCAT = f"{CAT}/Model"
ACTIVATIONS = {"relu": nn.ReLU, "tanh": nn.Tanh, "gelu": nn.GELU, "sigmoid": nn.Sigmoid, "silu": nn.SiLU,
               "identity": nn.Identity}


def build_mlp(in_features: int, hidden: list[int], out_features: int, activation: str = "relu",
              dropout: float = 0.0, bias: bool = True) -> nn.Sequential:
    layers: list[nn.Module] = []
    width = in_features
    for h in hidden:
        layers.append(nn.Linear(width, h, bias=bias))
        layers.append(ACTIVATIONS[activation]())
        if dropout > 0:
            layers.append(nn.Dropout(dropout))
        width = h
    layers.append(nn.Linear(width, out_features, bias=bias))
    return nn.Sequential(*layers)


def init_linear(m: nn.Module, g: torch.Generator) -> None:
    """PyTorch's default Linear initialization, drawn from ``g``. Other threads may use the global
    generator concurrently, so seeding it here would not be reproducible."""
    for layer in m.modules():
        if isinstance(layer, nn.Linear):
            nn.init.kaiming_uniform_(layer.weight, a=math.sqrt(5), generator=g)
            if layer.bias is not None:
                bound = 1 / math.sqrt(layer.in_features) if layer.in_features > 0 else 0
                nn.init.uniform_(layer.bias, -bound, bound, generator=g)


class ModelBuilderMLP(Node):
    """A generic multilayer perceptron (``nn.Sequential`` of Linear layers and activations) for
    tests and examples. An empty ``hidden`` list gives a single Linear layer. Parameters are
    initialized on the CPU from ``seed`` without touching the global generator; move the model
    with Model to Device."""
    identifier = "quanta.torch.mlp"
    display_name = "Model Builder (MLP)"
    category = MCAT
    outputs = {"model": Output(MODEL), "parameters": Output("core.int")}
    parameters = {"in_features": Parameter("int", default=4, minimum=1),
                  "hidden": Parameter("json", default=[16], description="widths of the hidden layers, e.g. [32, 32]"),
                  "out_features": Parameter("int", default=1, minimum=1),
                  "activation": Parameter("choice", default="relu", choices=tuple(ACTIVATIONS)),
                  "dropout": Parameter("float", default=0.0, minimum=0.0, maximum=0.99),
                  "bias": Parameter("bool", default=True),
                  "seed": Parameter("int", default=0, minimum=0, description="initialization; empty: random"),
                  "dtype": dtype_param("float32", auto=False, choices=FLOAT_DTYPES)}

    def process(self, inputs, ctx):
        p = self.parameters
        hidden = p["hidden"] if p["hidden"] is not None else []
        if isinstance(hidden, int) and not isinstance(hidden, bool):
            hidden = [hidden]
        if not isinstance(hidden, list) or not all(isinstance(h, int) and not isinstance(h, bool) and h > 0
                                                   for h in hidden):
            raise NodeError("hidden: expected a list of positive integers")
        g = torch.Generator()
        g.manual_seed(p["seed"]) if p["seed"] is not None else g.seed()
        with torch.device("meta"):  # no allocation and no draw from the global generator here
            m = build_mlp(p["in_features"], hidden, p["out_features"], p["activation"], p["dropout"], p["bias"])
        m = m.to_empty(device="cpu")
        init_linear(m, g)
        m = m.to(DTYPES[p["dtype"]])
        return {"model": m, "parameters": sum(t.numel() for t in m.parameters())}


class ModelInformation(Node):
    """Class, parameter counts, devices, dtypes, mode, memory and a text summary of a model."""
    identifier = "quanta.torch.model_info"
    display_name = "Model Information"
    category = MCAT
    inputs = {"model": Input(MODEL)}
    outputs = {"info": Output("core.dict"), "parameters": Output("core.int"),
               "trainable": Output("core.int"), "device": Output("core.string"), "summary": Output("core.string")}

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        info = model_meta(m)
        info["buffers"] = sum(1 for _ in m.buffers())
        info["parameter_tensors"] = sum(1 for _ in m.parameters())
        info["nbytes"] = sum(t.numel() * t.element_size() for t in [*m.parameters(), *m.buffers()])
        info["modules"] = sum(1 for _ in m.modules())
        summary = repr(m)
        return {"info": json_safe(info), "parameters": info["parameters"], "trainable": info["trainable_parameters"],
                "device": ", ".join(info["devices"]), "summary": summary[:20000]}


class ModelParameterInformation(Node):
    """One row per parameter: name, shape, dtype, device, requires_grad, element count and, when a
    gradient exists, its norm. Reading gradient norms waits for the device."""
    identifier = "quanta.torch.parameter_info"
    display_name = "Model Parameter Information"
    category = MCAT
    inputs = {"model": Input(MODEL)}
    outputs = {"parameters": Output("core.list"), "grad_norm": Output("core.float", description="total L2 norm"),
               "count": Output("core.int")}
    parameters = {"gradients": Parameter("bool", default=True, description="include gradient norms")}

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        rows, sq, any_grad = [], 0.0, False
        for name, t in m.named_parameters():
            row = {"name": name, "shape": list(t.shape), "dtype": dtype_name(t.dtype), "device": str(t.device),
                   "requires_grad": bool(t.requires_grad), "numel": int(t.numel()), "has_grad": t.grad is not None}
            if self.parameters["gradients"] and t.grad is not None:
                g = float(t.grad.detach().float().norm().item())
                row["grad_norm"] = g
                sq += g * g
                any_grad = True
            rows.append(row)
        out = {"parameters": json_safe(rows), "count": len(rows)}
        if any_grad:
            out["grad_norm"] = sq ** 0.5
        return out


class ModelForward(Node):
    """Runs ``model(input)``. ``grad``: ``enabled`` records the graph for Backward, ``no_grad``
    skips it, ``inference_mode`` also skips version tracking (fastest; its outputs can never be
    used for training). ``autocast`` runs eligible operations in float16 or bfloat16 where the
    device supports it (probed). The input must be on the model's device unless ``device_check``
    is ``move_input``."""
    identifier = "quanta.torch.forward"
    display_name = "Model Forward"
    category = MCAT
    inputs = {"model": Input(MODEL), "input": Input(TENSOR)}
    outputs = {"output": Output(TENSOR), "outputs": Output("core.list", description="when the model returns several values")}
    parameters = {"grad": Parameter("choice", default="enabled", choices=("enabled", "no_grad", "inference_mode")),
                  "autocast": Parameter("choice", default="off", choices=("off", "float16", "bfloat16")),
                  "device_check": Parameter("choice", default="error", choices=("error", "move_input"),
                                            description="an input on another device: fail, or copy it to the model's device")}

    def process(self, inputs, ctx):
        m, x = as_model(inputs["model"]), as_tensor(inputs["input"], "input")
        p = self.parameters
        dev = model_device(m)
        if dev is not None and x.device != dev:
            if p["device_check"] == "error":
                raise NodeError(f"the input is on {x.device} but the model is on {dev}; move it with Tensor to "
                                "Device or set device_check = move_input")
            x = x.to(dev)
        dev = dev or x.device
        grad = {"enabled": torch.enable_grad, "no_grad": torch.no_grad,
                "inference_mode": torch.inference_mode}[p["grad"]]
        with grad(), autocast_context(dev, p["autocast"]), exclusive([m], getattr(ctx, "node_id", "forward"), "wait"):
            try:
                y = m(x)
            except RuntimeError as exc:
                raise NodeError(f"forward failed: {str(exc).splitlines()[0]}") from None
        if isinstance(y, torch.Tensor):
            return {"output": y}
        if isinstance(y, (list, tuple)):
            out = {"outputs": list(y)}
            if y and isinstance(y[0], torch.Tensor):
                out["output"] = y[0]
            return out
        raise NodeError(f"the model returned {type(y).__name__}; Model Forward publishes tensors or lists of tensors")


def autocast_context(device: torch.device, precision: str):
    if precision in (None, "", "off"):
        return contextlib.nullcontext()
    reg = backends.REGISTRY
    b = reg.for_device(device)
    supported = reg.capabilities(b, device.index or 0)["autocast"]
    if precision not in supported:
        raise NodeError(f"autocast to {precision} is not supported on {device} "
                        f"(supported: {', '.join(supported) or 'none'})")
    return torch.autocast(device_type=device.type, dtype=DTYPES[precision])


class _Mode(Node):
    category = MCAT
    inputs = {"model": Input(MODEL)}
    outputs = {"model": Output(MODEL), "training": Output("core.bool")}
    run_in_thread = False
    training = True

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        m.train(self.training)
        return {"model": m, "training": m.training}


class ModelTrainMode(_Mode):
    """Puts the model in training mode (dropout active, batch norm updates statistics), in place,
    and publishes it."""
    identifier = "quanta.torch.train_mode"
    display_name = "Model Train Mode"
    training = True


class ModelEvalMode(_Mode):
    """Puts the model in evaluation mode (dropout off, batch norm uses running statistics), in
    place, and publishes it. Gradient tracking is controlled separately (Model Forward ``grad``)."""
    identifier = "quanta.torch.eval_mode"
    display_name = "Model Eval Mode"
    training = False


NODES = [ModelBuilderMLP, ModelInformation, ModelParameterInformation, ModelForward, ModelTrainMode, ModelEvalMode]
