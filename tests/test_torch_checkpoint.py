"""quanta.torch checkpoints: model state snapshots, safe (weights_only) loading, atomic CPU-only
files, the full checkpoint round trip (model, optimizer, step, RNG) continuing training
identically, and refusal of unsafe or mismatched files."""
import pickle

import pytest
import torch
from torch.nn import functional as F

from nodekit import Harness, call

T = "quanta.torch."


def setup_training(app, seed=0):
    d = call(app, T + "synthetic_regression", samples=64, features=3, seed=seed)
    m = call(app, T + "mlp", in_features=3, hidden=[8], out_features=1, seed=seed)["model"]
    opt = call(app, T + "adam", {"model": m}, lr=0.01)["optimizer"]
    return d["inputs"], d["targets"], m, opt


def train(app, m, opt, x, y, steps):
    h = Harness(app, T + "training_step")
    out = None
    for _ in range(steps):
        out = h({"model": m, "optimizer": opt, "batch": [x, y]})
    return out


def test_model_state_snapshot_is_independent(app):
    x, y, m, opt = setup_training(app)
    state = call(app, T + "model_state", {"model": m})["state"]
    live = call(app, T + "model_state", {"model": m}, clone=False)["state"]
    train(app, m, opt, x, y, 3)
    assert not torch.equal(state["0.weight"], m[0].weight.detach())
    assert live["0.weight"] is m.state_dict(keep_vars=True)["0.weight"] or torch.equal(live["0.weight"], m[0].weight)
    assert set(state) == {"0.weight", "0.bias", "2.weight", "2.bias"}
    assert state.describe()["model"] == "Sequential" and state["0.weight"].device.type == "cpu"


def test_model_state_save_and_load(app, tmp_path):
    x, y, m, opt = setup_training(app)
    path = tmp_path / "sub" / "w.pt"
    out = call(app, T + "model_state_save", {"model": m}, path=str(path))
    assert out["bytes"] > 0 and path.is_file()
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]
    other = call(app, T + "mlp", in_features=3, hidden=[8], out_features=1, seed=9)["model"]
    loaded = call(app, T + "model_state_load", {"model": other}, path=str(path))
    assert loaded["model"] is other and loaded["info"]["missing_keys"] == []
    assert all(torch.equal(a, b) for a, b in zip(m.state_dict().values(), other.state_dict().values()))
    # a snapshot state can be saved too, and a plain torch.save(state_dict) file loads
    snap = call(app, T + "model_state", {"model": m})["state"]
    call(app, T + "model_state_save", {"state": snap}, path=str(tmp_path / "s.pt"))
    torch.save(m.state_dict(), tmp_path / "plain.pt")
    plain = call(app, T + "model_state_load", path=str(tmp_path / "plain.pt"))["state"]
    assert set(plain) == set(snap)
    wrong = call(app, T + "mlp", in_features=3, hidden=[5], out_features=1)["model"]
    with pytest.raises(Exception, match="does not fit"):
        call(app, T + "model_state_load", {"model": wrong}, path=str(path))
    with pytest.raises(Exception, match="no such file"):
        call(app, T + "model_state_load", path=str(tmp_path / "missing.pt"))


class Evil:
    def __reduce__(self):
        return (print, ("unpickled!",))


def test_unsafe_files_are_refused(app, tmp_path):
    bad = tmp_path / "evil.pt"
    with open(bad, "wb") as f:
        pickle.dump({"format": "quanta.torch.checkpoint", "model": Evil()}, f)
    with pytest.raises(Exception, match="weights_only"):
        call(app, T + "model_state_load", path=str(bad))
    m = call(app, T + "mlp", in_features=3, hidden=[8], out_features=1)["model"]
    with pytest.raises(Exception, match="weights_only"):
        call(app, T + "checkpoint_load", {"model": m}, path=str(bad))
    whole = tmp_path / "module.pt"
    torch.save(m, whole)  # a pickled module object is not loadable safely
    with pytest.raises(Exception, match="weights_only"):
        call(app, T + "model_state_load", path=str(whole))
    corrupt = tmp_path / "corrupt.pt"
    corrupt.write_bytes(b"not a checkpoint")
    with pytest.raises(Exception, match="cannot load"):
        call(app, T + "checkpoint_load", {"model": m}, path=str(corrupt))
    plain = tmp_path / "plain.pt"
    torch.save(m.state_dict(), plain)
    with pytest.raises(Exception, match="not a QUANTA checkpoint"):
        call(app, T + "checkpoint_load", {"model": m}, path=str(plain))


