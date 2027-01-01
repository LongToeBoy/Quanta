"""The backend abstraction: every compute backend the installed PyTorch may provide is described
by a ``Backend`` object in ``REGISTRY``. Nodes only talk to this registry, never to
``torch.cuda`` and friends directly, so adding a backend means registering one more descriptor.

Availability, device counts, precisions and acceleration features are detected at runtime by
asking PyTorch and by probing small operations; nothing is inferred from vendor or device names.
Nothing here installs drivers or packages.
"""
from __future__ import annotations

import ctypes
import os
import platform
import threading
from dataclasses import dataclass, field
from typing import Any

import torch

from quanta.sdk import NodeError

from .common import dtype_name

PROBE_DTYPES = (torch.float32, torch.float64, torch.float16, torch.bfloat16)
AUTOCAST_DTYPES = (torch.float16, torch.bfloat16)


def _sync_error(fn, *args):
    try:
        fn(*args)
        return None
    except Exception as exc:  # unsupported operation on this device or dtype
        return (str(exc).strip().splitlines() or [type(exc).__name__])[0][:300]


class Backend:
    """One compute backend. Subclass and override what differs; the probes are generic."""
    name = ""              # registry key: "cpu", "cuda", "rocm", "mps", "xpu", ...
    device_type = ""       # torch device type used for its devices ("cuda" for ROCm too)
    display_name = ""
    description = ""

    # ----- discovery -----
    def is_available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return "not provided by the installed PyTorch build"

    def device_count(self) -> int:
        return 0

    def device(self, index: int = 0) -> torch.device:
        return torch.device(self.device_type, index)

    def device_name(self, index: int = 0) -> str:
        return f"{self.display_name or self.name} {index}"

    def device_info(self, index: int = 0) -> dict[str, Any]:
        return {"name": self.device_name(index)}

    def memory_info(self, index: int = 0) -> dict[str, Any]:
        """Bytes: total, free, allocated (by PyTorch), reserved (by PyTorch's allocator). None when unknown."""
        return {"total": None, "free": None, "allocated": None, "reserved": None}

    # ----- control -----
    def synchronize(self, index: int | None = None) -> None:
        """Wait for queued work on the device(s). No-op for synchronous backends."""

    def seed(self, seed: int) -> None:
        """Seed every device of this backend."""

    def empty_cache(self) -> None:
        """Return cached, unused allocator memory to the system."""

    def rng_state(self) -> list[torch.Tensor] | None:
        """Per-device generator states (CPU tensors), for checkpoints."""
        return None

    def set_rng_state(self, states: list[torch.Tensor]) -> None:
        raise NodeError(f"{self.name}: restoring generator states is not supported")

    def pin_memory_supported(self) -> bool:
        return False

    # ----- capabilities (generic probes, cached per device) -----
    def supported_dtypes(self, index: int = 0) -> dict[str, dict]:
        dev = self.device(index)
        out = {}
        for dt in PROBE_DTYPES:
            entry: dict[str, Any] = {"tensor": False, "matmul": False}
            holder: dict[str, torch.Tensor] = {}

            def make():
                holder["a"] = torch.ones((4, 4), dtype=dt, device=dev)
                self.synchronize(index)

            err = _sync_error(make)
            if err is None:
                entry["tensor"] = True

                def matmul():
                    (holder["a"] @ holder["a"]).sum()
                    self.synchronize(index)
                err = _sync_error(matmul)
                entry["matmul"] = err is None
            if err is not None:
                entry["error"] = err
            out[dtype_name(dt)] = entry
        return out

    def autocast_dtypes(self, index: int = 0) -> list[str]:
        dev = self.device(index)
        try:
            if not torch.amp.is_autocast_available(dev.type):
                return []
        except Exception:
            return []
        found = []
        for dt in AUTOCAST_DTYPES:
            try:
                a = torch.ones((4, 4), dtype=torch.float32, device=dev)
                with torch.autocast(device_type=dev.type, dtype=dt):
                    y = a @ a
                self.synchronize(index)
                if y.dtype == dt:
                    found.append(dtype_name(dt))
            except Exception:
                pass
        return found

    def extra_capabilities(self, index: int = 0) -> dict[str, Any]:
        return {}

    def capabilities(self, index: int = 0) -> dict[str, Any]:
        dev = self.device(index)
        dtypes = self.supported_dtypes(index)
        caps: dict[str, Any] = {
            "backend": self.name, "device": str(dev),
            "dtypes": dtypes,
            "precisions": [k for k, v in dtypes.items() if v["matmul"]],
            "autocast": self.autocast_dtypes(index),
            "channels_last": _sync_error(lambda: torch.empty((1, 2, 3, 3), device=dev)
                                         .to(memory_format=torch.channels_last)) is None,
            "pin_memory": self.pin_memory_supported(),
        }
        caps.update(self.extra_capabilities(index))
        return caps


