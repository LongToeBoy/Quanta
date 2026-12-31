"""quanta.math: constants, generic arithmetic, functions and statistics."""
from __future__ import annotations

import math

import pytest

from quanta.sdk import NodeError

from nodekit import call

M = "quanta.math."


def r(app, name, inputs=None, **params):
    return call(app, M + name, inputs, **params)["result"]


def test_registered_with_descriptions(app):
    ids = [e.cls.identifier for e in app.nodes.all() if e.owner == "quanta.math"]
    assert len(ids) >= 40
    assert all(app.nodes.get(i).describe()["description"] for i in ids)
    assert app.extensions.records["quanta.math"].status == "loaded"


def test_constants(app):
    assert call(app, M + "int_constant", value=7) == {"value": 7}
    assert call(app, M + "float_constant", value=2) == {"value": 2.0}
    assert call(app, M + "constant", name="tau")["value"] == pytest.approx(2 * math.pi)


def test_arithmetic_keeps_int_and_rejects_non_numbers(app):
    assert r(app, "add", {"a": 2, "b": 3}) == 5 and type(r(app, "add", {"a": 2, "b": 3})) is int
    assert r(app, "subtract", {"a": 2, "b": 3.5}) == -1.5
    assert r(app, "multiply", {"a": 4, "b": 2.5}) == 10.0
    assert r(app, "divide", {"a": 1, "b": 4}) == 0.25 and isinstance(r(app, "divide", {"a": 4, "b": 2}), float)
    assert r(app, "floor_divide", {"a": 7, "b": 2}) == 3
    assert r(app, "modulo", {"a": -7, "b": 3}) == 2
    assert r(app, "power", {"a": 2, "b": 10}) == 1024
    assert r(app, "power", {"a": 2.0, "b": -1}) == 0.5
    assert r(app, "min", {"a": 2, "b": -1}) == -1 and r(app, "max", {"a": 2, "b": -1}) == 2
    for name in ("divide", "floor_divide", "modulo"):
        with pytest.raises(NodeError, match="division by zero"):
            r(app, name, {"a": 1, "b": 0})
    with pytest.raises(NodeError, match="negative integer power"):
        r(app, "power", {"a": 2, "b": -1})
    for bad in ("1", None, True, [1]):
        with pytest.raises(NodeError, match="must be a number"):
            r(app, "add", {"a": bad, "b": 1})


def test_unary_and_ranges(app):
    assert r(app, "abs", {"value": -3}) == 3 and r(app, "negate", {"value": 2.5}) == -2.5
    assert r(app, "clamp", {"value": 5}, low=0, high=3) == 3
    assert r(app, "clamp", {"value": -1, "low": 0, "high": 10}) == 0
    with pytest.raises(NodeError):
        r(app, "clamp", {"value": 1}, low=2.0, high=1.0)
    assert r(app, "lerp", {"a": 0, "b": 10, "t": 0.25}) == 2.5
    assert r(app, "map_range", {"value": 5}, in_low=0, in_high=10, out_low=0, out_high=100) == 50.0
    assert r(app, "map_range", {"value": 20}, in_low=0, in_high=10, out_low=0, out_high=1, clamp=True) == 1.0
    with pytest.raises(NodeError):
        r(app, "map_range", {"value": 1}, in_low=1.0, in_high=1.0)
    assert r(app, "round", {"value": 2.345}, digits=2) == 2.35 or r(app, "round", {"value": 2.345}, digits=2) == 2.34
    assert r(app, "floor", {"value": -1.5}) == -2 and r(app, "ceil", {"value": 1.2}) == 2
    assert r(app, "to_int", {"value": -2.9}) == -2
    assert call(app, M + "to_float", {"value": 3}) == {"value": 3.0}
    for name in ("floor", "ceil", "to_int"):
        with pytest.raises(NodeError):
            r(app, name, {"value": float("inf")})


def test_functions_and_domain_errors(app):
    assert r(app, "sqrt", {"value": 9}) == 3.0
    assert r(app, "exp", {"value": 0}) == 1.0 and r(app, "ln", {"value": math.e}) == pytest.approx(1.0)
    assert r(app, "log10", {"value": 1000}) == pytest.approx(3.0)
    assert r(app, "sin", {"value": 0}) == 0.0 and r(app, "cos", {"value": 0}) == 1.0
    assert r(app, "degrees", {"value": math.pi}) == pytest.approx(180.0)
    assert r(app, "radians", {"value": 180}) == pytest.approx(math.pi)
    assert r(app, "atan2", {"y": 1, "x": 1}) == pytest.approx(math.pi / 4)
    for name, v in (("sqrt", -1), ("ln", 0), ("log10", -5), ("asin", 2), ("acos", -2)):
        with pytest.raises(NodeError):
            r(app, name, {"value": v})
    with pytest.raises(NodeError):
        r(app, "exp", {"value": 1e6})


def test_statistics(app):
    v = [2, 4, 4, 4, 5, 5, 7, 9]
    assert r(app, "mean", {"values": v}) == 5.0
    assert r(app, "median", {"values": [3, 1, 2]}) == 2.0
    assert r(app, "stdev", {"values": v}, kind="population") == 2.0
    assert r(app, "variance", {"values": v}, kind="sample") == pytest.approx(32 / 7)
    assert r(app, "sum", {"values": [1, 2, 3]}) == 6 and r(app, "sum", {"values": []}) == 0
    assert r(app, "product", {"values": [2, 3.5]}) == 7.0
    original = [3, 1, 2]
    r(app, "median", {"values": original})
    assert original == [3, 1, 2]
    for name in ("mean", "median"):
        with pytest.raises(NodeError):
            r(app, name, {"values": []})
    with pytest.raises(NodeError):
        r(app, "variance", {"values": [1]})
    with pytest.raises(NodeError):
        r(app, "mean", {"values": [1, "2"]})
