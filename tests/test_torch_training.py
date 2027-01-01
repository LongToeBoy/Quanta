"""quanta.torch training: optimizers, losses against their definitions, backward and gradient
clipping, metrics, the generic Training Step (loss decreases, loader mode, non-finite losses),
overlapping-update locks and cancellation between steps."""
import asyncio
import math
import threading
import time

import pytest
import torch
from torch.nn import functional as F

from conftest import wf
from nodekit import Harness, call

T = "quanta.torch."


def problem(app, samples=128, seed=0):
    d = call(app, T + "synthetic_regression", samples=samples, features=4, outputs=1, noise=0.01, seed=seed)
    m = call(app, T + "mlp", in_features=4, hidden=[16], out_features=1, seed=seed)["model"]
    return d["inputs"], d["targets"], m


def test_optimizers(app):
    _, _, m = problem(app)
    adam = call(app, T + "adam", {"model": m}, lr=0.01, beta1=0.8)["optimizer"]
    assert isinstance(adam, torch.optim.Adam) and adam.param_groups[0]["betas"] == (0.8, 0.999)
    assert isinstance(call(app, T + "adamw", {"model": m})["optimizer"], torch.optim.AdamW)
    sgd = call(app, T + "sgd", {"model": m}, lr=0.1, momentum=0.9, nesterov=True)["optimizer"]
    assert sgd.param_groups[0]["nesterov"]
    info = call(app, T + "lr_info", {"optimizer": sgd})
    assert info["lr"] == 0.1 and info["groups"][0]["parameters"] == 4
    with pytest.raises(Exception, match="Nesterov"):
        call(app, T + "sgd", {"model": m}, nesterov=True)
    for p in m.parameters():
        p.requires_grad_(False)
    with pytest.raises(Exception, match="no trainable parameters"):
        call(app, T + "adam", {"model": m})


def test_losses_match_definitions(app):
    g = torch.Generator().manual_seed(0)
    a, b = torch.randn(6, 2, generator=g), torch.randn(6, 2, generator=g)
    assert call(app, T + "mse_loss", {"prediction": a, "target": b})["value"] == pytest.approx(F.mse_loss(a, b).item())
    assert call(app, T + "mae_loss", {"prediction": a, "target": b})["value"] == pytest.approx(F.l1_loss(a, b).item())
    none = call(app, T + "mse_loss", {"prediction": a, "target": b}, reduction="none")
    assert none["loss"].shape == (6, 2) and "value" not in none
    logits, labels = torch.randn(5, 3, generator=g), torch.tensor([0, 2, 1, 1, 0])
    ce = call(app, T + "cross_entropy_loss", {"prediction": logits, "target": labels}, label_smoothing=0.1)
    assert ce["value"] == pytest.approx(F.cross_entropy(logits, labels, label_smoothing=0.1).item())
    t01 = (b > 0).float()
    bce = call(app, T + "bce_loss", {"prediction": a, "target": t01})["value"]
    assert bce == pytest.approx(F.binary_cross_entropy_with_logits(a, t01).item())
    prob = call(app, T + "bce_loss", {"prediction": torch.sigmoid(a), "target": t01}, with_logits=False)["value"]
    assert prob == pytest.approx(bce, rel=1e-5)
    # pinball: median loss is half the absolute error; several quantiles use the last dimension
    q = call(app, T + "quantile_loss", {"prediction": a, "target": b}, quantiles=0.5)["value"]
    assert q == pytest.approx(0.5 * F.l1_loss(a, b).item())
    y = torch.zeros(4)
    pred = torch.tensor([[1.0, -1.0]] * 4)
    multi = call(app, T + "quantile_loss", {"prediction": pred, "target": y}, quantiles=[0.1, 0.9])["value"]
    assert multi == pytest.approx((0.9 * 1 + 0.9 * 1) / 2)
    with pytest.raises(Exception, match="shape"):
        call(app, T + "mse_loss", {"prediction": a, "target": b[:, :1]})
    with pytest.raises(Exception, match="between 0 and 1"):
        call(app, T + "quantile_loss", {"prediction": a, "target": b}, quantiles=[1.5])


