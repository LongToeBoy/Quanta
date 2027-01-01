"""quanta.torch tensors: NumPy conversion and its memory sharing, construction, shape operations
(views vs copies), gradient tracking, comparisons and errors, plus tensors passed between nodes
in a workflow."""
import numpy as np
import pytest
import torch

from conftest import wf
from nodekit import Harness, call

T = "quanta.torch."


def test_from_numpy_shares_memory_by_default(app):
    a = np.arange(6.0)
    out = call(app, T + "from_numpy", {"array": a})
    t = out["tensor"]
    assert out["shares_memory"] and np.shares_memory(t.numpy(), a) and t.dtype == torch.float64
    copied = call(app, T + "from_numpy", {"array": a}, copy=True)
    assert not copied["shares_memory"] and not np.shares_memory(copied["tensor"].numpy(), a)
    cast = call(app, T + "from_numpy", {"array": a}, dtype="float32")
    assert cast["tensor"].dtype == torch.float32 and not cast["shares_memory"]
    g = call(app, T + "from_numpy", {"array": a}, dtype="float32", requires_grad=True)["tensor"]
    assert g.requires_grad
    with pytest.raises(Exception, match="floating-point"):
        call(app, T + "from_numpy", {"array": np.arange(3)}, requires_grad=True)


def test_from_numpy_read_only_policy(app):
    a = np.arange(4.0)
    a.flags.writeable = False
    out = call(app, T + "from_numpy", {"array": a})
    assert not out["shares_memory"] and not np.shares_memory(out["tensor"].numpy(), a)
    shared = call(app, T + "from_numpy", {"array": a}, readonly="share")
    assert shared["shares_memory"] and np.shares_memory(shared["tensor"].numpy(), a)
    with pytest.raises(Exception, match="read-only"):
        call(app, T + "from_numpy", {"array": a}, readonly="error")
    big = np.arange(3, dtype=">i4")
    t = call(app, T + "from_numpy", {"array": big})["tensor"]
    assert t.tolist() == [0, 1, 2] and t.dtype == torch.int32
    with pytest.raises(Exception, match="no tensor equivalent"):
        call(app, T + "from_numpy", {"array": np.array(["x"])})


def test_to_numpy(app):
    t = torch.arange(4.0, requires_grad=True)
    out = call(app, T + "to_numpy", {"tensor": t})
    a = out["array"]
    assert out["shares_memory"] and not a.flags.writeable and a.tolist() == [0, 1, 2, 3]
    with torch.no_grad():
        t[0] = 9.0
    assert a[0] == 9.0  # shares memory with the tensor
    c = call(app, T + "to_numpy", {"tensor": t}, copy=True)
    assert not c["shares_memory"] and c["array"].flags.writeable
    bf = call(app, T + "to_numpy", {"tensor": torch.ones(2, dtype=torch.bfloat16)})
    assert bf["array"].dtype == np.float32 and not bf["shares_memory"]


def test_construction(app):
    t = call(app, T + "tensor", data=[[1, 2], [3, 4]])["tensor"]
    assert t.dtype == torch.int64 and t.shape == (2, 2)
    f = call(app, T + "tensor", {"data": [1.5, 2.0]}, dtype="float16")["tensor"]
    assert f.dtype == torch.float16
    with pytest.raises(Exception, match="data"):
        call(app, T + "tensor", data=[[1, 2], [3]])
    z = call(app, T + "zeros", shape=[2, 3], dtype="float64")["tensor"]
    assert z.shape == (2, 3) and z.dtype == torch.float64 and z.sum() == 0
    o = call(app, T + "ones", shape=4, requires_grad=True)["tensor"]
    assert o.requires_grad and o.sum() == 4
    with pytest.raises(Exception, match="limit"):
        call(app, T + "zeros", shape=[100000, 100000])
    with pytest.raises(Exception, match=">= 0"):
        call(app, T + "ones", shape=[-2])


def test_random_is_seeded_and_stateful(app):
    h = Harness(app, T + "random", shape=[3], seed=7)
    first, second = h()["tensor"], h()["tensor"]
    assert not torch.equal(first, second)
    h2 = Harness(app, T + "random", shape=[3], seed=7)
    assert torch.equal(h2()["tensor"], first)
    u = call(app, T + "random", shape=[1000], distribution="uniform", low=2, high=3)["tensor"]
    assert 2 <= u.min() and u.max() < 3
    i = call(app, T + "random", shape=[50], distribution="integers", low=0, high=4, dtype="int64")["tensor"]
    assert i.dtype == torch.int64 and set(i.tolist()) <= {0, 1, 2, 3}
    assert call(app, T + "random", shape=[2], seed=None)["tensor"].shape == (2,)
    with pytest.raises(Exception, match="floating-point"):
        call(app, T + "random", dtype="int32")


