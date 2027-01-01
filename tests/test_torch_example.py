"""workflows/example-torch-verification.json: the shipped PyTorch example runs end to end on the
CPU, the loss falls, every epoch's checkpoint restores a model with exactly the trained loss,
and the run is reproducible."""
import json

import pytest
import torch

from quanta.graph import load_workflow

from conftest import ROOT

NAME = "example-torch-verification"
PATH = ROOT / "workflows" / f"{NAME}.json"


def run(app, tmp_path, **params):
    w = load_workflow(PATH)
    w.settings.setdefault("files", {})["base_directory"] = str(tmp_path)
    for node_id, values in params.items():
        next(n for n in w.nodes if n.id == node_id).parameters.update(values)
    assert app.validate(w).ok
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", {k: n.error for k, n in res.nodes.items() if n.error}
    return res


def test_example_file_format():
    d = json.loads(PATH.read_text(encoding="utf-8"))
    assert d["id"] == NAME and d["name"] and d["description"]
    assert set(d["requirements"]["extensions"]) == {"quanta.torch", "quanta.timing", "quanta.visualization"}
    device = next(n for n in d["nodes"] if n["id"] == "device")
    assert device["parameters"]["device"] == "cpu" and device["parameters"]["fallback"] == "error"


def test_example_trains_checkpoints_and_restores(app, tmp_path):
    res = run(app, tmp_path)
    assert res.mode == "deterministic"
    m = res.output("train", "metrics")
    assert m.epoch == 40 and m.step == 320 and m.samples == 40 * 256
    assert m.loss < m.initial_loss / 100 and res.nodes["train"].executions == 40
    assert res.output("device", "device") == "cpu" and not res.output("device", "fell_back")
    # each epoch: the checkpoint reloaded into a separately built model gives exactly the same loss
    assert res.nodes["check"].executions == 40 and res.output("check", "equal")
    assert res.output("check", "max_abs_diff") == 0.0
    assert res.output("loss_trained", "value") == res.output("loss_restored", "value") < 0.01
    ckpt = tmp_path / "torch-example" / "checkpoint.pt"
    raw = torch.load(ckpt, weights_only=True)
    assert raw["step"] == 320 and raw["epoch"] == 40 and raw["optimizer_class"] == "Adam" and "torch" in raw["rng"]
    assert res.output("load", "step") == 320
    series = res.displays["plot"]["data"]["series"][0]["y"]
    assert len(series) == 40 and series[-1] < series[0] / 20
    assert not list(ckpt.parent.glob("*.tmp"))


def test_example_is_reproducible(app, tmp_path):
    a = run(app, tmp_path / "a").output("train", "metrics")
    b = run(app, tmp_path / "b").output("train", "metrics")
    assert (a.loss, a.initial_loss, a.min_loss) == (b.loss, b.initial_loss, b.min_loss)


def test_example_refuses_an_unavailable_device_without_fallback(app, tmp_path):
    if torch.cuda.is_available():
        pytest.skip("CUDA is available here")
    w = load_workflow(PATH)
    w.settings.setdefault("files", {})["base_directory"] = str(tmp_path)
    next(n for n in w.nodes if n.id == "device").parameters["device"] = "cuda"
    res = app.run_sync(w, retain_all=True)
    assert res.status == "failed" and "device" in res.failed_nodes
    assert "fallback = cpu" in res.nodes["device"].error


@pytest.mark.skipif(not torch.cuda.is_available(), reason="needs CUDA or ROCm")
def test_example_on_cuda(app, tmp_path):
    res = run(app, tmp_path, device={"device": "cuda"})
    assert res.output("device", "device").startswith("cuda") and res.output("check", "equal")