def test_manual_step_gradients_flow(app):
    x, y, m = problem(app)
    opt = call(app, T + "sgd", {"model": m}, lr=0.05)["optimizer"]
    with pytest.raises(Exception, match="run Backward"):
        call(app, T + "optimizer_step", {"optimizer": opt})
    before = [p.detach().clone() for p in m.parameters()]
    pred = call(app, T + "forward", {"model": m, "input": x})["output"]
    loss = call(app, T + "mse_loss", {"prediction": pred, "target": y})["loss"]
    v0 = call(app, T + "backward", {"loss": loss})["value"]
    assert all(p.grad is not None and p.grad.abs().sum() > 0 for p in m.parameters())
    clip = call(app, T + "clip_gradients", {"model": m}, max_norm=0.5)
    assert clip["grad_norm"] > 0.5
    total = torch.linalg.vector_norm(torch.stack([p.grad.norm() for p in m.parameters()]))
    assert total.item() == pytest.approx(0.5, rel=1e-4)
    assert call(app, T + "optimizer_step", {"optimizer": opt})["lr"] == 0.05
    assert all(not torch.equal(a, b) for a, b in zip(before, m.parameters()))
    call(app, T + "zero_grad", {"optimizer": opt})
    assert all(p.grad is None for p in m.parameters())
    pred = call(app, T + "forward", {"model": m, "input": x})["output"]
    assert call(app, T + "mse_loss", {"prediction": pred, "target": y})["value"] < v0
    with pytest.raises(Exception, match="no_grad"):
        call(app, T + "backward", {"loss": loss.detach()})
    with pytest.raises(Exception, match="scalar"):
        call(app, T + "backward", {"loss": pred})


def test_clip_by_value(app):
    x, y, m = problem(app)
    F.mse_loss(m(x), y * 100).backward()
    call(app, T + "clip_gradients", {"model": m}, mode="value", max_norm=0.01)
    assert max(p.grad.abs().max().item() for p in m.parameters()) <= 0.01 + 1e-9


def test_training_step_loss_decreases(app):
    x, y, m = problem(app)
    opt = call(app, T + "adam", {"model": m}, lr=0.01)["optimizer"]
    h = Harness(app, T + "training_step", window=5)
    losses = [h({"model": m, "optimizer": opt, "batch": [x, y]})["loss"] for _ in range(200)]
    assert losses[-1] < 0.1 * losses[0]
    out = h({"model": m, "optimizer": opt, "inputs": x, "targets": y})
    met = out["metrics"]
    assert out["step"] == met.step == 201 and met.initial_loss == losses[0] and met.min_loss <= met.loss
    assert met.samples == 201 * 128 and met.samples_per_second > 0 and met.lr == 0.01
    assert met.mean_loss == pytest.approx((sum(losses[-4:]) + met.loss) / 5)
    assert out["grad_norm"] > 0 and out["model"] is m and out["optimizer"] is opt


def test_training_step_with_loader_and_custom_loss(app):
    x, y, m = problem(app, samples=100)
    ds = call(app, T + "tensor_dataset", {"inputs": x, "targets": y})["dataset"]
    dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=16, shuffle=True, seed=1)["loader"]
    opt = call(app, T + "sgd", {"model": m}, lr=0.05)["optimizer"]
    h = Harness(app, T + "training_step", loss="mae", clip_norm=1.0)
    first = h({"model": m, "optimizer": opt, "loader": dl})
    assert first["step"] == 7 and first["metrics"].epoch == 1 and first["metrics"].samples == 100
    assert first["grad_norm"] is not None
    for _ in range(20):
        last = h({"model": m, "optimizer": opt, "loader": dl})
    assert last["metrics"].epoch == 21 and last["loss"] < first["metrics"].initial_loss
    capped = Harness(app, T + "training_step", max_steps=3)({"model": m, "optimizer": opt, "loader": dl})
    assert capped["step"] == 3 and capped["metrics"].epoch == 0
    calls = []

    def huber(a, b):
        calls.append(a.shape)
        return F.huber_loss(a, b)

    out = call(app, T + "training_step", {"model": m, "optimizer": opt, "inputs": x, "targets": y, "loss_fn": huber})
    assert calls == [(100, 1)] and out["loss"] == pytest.approx(F.huber_loss(m(x), y).item(), rel=0.2)


def test_training_step_errors_and_nonfinite(app):
    x, y, m = problem(app)
    _, _, other = problem(app, seed=3)
    opt = call(app, T + "sgd", {"model": m})["optimizer"]
    with pytest.raises(Exception, match="does not hold any parameter"):
        call(app, T + "training_step", {"model": other, "optimizer": opt, "batch": [x, y]})
    idle = Harness(app, T + "training_step")
    assert idle({"model": m, "optimizer": opt}) is None and idle.counters["no_batch"] == 1
    with pytest.raises(Exception, match="shape"):
        call(app, T + "training_step", {"model": m, "optimizer": opt, "batch": [x, y[:, 0]]})
    bad = y.clone()
    bad[0] = math.nan
    before = [p.detach().clone() for p in m.parameters()]
    with pytest.raises(Exception, match="nan"):
        call(app, T + "training_step", {"model": m, "optimizer": opt, "batch": [x, bad]})
    out = call(app, T + "training_step", {"model": m, "optimizer": opt, "batch": [x, bad]}, nonfinite="skip")
    assert out["metrics"].skipped == 1 and "loss" not in out
    assert all(torch.equal(a, b) for a, b in zip(before, m.parameters()))  # no update from a NaN loss