# ----------------------------------------------------------------------------- CPU
def _host_memory() -> tuple[int | None, int | None]:
    try:
        import psutil  # optional
        vm = psutil.virtual_memory()
        return int(vm.total), int(vm.available)
    except Exception:
        pass
    if os.name == "nt":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        try:
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return int(st.ullTotalPhys), int(st.ullAvailPhys)
        except Exception:
            pass
        return None, None
    try:
        with open("/proc/meminfo", encoding="ascii") as f:  # Linux, including Raspberry Pi OS
            info = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in f if line.split()[1:2]}
        return info.get("MemTotal"), info.get("MemAvailable", info.get("MemFree"))
    except (OSError, ValueError, IndexError):
        pass
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        return page * os.sysconf("SC_PHYS_PAGES"), None
    except (ValueError, OSError, AttributeError):
        return None, None


class CpuBackend(Backend):
    name = "cpu"
    device_type = "cpu"
    display_name = "CPU"
    description = "The host processor (x86-64, ARM64 and others). Always available; a first-class backend."

    def is_available(self) -> bool:
        return True

    def device_count(self) -> int:
        return 1

    def device(self, index: int = 0) -> torch.device:
        if index != 0:
            raise NodeError(f"cpu has a single device (index 0), not {index}")
        return torch.device("cpu")

    def device_name(self, index: int = 0) -> str:
        return platform.processor() or platform.machine() or "CPU"

    def device_info(self, index: int = 0) -> dict[str, Any]:
        try:
            capability = torch.backends.cpu.get_cpu_capability()
        except Exception:
            capability = None
        return {"name": self.device_name(), "machine": platform.machine(), "system": platform.system(),
                "logical_cores": os.cpu_count(), "torch_threads": torch.get_num_threads(),
                "interop_threads": torch.get_num_interop_threads(), "cpu_capability": capability}

    def memory_info(self, index: int = 0) -> dict[str, Any]:
        total, free = _host_memory()
        return {"total": total, "free": free, "allocated": None, "reserved": None}

    def seed(self, seed: int) -> None:
        torch.random.default_generator.manual_seed(seed)

    def rng_state(self):
        return [torch.get_rng_state()]

    def set_rng_state(self, states) -> None:
        torch.set_rng_state(states[0])

    def extra_capabilities(self, index: int = 0) -> dict[str, Any]:
        def flag(mod):
            try:
                return bool(mod.is_available())
            except Exception:
                return False
        return {"mkldnn": flag(torch.backends.mkldnn), "openmp": flag(torch.backends.openmp),
                "mkl": flag(torch.backends.mkl), "cpu_capability": self.device_info().get("cpu_capability")}