def test_views_and_copies(app):
    base = torch.arange(12.0)
    r = call(app, T + "reshape", {"tensor": base}, shape=[3, -1])["tensor"]
    assert r.shape == (3, 4) and r.data_ptr() == base.data_ptr()
    tr = call(app, T + "transpose", {"tensor": r})["tensor"]
    assert tr.shape == (4, 3) and tr.data_ptr() == base.data_ptr()
    p = call(app, T + "transpose", {"tensor": base.reshape(2, 3, 2)}, dims=[2, 0, 1])["tensor"]
    assert p.shape == (2, 2, 3)
    s = call(app, T + "slice", {"tensor": r}, dim=1, start=1, stop=None, step=2)["tensor"]
    assert s.tolist() == [[1, 3], [5, 7], [9, 11]] and s.untyped_storage().data_ptr() == base.data_ptr()
    d = call(app, T + "detach", {"tensor": base})["tensor"]
    assert d.data_ptr() == base.data_ptr()
    c = call(app, T + "clone", {"tensor": base})["tensor"]
    assert c.data_ptr() != base.data_ptr() and torch.equal(c, base)
    assert call(app, T + "cast", {"tensor": base}, dtype="float32")["tensor"] is base
    i = call(app, T + "cast", {"tensor": base}, dtype="int16")["tensor"]
    assert i.dtype == torch.int16
    with pytest.raises(Exception, match="reshape"):
        call(app, T + "reshape", {"tensor": base}, shape=[5, -1])
    with pytest.raises(Exception, match="out of range"):
        call(app, T + "slice", {"tensor": base}, dim=2)


def test_join(app):
    a, b = torch.ones(2, 3), torch.zeros(2, 3)
    assert call(app, T + "concatenate", {"a": a, "b": b})["tensor"].shape == (4, 3)
    assert call(app, T + "concatenate", {"a": a, "b": b, "tensors": [a]}, dim=1)["tensor"].shape == (2, 9)
    assert call(app, T + "stack", {"a": a, "b": b, "c": a})["tensor"].shape == (3, 2, 3)
    with pytest.raises(Exception, match="stack"):
        call(app, T + "stack", {"a": a, "b": torch.ones(3)})


def test_gradients_flow_through_tensor_ops(app):
    x = torch.arange(6.0, requires_grad=True)
    r = call(app, T + "reshape", {"tensor": x}, shape=[2, 3])["tensor"]
    t = call(app, T + "transpose", {"tensor": r})["tensor"]
    c = call(app, T + "clone", {"tensor": t})["tensor"]
    j = call(app, T + "concatenate", {"a": c, "b": c})["tensor"]
    value = call(app, T + "backward", {"loss": (j * 2).sum()})["value"]
    assert value == 60.0 and x.grad.tolist() == [4.0] * 6
    assert not call(app, T + "detach", {"tensor": r})["tensor"].requires_grad
    assert not call(app, T + "clone", {"tensor": r}, detach=True)["tensor"].requires_grad


def test_shape_compare_item(app):
    t = torch.zeros(2, 3, requires_grad=True)
    s = call(app, T + "shape", {"tensor": t})
    assert s["shape"] == [2, 3] and s["ndim"] == 2 and s["numel"] == 6 and s["dtype"] == "float32"
    assert s["device"] == "cpu" and s["requires_grad"] and s["info"]["nbytes"] == 24
    a = torch.tensor([1.0, 2.0])
    out = call(app, T + "compare", {"a": a, "b": a + 1e-6})
    assert not out["equal"] and out["close"] and out["max_abs_diff"] < 1e-5
    out = call(app, T + "compare", {"a": a, "b": torch.tensor([1.0, 3.0])})
    assert not out["close"] and out["max_abs_diff"] == 1.0
    assert call(app, T + "compare", {"a": a, "b": a.clone()})["equal"]
    assert not call(app, T + "compare", {"a": a, "b": a.double()})["equal"]
    with pytest.raises(Exception, match="shapes differ"):
        call(app, T + "compare", {"a": a, "b": torch.ones(3)})
    assert call(app, T + "item", {"tensor": torch.tensor([[2.5]])})["value"] == 2.5
    with pytest.raises(Exception, match="exactly one"):
        call(app, T + "item", {"tensor": a})
    with pytest.raises(Exception, match="expected a torch tensor"):
        call(app, T + "shape", {"tensor": [1, 2]})


def test_tensors_pass_by_reference_in_a_workflow(app):
    w = wf([("a", "quanta.numpy.arange", {"start": 0, "stop": 6, "step": 1}),
            ("t", T + "from_numpy", {"dtype": "float32"}),
            ("r", T + "reshape", {"shape": [2, 3]}),
            ("n", T + "to_numpy", {}),
            ("s", T + "shape", {})],
           [("a.array", "t.array"), ("t.tensor", "r.tensor"), ("r.tensor", "n.tensor"), ("r.tensor", "s.tensor")])
    res = app.run_sync(w, retain_all=True)
    assert res.output("s", "shape") == [2, 3]
    assert res.output("n", "array").tolist() == [[0, 1, 2], [3, 4, 5]]
    assert res.output("n", "shares_memory")
    assert res.output("r", "tensor").data_ptr() == res.output("t", "tensor").data_ptr()
