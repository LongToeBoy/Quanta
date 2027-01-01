"""quanta.torch models: the MLP builder (seeded, global RNG untouched), inspection, train/eval
mode, and the forward pass in each gradient mode, with autocast and device checks."""
import pytest
import torch
from torch import nn

from nodekit import call

T = "quanta.torch."


def mlp(app, **kw):
    return call(app, T + "mlp", **{"in_features": 3, "hidden": [8], "out_features": 2, **kw})


def test_mlp_builder_is_seeded_and_isolated(app):
    torch.manual_seed(123)
    before = torch.random.get_rng_state()
    a, b = mlp(app, seed=1), mlp(app, seed=1)
    assert torch.equal(torch.random.get_rng_state(), before)  # the global generator is neither used nor reseeded
    assert a["parameters"] == 3 * 8 + 8 + 8 * 2 + 2
    assert all(torch.equal(p, q) for p, q in zip(a["model"].parameters(), b["model"].parameters()))
    torch.manual_seed(1)  # the same values as PyTorch's default initialization after manual_seed
    ref = nn.Sequential(nn.Linear(3, 8), nn.ReLU(), nn.Linear(8, 2))
    assert all(torch.equal(p, q) for p, q in zip(ref.parameters(), a["model"].parameters()))
    c = mlp(app, seed=2)["model"]
    assert not torch.equal(next(c.parameters()), next(a["model"].parameters()))
    deep = mlp(app, hidden=[4, 4], activation="tanh", dropout=0.1, dtype="float64")["model"]
    assert isinstance(deep[1], nn.Tanh) and isinstance(deep[2], nn.Dropout)
    assert next(deep.parameters()).dtype == torch.float64
    linear = mlp(app, hidden=[])["model"]
    assert len(linear) == 1 and isinstance(linear[0], nn.Linear)
    with pytest.raises(Exception, match="positive integers"):
        mlp(app, hidden=[0])


def test_model_and_parameter_info(app):
    m = mlp(app)["model"]
    info = call(app, T + "model_info", {"model": m})
    assert info["parameters"] == info["trainable"] == 50 and info["device"] == "cpu"
    assert info["info"]["nbytes"] == 200 and "Linear" in info["summary"]
    rows = call(app, T + "parameter_info", {"model": m})
    assert rows["count"] == 4 and rows["parameters"][0]["name"] == "0.weight" and "grad_norm" not in rows
    m(torch.ones(1, 3)).sum().backward()
    rows = call(app, T + "parameter_info", {"model": m})
    assert rows["grad_norm"] > 0 and all(r["has_grad"] for r in rows["parameters"])
    m[0].weight.requires_grad_(False)
    assert call(app, T + "model_info", {"model": m})["trainable"] == 50 - 24


def test_train_and_eval_mode(app):
    m = mlp(app, dropout=0.5)["model"]
    out = call(app, T + "eval_mode", {"model": m})
    assert out["model"] is m and not out["training"] and not m.training
    x = torch.ones(4, 3)
    assert torch.equal(m(x), m(x))  # dropout off
    assert call(app, T + "train_mode", {"model": m})["training"] and m.training


@pytest.mark.parametrize("mode, graph", [("enabled", True), ("no_grad", False), ("inference_mode", False)])
def test_forward_gradient_modes(app, mode, graph):
    m = mlp(app)["model"]
    y = call(app, T + "forward", {"model": m, "input": torch.randn(5, 3)}, grad=mode)["output"]
    assert y.shape == (5, 2) and y.requires_grad is graph and (y.grad_fn is not None) is graph
    assert y.is_inference() is (mode == "inference_mode")
    if graph:
        call(app, T + "backward", {"loss": y.sum()})
        assert all(p.grad is not None for p in m.parameters())
    else:
        with pytest.raises(Exception):
            call(app, T + "backward", {"loss": y.sum()})


def test_forward_autocast_on_cpu(app):
    m = mlp(app)["model"]
    autocast = call(app, T + "capabilities", device="cpu")["autocast"]
    if "bfloat16" in autocast:
        y = call(app, T + "forward", {"model": m, "input": torch.randn(2, 3)}, autocast="bfloat16")["output"]
        assert y.dtype == torch.bfloat16
    for precision in ("float16", "bfloat16"):
        if precision not in autocast:
            with pytest.raises(Exception, match="not supported"):
                call(app, T + "forward", {"model": m, "input": torch.randn(2, 3)}, autocast=precision)


def test_forward_errors_and_tuple_outputs(app):
    m = mlp(app)["model"]
    with pytest.raises(Exception, match="forward failed"):
        call(app, T + "forward", {"model": m, "input": torch.randn(2, 5)})

    class Two(nn.Module):
        def forward(self, x):
            return x * 2, x + 1

    out = call(app, T + "forward", {"model": Two(), "input": torch.ones(2)})
    assert out["output"].tolist() == [2.0, 2.0] and len(out["outputs"]) == 2
    with pytest.raises(Exception, match="expected a torch.nn.Module"):
        call(app, T + "forward", {"model": "m", "input": torch.ones(2)})