# ----------------------------------------------------------------------------- CUDA and ROCm
class CudaBackend(Backend):
    """NVIDIA CUDA through torch.cuda (only when the PyTorch build is a CUDA build, not HIP)."""
    name = "cuda"
    device_type = "cuda"
    display_name = "NVIDIA CUDA"
    description = "NVIDIA GPUs through a CUDA build of PyTorch."
    hip = False

    def _build_matches(self) -> bool:
        return (getattr(torch.version, "hip", None) is not None) == self.hip

    def is_available(self) -> bool:
        try:
            return self._build_matches() and torch.cuda.is_available() and torch.cuda.device_count() > 0
        except Exception:
            return False

    def unavailable_reason(self) -> str:
        hip, cuda = getattr(torch.version, "hip", None), getattr(torch.version, "cuda", None)
        if hip is None and cuda is None:
            return "the installed PyTorch is a CPU-only build"
        if not self._build_matches():
            return f"the installed PyTorch is a {'CUDA' if cuda else 'ROCm (HIP)'} build"
        return "no usable device found (driver missing or no GPU)"

    def device_count(self) -> int:
        return torch.cuda.device_count() if self.is_available() else 0

    def device_name(self, index: int = 0) -> str:
        return torch.cuda.get_device_name(index)

    def device_info(self, index: int = 0) -> dict[str, Any]:
        p = torch.cuda.get_device_properties(index)
        info = {"name": p.name, "total_memory": int(p.total_memory), "compute_capability": f"{p.major}.{p.minor}",
                "multi_processors": getattr(p, "multi_processor_count", None),
                "runtime_version": torch.version.hip if self.hip else torch.version.cuda}
        arch = getattr(p, "gcnArchName", None)
        if arch:
            info["arch"] = arch
        return info

    def memory_info(self, index: int = 0) -> dict[str, Any]:
        try:
            free, total = torch.cuda.mem_get_info(index)
        except Exception:
            free = total = None
        return {"total": total, "free": free, "allocated": int(torch.cuda.memory_allocated(index)),
                "reserved": int(torch.cuda.memory_reserved(index))}

    def synchronize(self, index: int | None = None) -> None:
        torch.cuda.synchronize(index)

    def seed(self, seed: int) -> None:
        torch.cuda.manual_seed_all(seed)

    def empty_cache(self) -> None:
        torch.cuda.empty_cache()

    def rng_state(self):
        return list(torch.cuda.get_rng_state_all())

    def set_rng_state(self, states) -> None:
        torch.cuda.set_rng_state_all(list(states)[: self.device_count()])

    def pin_memory_supported(self) -> bool:
        return self.is_available()

    def extra_capabilities(self, index: int = 0) -> dict[str, Any]:
        cudnn = torch.backends.cudnn
        try:
            cudnn_version = cudnn.version() if cudnn.is_available() else None
        except Exception:
            cudnn_version = None
        caps: dict[str, Any] = {"cudnn": cudnn_version is not None, "cudnn_version": cudnn_version}
        if not self.hip:
            major, _ = torch.cuda.get_device_capability(index)
            # TF32 tensor cores exist from compute capability 8.0 (a hardware property, not a name check)
            caps["tf32"] = {"supported": major >= 8,
                            "matmul_enabled": bool(torch.backends.cuda.matmul.allow_tf32),
                            "cudnn_enabled": bool(cudnn.allow_tf32)}
        return caps


class RocmBackend(CudaBackend):
    """AMD ROCm: a HIP build of PyTorch exposes AMD GPUs through the torch.cuda API."""
    name = "rocm"
    display_name = "AMD ROCm"
    description = "AMD GPUs through a ROCm (HIP) build of PyTorch; devices use the 'cuda' device type."
    hip = True


# ----------------------------------------------------------------------------- Apple MPS
class MpsBackend(Backend):
    name = "mps"
    device_type = "mps"
    display_name = "Apple MPS"
    description = "Apple silicon and AMD GPUs on macOS through Metal Performance Shaders."

    def is_available(self) -> bool:
        try:
            return bool(torch.backends.mps.is_available())
        except Exception:
            return False

    def unavailable_reason(self) -> str:
        try:
            built = torch.backends.mps.is_built()
        except Exception:
            built = False
        return "MPS needs macOS 12.3+ with a Metal GPU" if built else "the installed PyTorch has no MPS support"

    def device_count(self) -> int:
        if not self.is_available():
            return 0
        fn = getattr(torch.mps, "device_count", None)
        return int(fn()) if fn else 1

    def device_name(self, index: int = 0) -> str:
        return "Apple MPS"

    def memory_info(self, index: int = 0) -> dict[str, Any]:
        mps = torch.mps
        total = mps.recommended_max_memory() if hasattr(mps, "recommended_max_memory") else None
        return {"total": total, "free": None, "allocated": int(mps.current_allocated_memory()),
                "reserved": int(mps.driver_allocated_memory())}

    def synchronize(self, index: int | None = None) -> None:
        torch.mps.synchronize()

    def seed(self, seed: int) -> None:
        torch.mps.manual_seed(seed)

    def empty_cache(self) -> None:
        torch.mps.empty_cache()

    def rng_state(self):
        return [torch.mps.get_rng_state()]

    def set_rng_state(self, states) -> None:
        torch.mps.set_rng_state(states[0])


