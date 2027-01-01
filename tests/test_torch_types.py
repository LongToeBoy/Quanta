"""quanta.torch: registration, custom types (validation, metadata, previews, serialization) and
palette placement."""
import numpy as np
import torch

from nodekit import call

T = "quanta.torch."
TYPES = ("tensor", "model", "optimizer", "dataset", "dataloader", "model_state", "metrics")


def torch_nodes(app):
    return {k: e.cls for k, e in app.nodes._entries.items() if e.owner == "quanta.torch"}


def test_extension_loads_with_all_nodes_and_types(app):
    nodes = torch_nodes(app)
    assert len(nodes) == 60
    for cls in nodes.values():
        assert cls.category.startswith("Machine Learning/PyTorch/"), cls.identifier
        assert cls.__doc__ and cls.display_name, cls.identifier
    for t in TYPES:
        assert app.types.get(T + t) is not None, t


def test_tensor_type(app):
    t = torch.arange(6.0).reshape(2, 3).requires_grad_(True)
    assert app.types.validate_value(T + "tensor", t)
    assert not app.types.validate_value(T + "tensor", np.zeros(3))
    info = app.types.inspect(T + "tensor", t)
    assert info["shape"] == [2, 3] and info["dtype"] == "float32" and info["device"] == "cpu"
    assert info["requires_grad"] and info["nbytes"] == 24
    text = app.types.preview(T + "tensor", t)["text"]
    assert text.startswith("tensor float32 (2, 3) on cpu requires_grad") and "5." in text
    td = app.types.get(T + "tensor")
    for v in (t, torch.tensor([1, 2], dtype=torch.int16), torch.ones(2, dtype=torch.bfloat16)):
        back = td.deserialize(td.serialize(v))
        assert back.dtype == v.dtype and torch.equal(back.detach().float(), v.detach().float())
    assert td.deserialize(td.serialize(t)).requires_grad


def test_model_optimizer_dataset_loader_types(app):
    model = call(app, T + "mlp", in_features=3, hidden=[5], out_features=2)["model"]
    info = app.types.inspect(T + "model", model)
    assert info["parameters"] == 3 * 5 + 5 + 5 * 2 + 2 and info["devices"] == ["cpu"] and info["training"]
    assert "Sequential" in app.types.preview(T + "model", model)["text"]
    opt = call(app, T + "adam", {"model": model}, lr=0.01)["optimizer"]
    assert app.types.inspect(T + "optimizer", opt)["lr"] == [0.01]
    ds = call(app, T + "tensor_dataset", {"inputs": torch.zeros(10, 3), "targets": torch.zeros(10, 2)})["dataset"]
    assert app.types.inspect(T + "dataset", ds)["length"] == 10
    dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=4)["loader"]
    meta = app.types.inspect(T + "dataloader", dl)
    assert meta["batches"] == 3 and meta["batch_size"] == 4 and meta["samples"] == 10
    assert not app.types.validate_value(T + "model", opt)


def test_model_state_and_metrics_types(app):
    model = call(app, T + "mlp", in_features=2, hidden=[3], out_features=1)["model"]
    state = call(app, T + "model_state", {"model": model})["state"]
    assert app.types.validate_value(T + "model_state", state)
    d = app.types.inspect(T + "model_state", state)
    assert d["entries"] == 4 and d["numel"] == 2 * 3 + 3 + 3 + 1 and d["devices"] == ["cpu"]
    td = app.types.get(T + "model_state")
    back = td.deserialize(td.serialize(state))
    assert list(back) == list(state) and all(torch.equal(back[k], state[k]) for k in state)
    # a plain state_dict mapping may be wired into model-state inputs
    assert app.types.check("core.dict", T + "model_state") is None
    x, y = torch.randn(8, 2), torch.randn(8, 1)
    opt = call(app, T + "sgd", {"model": model})["optimizer"]
    m = call(app, T + "training_step", {"model": model, "optimizer": opt, "inputs": x, "targets": y})["metrics"]
    assert app.types.validate_value(T + "metrics", m)
    assert app.types.inspect(T + "metrics", m)["step"] == 1
    assert app.types.preview(T + "metrics", m)["text"].startswith("step 1 epoch 0 loss ")
    mt = app.types.get(T + "metrics")
    assert mt.deserialize(mt.serialize(m)) == m
