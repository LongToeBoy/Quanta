"""quanta.torch data: synthetic data, datasets, loaders (seeded shuffling, pinned memory
reporting), subsets, and the event-driven batch iterator with its epochs, end, reset and
resource cleanup."""
import pytest
import torch

from nodekit import Harness, call

T = "quanta.torch."


def dataset(app, n=10, f=3):
    x = torch.arange(n * f, dtype=torch.float32).reshape(n, f)
    y = torch.arange(n, dtype=torch.float32).reshape(n, 1)
    return call(app, T + "tensor_dataset", {"inputs": x, "targets": y})["dataset"], x, y


def test_synthetic_regression_is_seeded(app):
    a = call(app, T + "synthetic_regression", samples=64, features=3, outputs=2, noise=0.0, seed=4)
    assert a["inputs"].shape == (64, 3) and a["targets"].shape == (64, 2) and a["inputs"].dtype == torch.float32
    expected = a["inputs"].double() @ a["weights"].double() + a["bias"].double()
    assert torch.allclose(expected.float(), a["targets"], atol=1e-5)
    b = call(app, T + "synthetic_regression", samples=64, features=3, outputs=2, noise=0.0, seed=4)
    assert torch.equal(a["inputs"], b["inputs"]) and torch.equal(a["targets"], b["targets"])
    c = call(app, T + "synthetic_regression", samples=64, features=3, outputs=2, seed=5)
    assert not torch.equal(a["inputs"], c["inputs"])


def test_tensor_dataset_references_rows(app):
    ds, x, y = dataset(app)
    out = call(app, T + "tensor_dataset", {"inputs": x, "targets": y})
    assert out["length"] == 10 and out["dataset"].tensors[0] is x
    assert call(app, T + "dataset_length", {"dataset": ds})["length"] == 10
    info = call(app, T + "dataset_info", {"dataset": ds})["info"]
    assert info["length"] == 10 and info["sample"][0]["tensor"] == [3] and info["sample"][1]["dtype"] == "float32"
    with pytest.raises(Exception, match="rows"):
        call(app, T + "tensor_dataset", {"inputs": x, "targets": torch.zeros(3)})
    with pytest.raises(Exception, match="sample"):
        call(app, T + "tensor_dataset", {"inputs": torch.tensor(1.0)})


def test_subset(app):
    ds, x, _ = dataset(app)
    s = call(app, T + "dataset_subset", {"dataset": ds}, start=2, stop=8, step=3)
    assert s["length"] == 2 and torch.equal(s["dataset"][1][0], x[5])
    s = call(app, T + "dataset_subset", {"dataset": ds, "indices": [0, -1]})
    assert s["length"] == 2 and torch.equal(s["dataset"][1][0], x[9])
    with pytest.raises(Exception, match="out of range"):
        call(app, T + "dataset_subset", {"dataset": ds}, indices=[10])


def test_loader_batches_and_seeded_shuffle(app):
    ds, x, _ = dataset(app)
    out = call(app, T + "dataloader", {"dataset": ds}, batch_size=4)
    assert out["batches"] == 3 and out["info"]["pin_memory_effective"] is False
    first = [b[1].flatten().tolist() for b in out["loader"]]
    assert first == [[0, 1, 2, 3], [4, 5, 6, 7], [8, 9]]
    assert call(app, T + "dataloader", {"dataset": ds}, batch_size=4, drop_last=True)["batches"] == 2

    def orders(seed):
        dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=10, shuffle=True, seed=seed)["loader"]
        return [next(iter(dl))[1].flatten().tolist() for _ in range(2)]

    a, b = orders(3), orders(3)
    assert a == b and a[0] != a[1] and sorted(a[0]) == list(range(10))
    assert orders(4) != a


def test_pin_memory_is_reported_not_silent(app):
    ds, _, _ = dataset(app)
    h = Harness(app, T + "dataloader", pin_memory="on")
    info = h({"dataset": ds})["info"]
    accel = any(b.pin_memory_supported() for b in
                __import__("sys").modules[app.nodes.get(T + "dataloader").__module__].backends.REGISTRY.available()
                if b.name != "cpu")
    assert info["pin_memory_requested"] == "on" and info["pin_memory_effective"] is accel


def test_batch_iterator_epochs_end_and_reset(app):
    ds, _, y = dataset(app)
    dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=4)["loader"]
    h = Harness(app, T + "batch_iterator", epochs=2)
    seen = []
    for _ in range(8):
        out = h({"loader": dl}, event="exec")
        if out and "targets" in out:
            seen.append((out["epoch"], out["index"], out["step"], out["size"], out["targets"][0, 0].item()))
    assert seen == [(0, 0, 0, 4, 0.0), (0, 1, 1, 4, 4.0), (0, 2, 2, 2, 8.0),
                    (1, 0, 3, 4, 0.0), (1, 1, 4, 4, 4.0), (1, 2, 5, 2, 8.0)]
    names = [n for n, _ in h.take()]
    assert names.count("ready") == 6 and names.count("epoch_end") == 2 and names.count("end") == 1
    assert h({"loader": dl}, event="exec") is None and h.counters["after_end"] >= 1
    assert not h.resources.items or all(r.closed for r in h.resources.items)
    h({"loader": dl}, event="reset")
    out = h({"loader": dl}, event="exec")
    assert out["epoch"] == 0 and out["step"] == 0
    h.close()


def test_batch_iterator_continuous_and_cleanup(app):
    ds, _, _ = dataset(app, n=4)
    dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=4)["loader"]
    h = Harness(app, T + "batch_iterator", continuous=True)
    epochs = [h({"loader": dl}, event="exec")["epoch"] for _ in range(5)]
    assert epochs == [0, 1, 2, 3, 4]
    assert not any(n == "end" for n, _ in h.take())
    cursors = h.resources.items
    assert len(cursors) == 1 and not cursors[0].closed
    h.close()
    assert cursors[0].closed and cursors[0].iterator is None


def test_batch_iterator_mapping_batches(app):
    class Rows(torch.utils.data.Dataset):
        def __len__(self):
            return 3

        def __getitem__(self, i):
            return {"x": torch.tensor([float(i)]), "label": i}

    dl = call(app, T + "dataloader", {"dataset": Rows()}, batch_size=2)["loader"]
    out = Harness(app, T + "batch_iterator")({"loader": dl}, event="exec")
    assert out["fields"]["x"].shape == (2, 1) and out["fields"]["label"].tolist() == [0, 1]


def test_worker_processes_are_shut_down(app):
    ds, _, _ = dataset(app, n=8)
    dl = call(app, T + "dataloader", {"dataset": ds}, batch_size=2, num_workers=1)["loader"]
    h = Harness(app, T + "batch_iterator", continuous=True)
    assert h({"loader": dl}, event="exec")["size"] == 2
    cursor = h.resources.items[0]
    workers = list(cursor.iterator._workers)
    assert workers and all(w.is_alive() for w in workers)
    h.close()
    for w in workers:
        w.join(timeout=10)
    assert not any(w.is_alive() for w in workers)