# ----------------------------------------------------------------------------- Intel XPU
class XpuBackend(Backend):
    name = "xpu"
    device_type = "xpu"
    display_name = "Intel XPU"
    description = "Intel GPUs through an XPU build of PyTorch."

    def _mod(self):
        return getattr(torch, "xpu", None)

    def is_available(self) -> bool:
        try:
            m = self._mod()
            return bool(m is not None and m.is_available() and m.device_count() > 0)
        except Exception:
            return False

    def device_count(self) -> int:
        return int(self._mod().device_count()) if self.is_available() else 0

    def device_name(self, index: int = 0) -> str:
        return self._mod().get_device_name(index)

    def device_info(self, index: int = 0) -> dict[str, Any]:
        p = self._mod().get_device_properties(index)
        return {"name": getattr(p, "name", self.device_name(index)),
                "total_memory": getattr(p, "total_memory", None), "driver_version": getattr(p, "driver_version", None)}

    def memory_info(self, index: int = 0) -> dict[str, Any]:
        m = self._mod()
        try:
            free, total = m.mem_get_info(index)
        except Exception:
            free, total = None, getattr(m.get_device_properties(index), "total_memory", None)
        return {"total": total, "free": free, "allocated": int(m.memory_allocated(index)),
                "reserved": int(m.memory_reserved(index))}

    def synchronize(self, index: int | None = None) -> None:
        self._mod().synchronize(index)

    def seed(self, seed: int) -> None:
        self._mod().manual_seed_all(seed)

    def empty_cache(self) -> None:
        self._mod().empty_cache()

    def rng_state(self):
        return list(self._mod().get_rng_state_all())

    def set_rng_state(self, states) -> None:
        self._mod().set_rng_state_all(list(states)[: self.device_count()])

    def pin_memory_supported(self) -> bool:
        return self.is_available()


# ----------------------------------------------------------------------------- registry
@dataclass
class Selection:
    device: torch.device
    backend: str
    index: int
    requested: str
    fell_back: bool = False
    reason: str = ""
    tried: list[dict] = field(default_factory=list)

    def describe(self) -> dict:
        return {"device": str(self.device), "backend": self.backend, "index": self.index,
                "requested": self.requested, "fell_back": self.fell_back, "reason": self.reason, "tried": self.tried}


