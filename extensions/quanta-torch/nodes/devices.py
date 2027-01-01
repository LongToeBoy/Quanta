"""Device discovery, selection, capability detection and explicit placement."""
from __future__ import annotations

import torch

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import backends
from .backends import DEFAULT_PREFERENCE, _safe
from .common import (BUSY_TIMEOUT, CAT, FLOAT_DTYPES, MODEL, TENSOR, WHEN_BUSY, as_model, as_tensor, device_input,
                     dtype_name, dtype_of, dtype_param, exclusive, json_safe, model_device)

DCAT = f"{CAT}/Device"
DEVICE_PARAM = Parameter("string", default="cpu", description="auto, a backend (cpu, cuda, rocm, mps, xpu) "
                                                               "or a device string such as cuda:1")


def _device_spec(inputs, params, name: str = "device") -> str:
    v = inputs.get(name)
    return str(v) if v not in (None, "") else str(params.get(name) or "")


def _backend_and_index(spec: str):
    reg = backends.REGISTRY
    dev = backends.resolve_device(spec)
    b = reg.for_device(dev) if spec.strip().lower() == "auto" else reg.parse(spec)[0]
    return b, dev.index or 0


class AvailableDevices(Node):
    """Every registered backend with its availability, and every usable device. Detected at run time."""
    identifier = "quanta.torch.available_devices"
    display_name = "Available Devices"
    category = DCAT
    outputs = {"devices": Output("core.list", description="one dict per usable device: device, backend, index, name"),
               "backends": Output("core.list", description="one dict per registered backend"),
               "count": Output("core.int"), "accelerated": Output("core.bool", description="a non-CPU device exists")}
    deterministic = False

    def process(self, inputs, ctx):
        reg = backends.REGISTRY
        devices, infos = [], []
        for b in reg.all():
            ok = _safe(b.is_available, False)
            n = _safe(b.device_count, 0) if ok else 0
            infos.append({"name": b.name, "display_name": b.display_name, "device_type": b.device_type,
                          "available": ok, "device_count": n, "description": b.description,
                          "reason": None if ok else _safe(b.unavailable_reason, "")})
            devices += [reg.describe_device(b, i) for i in range(n)]
        return {"devices": devices, "backends": infos, "count": len(devices),
                "accelerated": any(d["backend"] != "cpu" for d in devices)}


class DeviceInformation(Node):
    """Name, properties and memory of one device."""
    identifier = "quanta.torch.device_info"
    display_name = "Device Information"
    category = DCAT
    inputs = {"device": device_input()}
    outputs = {"info": Output("core.dict"), "name": Output("core.string"), "backend": Output("core.string")}
    parameters = {"device": DEVICE_PARAM}
    deterministic = False

    def process(self, inputs, ctx):
        b, i = _backend_and_index(_device_spec(inputs, self.parameters))
        info = {"device": str(b.device(i)), "backend": b.name, "index": i, **_safe(lambda: b.device_info(i), {}),
                "memory": _safe(lambda: b.memory_info(i), {}), "torch_version": torch.__version__}
        return {"info": json_safe(info), "name": str(info.get("name") or b.name), "backend": b.name}


class DeviceSelector(Node):
    """Chooses the compute device: ``auto`` takes the first available backend in ``preference``
    order, anything else is an explicit request. When the request cannot be met, ``fallback``
    decides: ``error`` fails the node, ``cpu`` uses the CPU and reports it (log, ``fell_back``,
    ``reason``). The CPU is never chosen silently."""
    identifier = "quanta.torch.device_selector"
    display_name = "Device Selector"
    category = DCAT
    outputs = {"device": Output("core.string", description="torch device string, e.g. cpu or cuda:0"),
               "backend": Output("core.string"), "fell_back": Output("core.bool"),
               "reason": Output("core.string"), "info": Output("core.dict")}
    parameters = {"device": Parameter("string", default="cpu",
                                      description="auto, a backend name (cpu, cuda, rocm, mps, xpu) or a device string"),
                  "preference": Parameter("string", default=DEFAULT_PREFERENCE,
                                          description="comma-separated backend order for auto"),
                  "fallback": Parameter("choice", default="error", choices=("error", "cpu"),
                                        description="when the request cannot be met: fail, or use the CPU and report it")}
    deterministic = False

    def process(self, inputs, ctx):
        p = self.parameters
        sel = backends.REGISTRY.resolve(p["device"], p["preference"].split(","), p["fallback"])
        if sel.fell_back and ctx is not None:
            ctx.log(sel.reason, "warning")
            ctx.count("cpu_fallback")
        return {"device": str(sel.device), "backend": sel.backend, "fell_back": sel.fell_back,
                "reason": sel.reason, "info": json_safe(sel.describe())}


