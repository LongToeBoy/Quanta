"""Seeding, deterministic mode, generator state capture and training configuration metadata."""
from __future__ import annotations

import os
import platform
import random
import sys

import numpy as np
import torch

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import backends
from .backends import _safe
from .common import CAT, json_safe

RCAT = f"{CAT}/Reproducibility"


def seed_everything(seed: int, python: bool = True, numpy: bool = True) -> list[str]:
    """Seed torch on the CPU and on every available backend (and optionally Python and NumPy)."""
    torch.manual_seed(seed)
    seeded = ["torch"]
    for b in backends.REGISTRY.available():
        if _safe(lambda: (b.seed(seed), True)[1], False):
            seeded.append(b.name)
    if python:
        random.seed(seed)
        seeded.append("python")
    if numpy:
        np.random.seed(seed % 2 ** 32)
        seeded.append("numpy")
    return seeded


def capture_rng(python_numpy: bool = True) -> dict:
    """Generator states as tensors and plain values only (loadable with weights_only=True)."""
    state: dict = {"torch": torch.get_rng_state()}
    for b in backends.REGISTRY.available():
        if b.name == "cpu":
            continue
        s = _safe(b.rng_state, None)
        if s:
            state[f"backend.{b.name}"] = list(s)
    if python_numpy:
        version, internal, gauss = random.getstate()
        state["python"] = {"version": version, "state": torch.tensor(internal, dtype=torch.int64), "gauss": gauss}
        kind, keys, pos, has_gauss, cached = np.random.get_state()
        state["numpy"] = {"kind": kind, "keys": torch.from_numpy(keys.astype(np.int64)), "pos": int(pos),
                          "has_gauss": int(has_gauss), "cached_gaussian": float(cached)}
    return state


def restore_rng(state: dict) -> dict:
    """Restore what the current machine supports. Returns what was restored and what was skipped, and why."""
    done, skipped = [], {}
    if "torch" in state:
        torch.set_rng_state(state["torch"])
        done.append("torch")
    for key, value in state.items():
        if not key.startswith("backend."):
            continue
        name = key.removeprefix("backend.")
        try:
            b = backends.REGISTRY.get(name)
        except NodeError:
            skipped[name] = "backend not registered"
            continue
        if not _safe(b.is_available, False):
            skipped[name] = "backend not available on this machine"
            continue
        try:
            b.set_rng_state(value)
            done.append(name)
        except Exception as exc:
            skipped[name] = str(exc)[:200]
    if "python" in state:
        s = state["python"]
        random.setstate((int(s["version"]), tuple(int(x) for x in s["state"].tolist()), s["gauss"]))
        done.append("python")
    if "numpy" in state:
        s = state["numpy"]
        np.random.set_state((s["kind"], s["keys"].numpy().astype(np.uint32), int(s["pos"]), int(s["has_gauss"]),
                             float(s["cached_gaussian"])))
        done.append("numpy")
    return {"restored": done, "skipped": skipped}


class RandomSeed(Node):
    """Seeds PyTorch's global generators on the CPU and every available backend, and optionally
    Python's ``random`` and NumPy's global generator. These are process-wide: connect this node's
    ``@done`` to the nodes that must run after seeding. Nodes with their own ``seed`` parameter
    do not depend on it."""
    identifier = "quanta.torch.seed"
    display_name = "Random Seed"
    category = RCAT
    outputs = {"seed": Output("core.int"), "seeded": Output("core.list")}
    parameters = {"seed": Parameter("int", default=0, minimum=0, required=True),
                  "python": Parameter("bool", default=True), "numpy": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        p = self.parameters
        return {"seed": p["seed"], "seeded": seed_everything(p["seed"], p["python"], p["numpy"])}


def deterministic_flags() -> dict:
    cudnn = torch.backends.cudnn
    return {"deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
            "warn_only": torch.is_deterministic_algorithms_warn_only_enabled(),
            "cudnn_deterministic": bool(cudnn.deterministic), "cudnn_benchmark": bool(cudnn.benchmark),
            "cublas_workspace_config": os.environ.get("CUBLAS_WORKSPACE_CONFIG")}


class DeterministicMode(Node):
    """Turns on deterministic algorithms (``torch.use_deterministic_algorithms``) and, where
    cuDNN exists, ``cudnn.deterministic`` with ``benchmark`` off. An operation without a
    deterministic implementation then fails (or only warns with ``warn_only``). These settings are
    process-wide; with ``restore`` the previous values come back when the run ends."""
    identifier = "quanta.torch.deterministic"
    display_name = "Deterministic Mode"
    category = RCAT
    outputs = {"settings": Output("core.dict")}
    parameters = {"enabled": Parameter("bool", default=True), "warn_only": Parameter("bool", default=False),
                  "restore": Parameter("bool", default=True, description="restore the previous settings at run end")}

    def setup(self, ctx):
        self._previous = None

    def process(self, inputs, ctx):
        p = self.parameters
        if self._previous is None:
            self._previous = deterministic_flags()
        torch.use_deterministic_algorithms(p["enabled"], warn_only=p["warn_only"])
        torch.backends.cudnn.deterministic = p["enabled"]
        torch.backends.cudnn.benchmark = False if p["enabled"] else self._previous["cudnn_benchmark"]
        flags = deterministic_flags()
        notes = []
        cuda_like = [b.name for b in backends.REGISTRY.available() if b.device_type == "cuda"]
        if p["enabled"] and cuda_like and not flags["cublas_workspace_config"]:
            notes.append("CUBLAS_WORKSPACE_CONFIG is not set; deterministic cuBLAS needs it (e.g. ':4096:8') "
                         "in the environment before QUANTA starts")
        return {"settings": {**flags, "notes": notes}}

    def teardown(self, ctx):
        prev = getattr(self, "_previous", None)
        if prev is not None and self.parameters["restore"]:
            torch.use_deterministic_algorithms(prev["deterministic_algorithms"], warn_only=prev["warn_only"])
            torch.backends.cudnn.deterministic = prev["cudnn_deterministic"]
            torch.backends.cudnn.benchmark = prev["cudnn_benchmark"]


def environment() -> dict:
    return {"torch": torch.__version__, "numpy": np.__version__, "python": sys.version.split()[0],
            "platform": platform.platform(), "machine": platform.machine(),
            "cuda_runtime": torch.version.cuda, "hip_runtime": getattr(torch.version, "hip", None),
            "backends": [b.name for b in backends.REGISTRY.available()], "threads": torch.get_num_threads()}


class TrainingConfiguration(Node):
    """Training configuration metadata: the ``config`` parameter, the connected device and seed,
    library versions, platform, available backends and deterministic settings. Store it in a
    checkpoint to document how a result was produced."""
    identifier = "quanta.torch.training_config"
    display_name = "Training Configuration"
    category = RCAT
    inputs = {"device": Input("core.string", optional=True), "seed": Input("core.int", optional=True),
              "extra": Input("core.dict", optional=True)}
    outputs = {"config": Output("core.dict")}
    parameters = {"config": Parameter("json", default={}, description="any JSON object, e.g. learning rate and batch size")}

    def process(self, inputs, ctx):
        cfg = self.parameters["config"] or {}
        if not isinstance(cfg, dict):
            raise NodeError("config: expected a JSON object")
        out = {**cfg, **(inputs.get("extra") or {})}
        for k in ("device", "seed"):
            if inputs.get(k) is not None:
                out[k] = inputs[k]
        out["environment"] = environment()
        out["deterministic"] = deterministic_flags()
        return {"config": json_safe(out)}


NODES = [RandomSeed, DeterministicMode, TrainingConfiguration]
