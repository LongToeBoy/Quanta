"""quanta.numpy: type registration, construction, views stay read-only, broadcasting, linear
algebra, reductions, FFT round trips, conversions, errors, and zero-copy passing in a workflow."""
import numpy as np
import pytest

from conftest import wf
from nodekit import call

N = "quanta.numpy."


def test_type_registered_with_metadata_and_preview(app):
    a = np.arange(6.0).reshape(2, 3)
    assert app.types.validate_value(N + "ndarray", a)
    assert not app.types.validate_value(N + "ndarray", [1, 2])
    info = app.types.inspect(N + "ndarray", a)
    assert info["shape"] == [2, 3] and info["dtype"] == "float64" and info["nbytes"] == 48
    assert app.types.preview(N + "ndarray", a)["text"].startswith("ndarray float64 (2, 3)")
    td = app.types.get(N + "ndarray")
    assert np.array_equal(td.deserialize(td.serialize(a)), a)
    c = np.array([1 + 2j, 3 - 1j], dtype=np.complex64)
    back = td.deserialize(td.serialize(c))
    assert back.dtype == np.complex64 and np.array_equal(back, c)
    # lists and numbers may be wired into array inputs
    assert app.types.check("core.list", N + "ndarray") is None
    assert app.types.check("core.int", N + "ndarray") is None
    assert app.types.check(N + "ndarray", "core.list") is not None


def test_construction(app):
    a = call(app, N + "array", {"values": [[1, 2], [3, 4]]})["array"]
    assert a.shape == (2, 2) and a.dtype.kind == "i"
    assert call(app, N + "array", values=[1.5, 2], dtype="float32")["array"].dtype == np.float32
    src = np.ones(3)
    assert call(app, N + "array", {"values": src})["array"] is src
    assert call(app, N + "array", {"values": src}, copy=True)["array"] is not src
    assert call(app, N + "zeros", shape=[2, 3])["array"].shape == (2, 3)
    assert call(app, N + "ones", {"shape": 4}, dtype="int16")["array"].dtype == np.int16
    assert call(app, N + "full", {"fill_value": 7}, shape=[2])["array"].tolist() == [7.0, 7.0]
    r = call(app, N + "arange", start=0, stop=5, step=1)["array"]
    assert r.tolist() == [0, 1, 2, 3, 4] and r.dtype == np.int64
    out = call(app, N + "linspace", start=0, stop=1, num=5)
    assert out["array"].tolist() == [0, 0.25, 0.5, 0.75, 1.0] and out["step"] == 0.25
    with pytest.raises(Exception, match="limit"):
        call(app, N + "zeros", shape=[100000, 100000])
    with pytest.raises(Exception, match="ragged"):
        call(app, N + "array", {"values": [[1, 2], [3]]})


def test_views_are_read_only_and_share_memory(app):
    base = np.arange(12.0)
    for ident, params in [("reshape", {"shape": [3, -1]}), ("flatten", {}), ("transpose", {}),
                          ("broadcast_to", {"shape": [2, 12]})]:
        v = call(app, N + ident, {"array": base}, **params)["array"]
        assert np.shares_memory(v, base) and not v.flags.writeable, ident
    assert base.flags.writeable  # the producer's array is untouched
    s = call(app, N + "slice", {"array": base.reshape(3, 4)}, index=":, ::-2")["result"]
    assert s.tolist() == [[3, 1], [7, 5], [11, 9]] and not s.flags.writeable
    one = call(app, N + "slice", {"array": base}, index="-1")
    assert one["value"] == 11.0
    c = call(app, N + "copy", {"array": s})["array"]
    assert c.flags.writeable and not np.shares_memory(c, base)
    with pytest.raises(Exception, match="cannot parse"):
        call(app, N + "slice", {"array": base}, index="a:b")


def test_join_cast_info(app):
    a, b = np.zeros((2, 2)), np.ones((2, 2))
    assert call(app, N + "concatenate", {"a": a, "b": b}, axis=1)["array"].shape == (2, 4)
    assert call(app, N + "stack", {"arrays": [a, b], "c": a})["array"].shape == (3, 2, 2)
    assert call(app, N + "astype", {"array": np.array([1.7, -1.7])}, dtype="int32")["array"].tolist() == [1, -1]
    with pytest.raises(Exception):
        call(app, N + "astype", {"array": np.array([1.5])}, dtype="int32", casting="safe")
    info = call(app, N + "info", {"array": a})
    assert info == {"shape": [2, 2], "dtype": "float64", "ndim": 2, "size": 4, "nbytes": 32, "writeable": True}


def test_arithmetic_broadcasting_and_errors(app):
    col, row = np.array([[1.0], [2.0]]), np.array([10.0, 20.0, 30.0])
    assert call(app, N + "add", {"a": col, "b": row})["result"].shape == (2, 3)
    assert call(app, N + "multiply", {"a": row}, b=2)["result"].tolist() == [20, 40, 60]
    assert call(app, N + "binary", {"a": row, "b": 20}, operation="greater")["result"].tolist() == [False, False, True]
    with pytest.raises(Exception, match="broadcast"):
        call(app, N + "add", {"a": np.zeros(3), "b": np.zeros(4)})
    assert np.isinf(call(app, N + "divide", {"a": [1.0], "b": [0.0]})["result"][0])
    with pytest.raises(Exception, match="floating-point"):
        call(app, N + "divide", {"a": [1.0], "b": [0.0]}, errors="raise")
    assert call(app, N + "function", {"array": [-4.0, 9.0]}, function="abs")["result"].tolist() == [4, 9]
    real = np.array([1.0, 2.0])
    r = call(app, N + "function", {"array": real}, function="real")["result"]
    assert not np.shares_memory(r, real)
    assert call(app, N + "clip", {"array": [-1, 0.5, 3]})["result"].tolist() == [0, 0.5, 1]