class BackendRegistry:
    def __init__(self) -> None:
        self._backends: dict[str, Backend] = {}
        self._lock = threading.Lock()
        self._caps: dict[tuple[str, int], dict] = {}

    def register(self, backend: Backend, *, replace: bool = False) -> Backend:
        if not backend.name or not backend.device_type:
            raise ValueError("a backend needs a name and a device_type")
        with self._lock:
            if backend.name in self._backends and not replace:
                raise ValueError(f"backend {backend.name!r} is already registered")
            self._backends[backend.name] = backend
            self._caps = {k: v for k, v in self._caps.items() if k[0] != backend.name}
        return backend

    def unregister(self, name: str) -> None:
        with self._lock:
            self._backends.pop(name, None)
            self._caps = {k: v for k, v in self._caps.items() if k[0] != name}

    def names(self) -> list[str]:
        with self._lock:
            return list(self._backends)

    def get(self, name: str) -> Backend:
        with self._lock:
            b = self._backends.get(name)
        if b is None:
            raise NodeError(f"unknown backend {name!r}; registered: {', '.join(self.names())}")
        return b

    def all(self) -> list[Backend]:
        with self._lock:
            return list(self._backends.values())

    def available(self) -> list[Backend]:
        return [b for b in self.all() if _safe(b.is_available, False)]

    def for_device(self, device: torch.device | str) -> Backend:
        """The available backend whose devices have this torch device type."""
        dev = torch.device(device)
        matches = [b for b in self.all() if b.device_type == dev.type]
        for b in matches:
            if _safe(b.is_available, False):
                return b
        if matches:
            return matches[0]
        raise NodeError(f"no backend handles the device type {dev.type!r}")

    def parse(self, spec: str) -> tuple[Backend, int | None]:
        """A backend name or device string: 'cuda', 'rocm:1', 'cpu', 'mps:0'. Index None = choose."""
        text = (spec or "").strip().lower()
        if not text:
            raise NodeError("device is empty; use auto, a backend name or a device string such as cuda:0")
        name, _, idx = text.partition(":")
        index: int | None = None
        if idx:
            try:
                index = int(idx)
            except ValueError:
                raise NodeError(f"device {spec!r}: the index after ':' must be an integer") from None
            if index < 0:
                raise NodeError(f"device {spec!r}: the index must be >= 0")
        with self._lock:
            b = self._backends.get(name)
        if b is None or not _safe(b.is_available, False):
            # a torch device type such as "cuda" names the ROCm backend on a HIP build
            typed = [x for x in self.all() if x.device_type == name and _safe(x.is_available, False)]
            if typed:
                b = typed[0]
        if b is None:
            raise NodeError(f"unknown device {spec!r}; known backends: {', '.join(self.names())}")
        return b, index

    def pick_index(self, b: Backend) -> int:
        """Among several devices, the one with the most free memory when that is known, else the first."""
        n = b.device_count()
        if n <= 1:
            return 0
        best, best_free = 0, -1
        for i in range(n):
            free = _safe(lambda: b.memory_info(i).get("free"), None)
            if free is not None and free > best_free:
                best, best_free = i, free
        return best

    def resolve(self, request: str = "auto", preference: list[str] | tuple[str, ...] = (),
                fallback: str = "error") -> Selection:
        """Choose a device. ``request`` is 'auto', a backend name or a device string. ``fallback``:
        'error' raises a NodeError when the request cannot be met, 'cpu' returns the CPU with fell_back set."""
        request = (request or "auto").strip()
        tried: list[dict] = []
        candidates: list[tuple[Backend, int | None]]
        if request.lower() == "auto":
            order = [p.strip().lower() for p in preference if p.strip()] or self.names()
            candidates = [self.parse(p) for p in order]
        else:
            candidates = [self.parse(request)]
        for b, index in candidates:
            if not _safe(b.is_available, False):
                tried.append({"backend": b.name, "available": False, "reason": _safe(b.unavailable_reason, "")})
                continue
            count = _safe(b.device_count, 0)
            if index is not None and index >= count:
                tried.append({"backend": b.name, "available": True,
                              "reason": f"device index {index} requested, {count} device(s) present"})
                continue
            if count <= 0:
                tried.append({"backend": b.name, "available": True, "reason": "no devices"})
                continue
            i = self.pick_index(b) if index is None else index
            return Selection(b.device(i), b.name, i, request, tried=tried)
        why = "; ".join(f"{t['backend']}: {t['reason']}" for t in tried) or "nothing to try"
        if fallback == "cpu":
            cpu = self.get("cpu")
            return Selection(cpu.device(0), cpu.name, 0, request, fell_back=True,
                             reason=f"{request} is not usable ({why}); using the CPU as configured (fallback = cpu)",
                             tried=tried)
        raise NodeError(f"device {request!r} is not usable: {why}. Choose another device, or set fallback = cpu")

    def capabilities(self, b: Backend, index: int, refresh: bool = False) -> dict:
        key = (b.name, index)
        with self._lock:
            cached = None if refresh else self._caps.get(key)
        if cached is not None:
            return cached
        caps = b.capabilities(index)
        with self._lock:
            self._caps[key] = caps
        return caps

    def describe_device(self, b: Backend, index: int) -> dict:
        return {"device": str(b.device(index)), "backend": b.name, "index": index,
                "name": _safe(lambda: b.device_name(index), b.name)}


def _safe(fn, default):
    try:
        return fn()
    except Exception:
        return default


def default_registry() -> BackendRegistry:
    reg = BackendRegistry()
    for b in (CpuBackend(), CudaBackend(), RocmBackend(), MpsBackend(), XpuBackend()):
        reg.register(b)
    return reg


REGISTRY = default_registry()
DEFAULT_PREFERENCE = "cuda,rocm,mps,xpu,cpu"


def resolve_device(spec: str | None, what: str = "device") -> torch.device:
    """A torch device for an explicit device string, checked against the registry. No fallback."""
    if spec is None or not str(spec).strip():
        raise NodeError(f"{what} is empty")
    if str(spec).strip().lower() == "auto":
        return REGISTRY.resolve("auto", DEFAULT_PREFERENCE.split(","), "error").device
    b, index = REGISTRY.parse(str(spec))
    if not _safe(b.is_available, False):
        raise NodeError(f"{what} {spec!r}: the {b.name} backend is not available ({_safe(b.unavailable_reason, '')})")
    count = _safe(b.device_count, 0)
    i = REGISTRY.pick_index(b) if index is None else index
    if i >= count:
        raise NodeError(f"{what} {spec!r}: {b.name} has {count} device(s)")
    return b.device(i)