class DeviceMemory(Node):
    """Total, free and PyTorch-allocated memory of a device, in bytes (None when the backend does not report it)."""
    identifier = "quanta.torch.device_memory"
    display_name = "Device Memory Information"
    category = DCAT
    inputs = {"device": device_input()}
    outputs = {"memory": Output("core.dict"), "total": Output("core.int"), "free": Output("core.int"),
               "allocated": Output("core.int")}
    parameters = {"device": DEVICE_PARAM}
    deterministic = False

    def process(self, inputs, ctx):
        b, i = _backend_and_index(_device_spec(inputs, self.parameters))
        m = b.memory_info(i)
        out = {"memory": {"device": str(b.device(i)), "backend": b.name, **m}}
        out.update({k: int(m[k]) for k in ("total", "free", "allocated") if m.get(k) is not None})
        return out


class BackendCapabilities(Node):
    """Probes what a device can do: tensor and matmul support per precision (float32, float64,
    float16, bfloat16), autocast precisions, TF32 and cuDNN where relevant, channels_last,
    pinned memory. Probes run small operations once per device and are cached."""
    identifier = "quanta.torch.capabilities"
    display_name = "Backend Capability Detection"
    category = DCAT
    inputs = {"device": device_input()}
    outputs = {"capabilities": Output("core.dict"), "precisions": Output("core.list"),
               "autocast": Output("core.list")}
    parameters = {"device": DEVICE_PARAM, "refresh": Parameter("bool", default=False, description="probe again")}
    deterministic = False

    def process(self, inputs, ctx):
        b, i = _backend_and_index(_device_spec(inputs, self.parameters))
        caps = backends.REGISTRY.capabilities(b, i, refresh=self.parameters["refresh"])
        return {"capabilities": json_safe(caps), "precisions": list(caps["precisions"]),
                "autocast": list(caps["autocast"])}


def _check_dtype_on(device: torch.device, dtype: torch.dtype) -> None:
    reg = backends.REGISTRY
    b = reg.for_device(device)
    caps = reg.capabilities(b, device.index or 0)
    entry = caps["dtypes"].get(dtype_name(dtype))
    if entry is not None and not entry["tensor"]:
        raise NodeError(f"{dtype_name(dtype)} is not supported on {device} ({entry.get('error', 'probe failed')}); "
                        f"supported precisions: {', '.join(caps['precisions']) or 'none'}")


class TensorToDevice(Node):
    """Moves (copies) a tensor to a device. A tensor already there is passed through unchanged. The
    copy keeps gradient tracking: gradients flow back to the source tensor."""
    identifier = "quanta.torch.tensor_to_device"
    display_name = "Tensor to Device"
    category = DCAT
    inputs = {"tensor": Input(TENSOR), "device": device_input()}
    outputs = {"tensor": Output(TENSOR), "moved": Output("core.bool")}
    parameters = {"device": DEVICE_PARAM,
                  "non_blocking": Parameter("bool", default=False,
                                            description="asynchronous copy from pinned memory where the backend supports it")}

    def process(self, inputs, ctx):
        t = as_tensor(inputs["tensor"])
        dev = backends.resolve_device(_device_spec(inputs, self.parameters))
        if t.device == dev:
            return {"tensor": t, "moved": False}
        if dtype_name(t.dtype) in FLOAT_DTYPES:
            _check_dtype_on(dev, t.dtype)
        try:
            out = t.to(dev, non_blocking=self.parameters["non_blocking"])
        except Exception as exc:
            raise NodeError(f"cannot move a {dtype_name(t.dtype)} tensor from {t.device} to {dev}: {exc}") from None
        return {"tensor": out, "moved": True}


class ModelToDevice(Node):
    """Moves a model's parameters and buffers to a device (and optionally casts them) in place,
    then publishes the same model. Create optimizers after placement: optimizer state created
    on another device would not follow."""
    identifier = "quanta.torch.model_to_device"
    display_name = "Model to Device"
    category = DCAT
    inputs = {"model": Input(MODEL), "device": device_input()}
    outputs = {"model": Output(MODEL), "device": Output("core.string")}
    parameters = {"device": DEVICE_PARAM,
                  "dtype": dtype_param("keep", auto=False, choices=("keep",) + FLOAT_DTYPES,
                                       description="cast floating-point parameters; keep leaves them"),
                  "when_busy": WHEN_BUSY, "timeout": BUSY_TIMEOUT}

    def process(self, inputs, ctx):
        m = as_model(inputs["model"])
        p = self.parameters
        dev = backends.resolve_device(_device_spec(inputs, p))
        dt = dtype_of(p["dtype"])
        for d in ({dt} if dt is not None else {t.dtype for t in m.parameters() if t.is_floating_point()}):
            _check_dtype_on(dev, d)
        with exclusive([m], getattr(ctx, "node_id", "model_to_device"), p["when_busy"], p["timeout"]):
            try:
                m.to(device=dev) if dt is None else m.to(device=dev, dtype=dt)
            except Exception as exc:
                raise NodeError(f"cannot move {type(m).__name__} to {dev}: {exc}") from None
        found = model_device(m)
        return {"model": m, "device": str(found or dev)}


NODES = [AvailableDevices, DeviceInformation, DeviceSelector, DeviceMemory, BackendCapabilities,
         TensorToDevice, ModelToDevice]