def test_linear_algebra_and_reductions(app):
    m = np.array([[1.0, 2.0], [3.0, 4.0]])
    assert call(app, N + "matmul", {"a": m, "b": np.eye(2)})["result"].tolist() == m.tolist()
    d = call(app, N + "dot", {"a": [1, 2, 3], "b": [4, 5, 6]})
    assert d["value"] == 32 and d["result"].shape == ()
    assert call(app, N + "norm", {"array": [3.0, 4.0]})["value"] == 5.0
    assert call(app, N + "norm", {"array": m}, order="fro")["value"] == pytest.approx(np.sqrt(30))
    assert call(app, N + "norm", {"array": m}, axis=1)["result"].shape == (2,)
    assert call(app, N + "mean", {"array": m})["value"] == 2.5
    assert call(app, N + "mean", {"array": m}, axis=0)["result"].tolist() == [2, 3]
    assert "value" not in call(app, N + "mean", {"array": m}, axis=0)
    assert call(app, N + "std", {"array": [1, 2, 3, 4]}, ddof=1)["value"] == pytest.approx(np.std([1, 2, 3, 4], ddof=1))
    assert call(app, N + "min", {"array": m}, axis=[0, 1], keepdims=True)["result"].shape == (1, 1)
    assert call(app, N + "max", {"array": [1.0, np.nan, 3.0]}, ignore_nan=True)["value"] == 3.0
    assert call(app, N + "sum", {"array": np.array([], dtype=float)})["value"] == 0.0
    with pytest.raises(Exception, match="empty"):
        call(app, N + "mean", {"array": np.array([])})


def test_fft_round_trip_and_spectrum(app):
    rate, n, f0 = 1000.0, 1000, 50.0
    t = np.arange(n) / rate
    x = np.sin(2 * np.pi * f0 * t)
    spec = call(app, N + "rfft", {"array": x})["result"]
    assert spec.shape == (n // 2 + 1,) and spec.dtype.kind == "c"
    freqs = call(app, N + "fftfreq", {"signal": x}, sample_rate=rate)
    assert freqs["resolution"] == 1.0 and freqs["frequencies"].shape == spec.shape
    mag = call(app, N + "magnitude", {"array": spec}, normalize=True, one_sided=True)["result"]
    peak = int(np.argmax(mag))
    assert freqs["frequencies"][peak] == f0 and mag[peak] == pytest.approx(1.0, abs=1e-6)
    db = call(app, N + "magnitude", {"array": spec}, scale="db", floor_db=-120)["result"]
    assert np.isfinite(db).all() and db.min() >= -120
    back = call(app, N + "irfft", {"array": spec}, n=n)["result"]
    assert np.allclose(back, x)
    full = call(app, N + "fft", {"array": x})["result"]
    assert np.allclose(call(app, N + "ifft", {"array": full})["result"].real, x)
    assert np.allclose(call(app, N + "fft", {"array": x}, norm="ortho")["result"], np.fft.fft(x, norm="ortho"))
    assert call(app, N + "fftfreq", n=8, real=False, shift=True)["frequencies"][0] == -0.5
    ph = call(app, N + "phase", {"array": np.array([1j, -1])}, unit="degrees")["result"]
    assert ph.tolist() == [90.0, 180.0]
    w = call(app, N + "window", {"signal": np.ones((2, 8))}, window="hann")
    assert w["result"].shape == (2, 8) and 0 < w["gain"] < 1
    with pytest.raises(Exception, match="out of range"):
        call(app, N + "fft", {"array": x}, axis=3)


def test_conversions(app):
    a = np.array([1.0, -2.5], dtype=np.float32)
    raw = call(app, N + "to_bytes", {"array": a}, byte_order="big")["data"]
    assert raw == a.astype(">f4").tobytes()
    back = call(app, N + "from_bytes", {"data": raw}, dtype="float32", byte_order="big")["array"]
    assert back.tolist() == [1.0, -2.5] and not back.flags.writeable
    hdr = b"\xaa\x55" + np.arange(4, dtype="<i2").tobytes()
    assert call(app, N + "from_bytes", {"data": hdr}, dtype="int16", byte_order="little", offset=2,
                shape=[2, 2])["array"].tolist() == [[0, 1], [2, 3]]
    with pytest.raises(Exception, match="multiple"):
        call(app, N + "from_bytes", {"data": b"\x00" * 5}, dtype="int16")
    assert call(app, N + "to_list", {"array": np.eye(2, dtype=int)})["list"] == [[1, 0], [0, 1]]
    assert call(app, N + "to_list", {"array": np.array([1 + 2j])})["list"] == [[1.0, 2.0]]
    assert call(app, N + "to_list", {"array": np.float64(2.0)})["value"] == 2.0


def test_arrays_pass_by_reference_in_a_workflow(app):
    w = wf([("z", N + "linspace", {"start": 0, "stop": 1, "num": 4}),
            ("r", N + "reshape", {"shape": [2, 2]}),
            ("t", N + "transpose", {}),
            ("s", N + "sum", {"axis": 0}),
            ("lst", "quanta.collections.list_create", {}, {})],
           [("z.array", "r.array"), ("r.array", "t.array"), ("t.array", "s.array")])
    w.nodes = [n for n in w.nodes if n.id != "lst"]
    assert app.validate(w).ok, app.validate(w).issues
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res
    z, r, t = res.output("z", "array"), res.output("r", "array"), res.output("t", "array")
    assert np.shares_memory(r, z) and np.shares_memory(t, z)  # no copies between nodes
    assert res.output("s", "result").tolist() == [0 + 1 / 3, 2 / 3 + 1]