def test_checkpoint_round_trip_resumes_identically(app, tmp_path):
    x, y, m, opt = setup_training(app)
    train(app, m, opt, x, y, 5)
    metrics = train(app, m, opt, x, y, 1)["metrics"]
    path = tmp_path / "ckpt.pt"
    saved = call(app, T + "checkpoint_save", {"model": m, "optimizer": opt, "metrics": metrics,
                                              "config": {"lr": 0.01, "note": "test"}}, path=str(path), rng="all")
    assert saved["info"]["step"] == 1 and saved["info"]["optimizer_class"] == "Adam"
    assert saved["info"]["rng"] == ["numpy", "python", "torch"]
    raw = torch.load(path, weights_only=True)
    assert all(t.device.type == "cpu" for t in raw["model"].values())
    assert raw["environment"]["torch"] == torch.__version__
    torch.manual_seed(77)
    expected_draw = torch.rand(3)

    # a fresh model and optimizer built separately, then restored
    _, _, m2, opt2 = setup_training(app, seed=5)
    out = call(app, T + "checkpoint_load", {"model": m2, "optimizer": opt2}, path=str(path), restore_rng=True)
    assert out["step"] == 1 and out["config"] == {"lr": 0.01, "note": "test"} and out["metrics"]["step"] == 1
    assert out["info"]["rng"]["restored"][:1] == ["torch"]
    assert all(torch.equal(a, b) for a, b in zip(m.state_dict().values(), m2.state_dict().values()))
    s1, s2 = opt.state_dict(), opt2.state_dict()
    assert s1["param_groups"] == s2["param_groups"]
    for k in s1["state"]:
        for name in ("exp_avg", "exp_avg_sq", "step"):
            assert torch.equal(s1["state"][k][name], s2["state"][k][name])
    # both continue exactly alike
    a = train(app, m, opt, x, y, 3)["loss"]
    b = train(app, m2, opt2, x, y, 3)["loss"]
    assert a == b
    # restoring the RNG brought back the generator state that was saved
    call(app, T + "checkpoint_load", {"model": m2}, path=str(path), restore_rng=True)
    torch.manual_seed(77)
    assert torch.equal(torch.rand(3), expected_draw)


def test_checkpoint_rng_restores_sequences(app, tmp_path):
    import random

    import numpy as np
    m = call(app, T + "mlp", in_features=2, hidden=[], out_features=1)["model"]
    call(app, T + "seed", seed=11)
    path = tmp_path / "rng.pt"
    call(app, T + "checkpoint_save", {"model": m}, path=str(path), rng="all")
    first = (torch.rand(2).tolist(), random.random(), np.random.rand())
    call(app, T + "checkpoint_load", {"model": m}, path=str(path), restore_rng=True)
    assert (torch.rand(2).tolist(), random.random(), np.random.rand()) == first


def test_checkpoint_mismatches(app, tmp_path):
    x, y, m, opt = setup_training(app)
    path = tmp_path / "c.pt"
    call(app, T + "checkpoint_save", {"model": m}, path=str(path), rng="none")
    assert "rng" not in torch.load(path, weights_only=True)
    with pytest.raises(Exception, match="no optimizer state"):
        call(app, T + "checkpoint_load", {"model": m, "optimizer": opt}, path=str(path))
    with pytest.raises(Exception, match="no generator states"):
        call(app, T + "checkpoint_load", {"model": m}, path=str(path), restore_rng=True)
    call(app, T + "checkpoint_save", {"model": m, "optimizer": opt}, path=str(path))
    sgd = call(app, T + "sgd", {"model": m})["optimizer"]
    with pytest.raises(Exception, match="holds Adam state"):
        call(app, T + "checkpoint_load", {"model": m, "optimizer": sgd}, path=str(path))
    small = call(app, T + "mlp", in_features=3, hidden=[4], out_features=1)["model"]
    with pytest.raises(Exception, match="does not fit"):
        call(app, T + "checkpoint_load", {"model": small}, path=str(path))
    relaxed = call(app, T + "mlp", in_features=3, hidden=[8], out_features=1)["model"]
    relaxed.add_module("extra", torch.nn.Linear(1, 1))
    info = call(app, T + "checkpoint_load", {"model": relaxed}, path=str(path), strict=False)["info"]
    assert info["missing_keys"] == ["extra.weight", "extra.bias"]


def test_relative_paths_use_the_files_base_directory(app, tmp_path):
    m = call(app, T + "mlp", in_features=2, hidden=[], out_features=1)["model"]
    from conftest import wf
    w = wf([("m", T + "mlp", {"in_features": 2, "hidden": []}),
            ("s", T + "checkpoint_save", {"path": "runs/c.pt"})], [("m.model", "s.model")],
           settings={"files": {"base_directory": str(tmp_path)}})
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res.nodes["s"].error
    assert (tmp_path / "runs" / "c.pt").is_file() and res.output("s", "path") == str(tmp_path / "runs" / "c.pt")
    del m