def test_training_metrics_node(app):
    h = Harness(app, T + "training_metrics", window=2)
    opt = call(app, T + "sgd", {"model": problem(app)[2]}, lr=0.3)["optimizer"]
    for v in (4.0, 2.0, 1.0):
        out = h({"loss": torch.tensor(v), "batch": [torch.zeros(8, 2)], "optimizer": opt, "epoch": 1})
    m = out["metrics"]
    assert (m.step, m.loss, m.mean_loss, m.min_loss, m.initial_loss, m.samples, m.lr, m.epoch) == \
        (3, 1.0, 1.5, 1.0, 4.0, 24, 0.3, 1)
    assert h({"loss": 0.5})["step"] == 4
    with pytest.raises(Exception, match="one-element"):
        h({"loss": torch.ones(3)})


def test_overlapping_updates_are_refused_or_queued(app):
    x, y, m = problem(app)
    opt = call(app, T + "sgd", {"model": m})["optimizer"]
    entered, release = threading.Event(), threading.Event()

    def slow(a, b):
        entered.set()
        assert release.wait(10)
        return F.mse_loss(a, b)

    errors = []
    first = threading.Thread(target=lambda: call(app, T + "training_step",
                                                 {"model": m, "optimizer": opt, "batch": [x, y], "loss_fn": slow}))
    first.start()
    assert entered.wait(10)
    try:
        for node, inputs in [("training_step", {"model": m, "optimizer": opt, "batch": [x, y]}),
                             ("optimizer_step", {"optimizer": opt}), ("zero_grad", {"optimizer": opt}),
                             ("clip_gradients", {"model": m}), ("model_state", {"model": m}),
                             ("model_to_device", {"model": m})]:
            with pytest.raises(Exception, match="being updated"):
                call(app, T + node, inputs, require_grads=False) if node == "optimizer_step" \
                    else call(app, T + node, inputs)
        with pytest.raises(Exception, match="busy"):
            call(app, T + "training_step", {"model": m, "optimizer": opt, "batch": [x, y]}, when_busy="wait",
                 timeout=0.05)
        waited = {}
        second = threading.Thread(target=lambda: waited.update(call(
            app, T + "training_step", {"model": m, "optimizer": opt, "batch": [x, y]}, when_busy="wait")))
        second.start()
    finally:
        release.set()
    first.join(10)
    second.join(10)
    assert not errors and waited["step"] == 1


def test_cancellation_between_steps(app):
    x, y, m = problem(app, samples=200)
    dl = call(app, T + "dataloader", {"dataset": call(app, T + "tensor_dataset", {"inputs": x, "targets": y})["dataset"]},
              batch_size=10)["loader"]
    opt = call(app, T + "sgd", {"model": m})["optimizer"]
    h = Harness(app, T + "training_step")
    seen = []

    def loss(a, b):
        seen.append(1)
        if len(seen) == 3:
            h.node.cancel()  # what the engine calls when the run is cancelled
        return F.mse_loss(a, b)

    out = h({"model": m, "optimizer": opt, "loader": dl, "loss_fn": loss})
    assert out["step"] == 3 and len(seen) == 3 and h.counters["cancelled_between_steps"] == 1
    # the update lock is released after a cancelled activation
    assert call(app, T + "optimizer_step", {"optimizer": opt})["optimizer"] is opt


def test_cancelled_run_stops_a_long_training_activation(app):
    """A run cancelled in the middle of a long loader activation stops at the next step boundary."""
    w = wf([("d", T + "synthetic_regression", {"samples": 200000, "features": 4}),
            ("ds", T + "tensor_dataset", {}), ("dl", T + "dataloader", {"batch_size": 1}),
            ("m", T + "mlp", {"in_features": 4, "hidden": [64, 64]}), ("o", T + "sgd", {}),
            ("t", T + "training_step", {})],
           [("d.inputs", "ds.inputs"), ("d.targets", "ds.targets"), ("ds.dataset", "dl.dataset"),
            ("m.model", "o.model"), ("m.model", "t.model"), ("o.optimizer", "t.optimizer"), ("dl.loader", "t.loader")])

    async def scenario():
        run = app.prepare(w)
        task = asyncio.create_task(run.execute())
        await asyncio.sleep(1.5)
        started = time.perf_counter()
        run.cancel()
        res = await asyncio.wait_for(task, 30)
        await run.close()
        return res, time.perf_counter() - started

    res, stop = asyncio.run(scenario())
    assert res.status == "cancelled" and stop < 5
    assert res.nodes["t"].counters.get("cancelled_between_steps") == 1
