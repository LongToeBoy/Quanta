"""quanta.torch devices: the backend registry (with a fake backend), explicit selection, CPU
fallback that is always reported, capability probes and placement. Accelerator tests run only
where the hardware exists."""
import sys

import pytest
import torch

from nodekit import Harness, call

T = "quanta.torch."
HAS_CUDA = torch.cuda.is_available()
HAS_MPS = getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available()


def backends(app):
    return sys.modules[app.nodes.get(T + "device_selector").__module__].backends


@pytest.fixture
def fake(app):
    """A registered backend on torch's 'meta' device: two devices, the second with more free memory."""
    mod = backends(app)

    class Fake(mod.Backend):
        name, device_type, display_name = "fake", "meta", "Fake accelerator"
        available = True

        def is_available(self):
            return self.available

        def unavailable_reason(self):
            return "fake driver missing"

        def device_count(self):
            return 2

        def memory_info(self, index=0):
            return {"total": 100, "free": 10 if index == 0 else 90, "allocated": 0}

    b = mod.REGISTRY.register(Fake())
    yield b
    mod.REGISTRY.unregister("fake")


def test_cpu_is_always_listed(app):
    out = call(app, T + "available_devices")
    assert out["count"] >= 1 and out["devices"][0]["device"] == "cpu"
    names = [b["name"] for b in out["backends"]]
    assert names[:5] == ["cpu", "cuda", "rocm", "mps", "xpu"]
    unavailable = [b for b in out["backends"] if not b["available"]]
    assert all(b["reason"] for b in unavailable)
    assert out["accelerated"] == any(b["available"] for b in out["backends"] if b["name"] != "cpu")


def test_explicit_cpu_and_default(app):
    out = call(app, T + "device_selector")
    assert out["device"] == "cpu" and out["backend"] == "cpu" and not out["fell_back"]
    info = call(app, T + "device_info", device="cpu")
    assert info["backend"] == "cpu" and info["info"]["torch_version"] == torch.__version__
    mem = call(app, T + "device_memory", device="cpu")
    assert mem["memory"]["backend"] == "cpu"


@pytest.mark.skipif(HAS_CUDA, reason="needs a machine without CUDA")
def test_unavailable_request_fails_or_falls_back_visibly(app):
    with pytest.raises(Exception, match="not usable.*fallback = cpu"):
        call(app, T + "device_selector", device="cuda")
    h = Harness(app, T + "device_selector", device="cuda:0", fallback="cpu")
    out = h()
    assert out["device"] == "cpu" and out["fell_back"] and "cuda" in out["reason"]
    assert h.counters.get("cpu_fallback") == 1
    with pytest.raises(Exception, match="not available"):
        call(app, T + "tensor_to_device", {"tensor": torch.zeros(2)}, device="cuda")


def test_bad_device_strings(app):
    for spec, msg in [("warp", "unknown device"), ("cpu:x", "integer"), ("cpu:-1", ">= 0"), ("cpu:3", "not usable")]:
        with pytest.raises(Exception, match=msg):
            call(app, T + "device_selector", device=spec)


def test_fake_backend_registry(app, fake):
    mod = backends(app)
    assert "fake" in mod.REGISTRY.names()
    with pytest.raises(ValueError, match="already registered"):
        mod.REGISTRY.register(type(fake)())
    # auto follows the preference and picks the device with the most free memory
    out = call(app, T + "device_selector", device="auto", preference="fake,cpu")
    assert out["device"] == "meta:1" and out["backend"] == "fake" and not out["fell_back"]
    assert call(app, T + "device_selector", device="fake:0")["device"] == "meta:0"
    names = [d["device"] for d in call(app, T + "available_devices")["devices"]]
    assert "meta:0" in names and "meta:1" in names
    assert call(app, T + "device_memory", device="fake:1")["free"] == 90
    # an unavailable backend is skipped by auto, refused when explicit, reported on fallback
    fake.available = False
    out = call(app, T + "device_selector", device="auto", preference="fake,cpu")
    assert out["device"] == "cpu" and not out["fell_back"]
    assert "fake driver missing" in str(out["info"]["tried"])
    with pytest.raises(Exception, match="fake driver missing"):
        call(app, T + "device_selector", device="fake")
    out = call(app, T + "device_selector", device="fake", fallback="cpu")
    assert out["fell_back"] and "fake driver missing" in out["reason"]
    mod.REGISTRY.unregister("fake")
    with pytest.raises(Exception, match="unknown device"):
        call(app, T + "device_selector", device="fake")


def test_fake_backend_placement(app, fake):
    t = call(app, T + "tensor_to_device", {"tensor": torch.ones(3, 2)}, device="fake:0")
    assert t["moved"] and t["tensor"].device.type == "meta" and t["tensor"].shape == (3, 2)
    model = call(app, T + "mlp", in_features=2, hidden=[4], out_features=1)["model"]
    out = call(app, T + "model_to_device", {"model": model}, device="fake:0")
    assert out["device"] == "meta:0" or out["device"] == "meta"
    y = call(app, T + "forward", {"model": model, "input": t["tensor"]})["output"]
    assert y.device.type == "meta" and y.shape == (3, 1)
    with pytest.raises(Exception, match="meta"):
        call(app, T + "forward", {"model": model, "input": torch.ones(3, 2)})
    moved = call(app, T + "forward", {"model": model, "input": torch.ones(3, 2)}, device_check="move_input")
    assert moved["output"].device.type == "meta"


def test_cpu_capabilities(app):
    out = call(app, T + "capabilities", device="cpu")
    assert "float32" in out["precisions"] and "float64" in out["precisions"]
    caps = out["capabilities"]
    assert caps["dtypes"]["float32"]["tensor"] and caps["dtypes"]["float32"]["matmul"]
    assert isinstance(out["autocast"], list)
    assert call(app, T + "capabilities", device="cpu")["capabilities"] == caps  # cached


def test_tensor_to_device_passthrough(app):
    t = torch.ones(2)
    out = call(app, T + "tensor_to_device", {"tensor": t}, device="cpu")
    assert out["tensor"] is t and not out["moved"]


def test_model_to_device_casts(app):
    model = call(app, T + "mlp", in_features=2, hidden=[3], out_features=1)["model"]
    out = call(app, T + "model_to_device", {"model": model}, device="cpu", dtype="float64")
    assert out["model"] is model and all(p.dtype == torch.float64 for p in model.parameters())


@pytest.mark.skipif(not HAS_CUDA, reason="needs CUDA or ROCm")
def test_cuda_round_trip(app):
    dev = call(app, T + "device_selector", device="auto")["device"]
    assert dev.startswith("cuda")
    t = call(app, T + "tensor_to_device", {"tensor": torch.ones(4)}, device=dev)["tensor"]
    assert t.is_cuda
    back = call(app, T + "tensor_to_device", {"tensor": t}, device="cpu")["tensor"]
    assert torch.equal(back, torch.ones(4))
    assert call(app, T + "device_memory", device=dev)["total"] > 0


@pytest.mark.skipif(not HAS_MPS, reason="needs Apple MPS")
def test_mps_round_trip(app):
    t = call(app, T + "tensor_to_device", {"tensor": torch.ones(4)}, device="mps")["tensor"]
    assert t.device.type == "mps"
    assert "float64" not in call(app, T + "capabilities", device="mps")["precisions"]
