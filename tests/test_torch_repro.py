"""quanta.torch reproducibility: global seeding, deterministic mode (restored at run end),
training configuration metadata, and that the same seeds give bit-identical training on the CPU."""
import random

import numpy as np
import torch

from conftest import wf
from nodekit import Harness, call

T = "quanta.torch."


def test_seed_sets_every_generator(app):
    out = call(app, T + "seed", seed=5)
    assert out["seed"] == 5 and {"torch", "cpu", "python", "numpy"} <= set(out["seeded"])
    a = (torch.rand(2).tolist(), random.random(), np.random.rand())
    call(app, T + "seed", seed=5)
    assert (torch.rand(2).tolist(), random.random(), np.random.rand()) == a
    only = call(app, T + "seed", seed=5, python=False, numpy=False)["seeded"]
    assert "python" not in only and "numpy" not in only


def test_deterministic_mode_is_restored(app):
    before = torch.are_deterministic_algorithms_enabled()
    h = Harness(app, T + "deterministic", warn_only=True)
    s = h()["settings"]
    assert s["deterministic_algorithms"] and s["warn_only"] and s["cudnn_deterministic"] and not s["cudnn_benchmark"]
    assert torch.are_deterministic_algorithms_enabled()
    h.close()
    assert torch.are_deterministic_algorithms_enabled() == before
    w = wf([("d", T + "deterministic", {})], [])
    res = app.run_sync(w, retain_all=True)
    assert res.output("d", "settings")["deterministic_algorithms"]
    assert torch.are_deterministic_algorithms_enabled() == before


def test_training_config(app):
    out = call(app, T + "training_config", {"device": "cpu", "seed": 3, "extra": {"batch": 8}},
               config={"lr": 0.1})["config"]
    assert out["lr"] == 0.1 and out["batch"] == 8 and out["device"] == "cpu" and out["seed"] == 3
    assert out["environment"]["torch"] == torch.__version__ and "cpu" in out["environment"]["backends"]
    assert "deterministic_algorithms" in out["deterministic"]
    assert type(out["environment"]["torch"]) is str


def _train_once(app, shuffle_seed):
    d = call(app, T + "synthetic_regression", samples=96, features=3, seed=1)
    ds = call(app, T + "tensor_dataset", {"inputs": d["inputs"], "targets": d["targets"]})["dataset"]
    dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=16, shuffle=True, seed=shuffle_seed)["loader"]
    m = call(app, T + "mlp", in_features=3, hidden=[8], out_features=1, dropout=0.2, seed=2)["model"]
    opt = call(app, T + "adamw", {"model": m}, lr=0.01)["optimizer"]
    call(app, T + "seed", seed=0)  # dropout draws from the global generator
    h = Harness(app, T + "training_step")
    losses = [h({"model": m, "optimizer": opt, "loader": dl})["loss"] for _ in range(3)]
    return losses, [p.detach().clone() for p in m.parameters()]


def test_same_seeds_train_bit_identically_on_cpu(app):
    a_losses, a_params = _train_once(app, 4)
    b_losses, b_params = _train_once(app, 4)
    assert a_losses == b_losses and all(torch.equal(x, y) for x, y in zip(a_params, b_params))
    c_losses, _ = _train_once(app, 5)
    assert c_losses != a_losses
