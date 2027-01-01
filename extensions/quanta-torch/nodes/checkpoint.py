"""Portable checkpoints and model states.

Files hold only tensors and plain values: tensors are always saved on the CPU, files are written
atomically (temporary file, then rename) and loaded with ``torch.load(weights_only=True)`` and
``map_location="cpu"``, so no model object is ever unpickled. The architecture is built
separately (a builder node, a Python Code node) and receives the parameters."""
from __future__ import annotations

import os
import time
import uuid
from collections.abc import Mapping
from pathlib import Path

import torch

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import (BUSY_TIMEOUT, CAT, METRICS, MODEL, OPTIMIZER, STATE, WHEN_BUSY, ModelState, TrainingMetrics,
                     as_model, as_optimizer, as_state, exclusive, json_safe, path_input, resolve_path)
from .repro import capture_rng, environment, restore_rng

CCAT = f"{CAT}/Checkpoint"
FORMAT = "quanta.torch.checkpoint"
FORMAT_VERSION = 1


def to_cpu(obj):
    """A copy of nested dicts/lists/tuples with every tensor detached and on the CPU."""
    if isinstance(obj, torch.Tensor):
        return obj.detach().to("cpu", copy=True)
    if isinstance(obj, Mapping):
        return {k: to_cpu(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_cpu(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(to_cpu(v) for v in obj)
    return obj


def atomic_save(obj, path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as f:
            torch.save(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        raise NodeError(f"cannot write {path}: {exc.strerror or exc}") from None
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path.stat().st_size


def safe_load(path: Path):
    if not path.is_file():
        raise NodeError(f"no such file: {path}")
    try:
        return torch.load(path, map_location="cpu", weights_only=True)
    except Exception as exc:  # UnpicklingError for disallowed objects, RuntimeError for corrupt files
        msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise NodeError(f"cannot load {path} safely (weights_only): {msg}") from None


def _have_safetensors() -> bool:
    try:
        import safetensors.torch  # noqa: F401
        return True
    except ImportError:
        return False


def _load_into(model, state, strict: bool) -> dict:
    try:
        result = model.load_state_dict(dict(state), strict=strict)
    except RuntimeError as exc:
        raise NodeError(f"the state does not fit this {type(model).__name__}: {str(exc).strip()[:600]}") from None
    return {"missing_keys": list(result.missing_keys), "unexpected_keys": list(result.unexpected_keys)}


class ModelStateSnapshot(Node):
    """The model's state_dict as a Model State. With ``clone`` (default) the tensors are detached
    CPU copies, unaffected by later training; without it they are the model's own tensors."""
    identifier = "quanta.torch.model_state"
    display_name = "Model State"
    category = CCAT
    inputs = {"model": Input(MODEL)}
    outputs = {"state": Output(STATE)}
    parameters = {"clone": Parameter("bool", default=True), "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        p = self.parameters
        with exclusive([m], getattr(ctx, "node_id", "model_state"), p["when_busy"], p["timeout"]):
            sd = m.state_dict()
            tensors = to_cpu(sd) if p["clone"] else dict(sd)
        return {"state": ModelState(tensors, {"model": type(m).__name__})}


class ModelStateSave(Node):
    """Writes a model's parameters (or a Model State) to a file: CPU tensors, written atomically.
    ``torch`` format (default) is read back with weights_only loading; ``safetensors`` needs the
    optional safetensors package."""
    identifier = "quanta.torch.model_state_save"
    display_name = "Model State Save"
    category = CCAT
    inputs = {"model": Input(MODEL, optional=True), "state": Input(STATE, optional=True), "path": path_input()}
    outputs = {"path": Output("core.string"), "bytes": Output("core.int")}
    parameters = {"path": Parameter("file", default="model.pt", description="relative to settings.files.base_directory"),
                  "format": Parameter("choice", default="torch", choices=("torch", "safetensors")),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}
    side_effects = True

    def process(self, inputs, ctx):
        p = self.parameters
        path = resolve_path(inputs.get("path") or p["path"], ctx)
        if inputs.get("model") is not None:
            m = as_model(inputs["model"])
            with exclusive([m], getattr(ctx, "node_id", "model_state_save"), p["when_busy"], p["timeout"]):
                tensors = to_cpu(m.state_dict())
        elif inputs.get("state") is not None:
            tensors = to_cpu(dict(as_state(inputs["state"])))
        else:
            raise NodeError("connect model or state")
        if p["format"] == "safetensors":
            if not _have_safetensors():
                raise NodeError("format safetensors needs the safetensors package (pip install safetensors)")
            from safetensors.torch import save_file
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
            try:
                save_file({k: v.contiguous() for k, v in tensors.items()}, str(tmp))
                os.replace(tmp, path)
            finally:
                if tmp.exists():
                    tmp.unlink()
            size = path.stat().st_size
        else:
            size = atomic_save({"format": FORMAT + ".state", "version": FORMAT_VERSION, "state": tensors}, path)
        return {"path": str(path), "bytes": size}


class ModelStateLoad(Node):
    """Reads a model state file safely (weights_only, onto the CPU) and, when a model is
    connected, copies it into that model's parameters (on whatever device the model is). The
    architecture must match: ``strict`` reports missing or unexpected names as an error."""
    identifier = "quanta.torch.model_state_load"
    display_name = "Model State Load"
    category = CCAT
    inputs = {"model": Input(MODEL, optional=True), "path": path_input()}
    outputs = {"state": Output(STATE), "model": Output(MODEL), "info": Output("core.dict")}
    parameters = {"path": Parameter("file", default="model.pt", description="relative to settings.files.base_directory"),
                  "strict": Parameter("bool", default=True), "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        p = self.parameters
        path = resolve_path(inputs.get("path") or p["path"], ctx)
        if path.suffix == ".safetensors":
            if not _have_safetensors():
                raise NodeError("reading .safetensors files needs the safetensors package")
            from safetensors.torch import load_file
            tensors = load_file(str(path), device="cpu")
        else:
            data = safe_load(path)
            if isinstance(data, Mapping) and data.get("format") in (FORMAT + ".state", FORMAT):
                tensors = data["state"] if "state" in data else data["model"]
            elif isinstance(data, Mapping):
                tensors = data  # a plain state_dict saved by torch.save(model.state_dict())
            else:
                raise NodeError(f"{path} does not hold a model state")
        state = as_state(tensors)
        out = {"state": state}
        info = {"path": str(path), "entries": len(state)}
        if inputs.get("model") is not None:
            m = as_model(inputs["model"])
            with exclusive([m], getattr(ctx, "node_id", "model_state_load"), p["when_busy"], p["timeout"]):
                info.update(_load_into(m, state, p["strict"]))
            out["model"] = m
        out["info"] = info
        return out


class CheckpointSave(Node):
    """Saves a training checkpoint: model state, optimizer state (optional), step and epoch,
    configuration metadata and generator states, all as CPU tensors and plain values, written
    atomically. Step and epoch come from the inputs, else from the metrics."""
    identifier = "quanta.torch.checkpoint_save"
    display_name = "Checkpoint Save"
    category = CCAT
    inputs = {"model": Input(MODEL), "optimizer": Input(OPTIMIZER, optional=True),
              "metrics": Input(METRICS, optional=True), "config": Input("core.dict", optional=True),
              "step": Input("core.int", optional=True), "epoch": Input("core.int", optional=True),
              "path": path_input()}
    outputs = {"path": Output("core.string"), "bytes": Output("core.int"), "info": Output("core.dict")}
    parameters = {"path": Parameter("file", default="checkpoint.pt", description="relative to settings.files.base_directory"),
                  "rng": Parameter("choice", default="torch", choices=("none", "torch", "all"),
                                   description="generator states to store: torch (CPU and devices), all adds Python and NumPy"),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}
    side_effects = True

    def process(self, inputs, ctx):
        p = self.parameters
        m = as_model(inputs["model"])
        opt = as_optimizer(inputs["optimizer"]) if inputs.get("optimizer") is not None else None
        metrics = inputs.get("metrics")
        step = inputs.get("step", metrics.step if isinstance(metrics, TrainingMetrics) else 0)
        epoch = inputs.get("epoch", metrics.epoch if isinstance(metrics, TrainingMetrics) else 0)
        path = resolve_path(inputs.get("path") or p["path"], ctx)
        with exclusive([m, opt], getattr(ctx, "node_id", "checkpoint_save"), p["when_busy"], p["timeout"]):
            ckpt = {"format": FORMAT, "version": FORMAT_VERSION, "created": time.time(),
                    "model_class": type(m).__name__, "model": to_cpu(m.state_dict()),
                    "optimizer": to_cpu(opt.state_dict()) if opt is not None else None,
                    "optimizer_class": type(opt).__name__ if opt is not None else None,
                    "step": int(step or 0), "epoch": int(epoch or 0),
                    "metrics": json_safe(metrics.to_dict()) if isinstance(metrics, TrainingMetrics) else None,
                    "config": json_safe(inputs.get("config") or {}), "environment": json_safe(environment())}
            if p["rng"] != "none":
                ckpt["rng"] = capture_rng(python_numpy=p["rng"] == "all")
        size = atomic_save(ckpt, path)
        info = {"path": str(path), "bytes": size, "step": ckpt["step"], "epoch": ckpt["epoch"],
                "model_class": ckpt["model_class"], "optimizer_class": ckpt["optimizer_class"],
                "rng": sorted(ckpt.get("rng", {}))}
        return {"path": str(path), "bytes": size, "info": info}


class CheckpointLoad(Node):
    """Loads a checkpoint safely (weights_only, onto the CPU) into a model built separately and,
    when connected, into an optimizer created for that model. State is copied onto the devices
    the model and optimizer already use, so a checkpoint from any backend loads on any other.
    ``restore_rng`` restores the generator states that the current machine supports."""
    identifier = "quanta.torch.checkpoint_load"
    display_name = "Checkpoint Load"
    category = CCAT
    inputs = {"model": Input(MODEL), "optimizer": Input(OPTIMIZER, optional=True), "path": path_input()}
    outputs = {"model": Output(MODEL), "optimizer": Output(OPTIMIZER), "step": Output("core.int"),
               "epoch": Output("core.int"), "config": Output("core.dict"), "metrics": Output("core.dict"),
               "info": Output("core.dict")}
    parameters = {"path": Parameter("file", default="checkpoint.pt", description="relative to settings.files.base_directory"),
                  "strict": Parameter("bool", default=True),
                  "restore_rng": Parameter("bool", default=False, description="restore the stored generator states"),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        p = self.parameters
        m = as_model(inputs["model"])
        opt = as_optimizer(inputs["optimizer"]) if inputs.get("optimizer") is not None else None
        path = resolve_path(inputs.get("path") or p["path"], ctx)
        ck = safe_load(path)
        if not isinstance(ck, Mapping) or ck.get("format") != FORMAT:
            raise NodeError(f"{path} is not a QUANTA checkpoint (use Model State Load for plain state files)")
        if int(ck.get("version", 0)) > FORMAT_VERSION:
            raise NodeError(f"{path} has checkpoint version {ck.get('version')}; this extension reads up to {FORMAT_VERSION}")
        info = {"path": str(path), "model_class": ck.get("model_class"), "optimizer_class": ck.get("optimizer_class")}
        with exclusive([m, opt], getattr(ctx, "node_id", "checkpoint_load"), p["when_busy"], p["timeout"]):
            info.update(_load_into(m, as_state(ck["model"], "model state"), p["strict"]))
            if opt is not None:
                if ck.get("optimizer") is None:
                    raise NodeError(f"{path} has no optimizer state")
                if ck.get("optimizer_class") and ck["optimizer_class"] != type(opt).__name__:
                    raise NodeError(f"{path} holds {ck['optimizer_class']} state, not {type(opt).__name__}")
                try:
                    opt.load_state_dict(ck["optimizer"])  # casts and moves state to the parameters' devices
                except (ValueError, KeyError, RuntimeError) as exc:
                    raise NodeError(f"the optimizer state does not fit: {exc}") from None
        if p["restore_rng"]:
            if "rng" not in ck:
                raise NodeError(f"{path} holds no generator states")
            info["rng"] = restore_rng(ck["rng"])
        out = {"model": m, "step": int(ck.get("step", 0)), "epoch": int(ck.get("epoch", 0)),
               "config": dict(ck.get("config") or {}), "info": json_safe(info)}
        if ck.get("metrics") is not None:
            out["metrics"] = dict(ck["metrics"])
        if opt is not None:
            out["optimizer"] = opt
        return out


NODES = [ModelStateSnapshot, ModelStateSave, ModelStateLoad, CheckpointSave, CheckpointLoad]
