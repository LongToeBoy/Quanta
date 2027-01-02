import pytest

from quanta.sdk import TypeDef
from quanta.types import TypeRegistry, TypeRegistryError, register_builtin_types


@pytest.fixture
def types():
    t = TypeRegistry()
    register_builtin_types(t)
    return t


def test_builtins_present(types):
    for t in ("core.bool", "core.int", "core.float", "core.string", "core.bytes", "core.list", "core.dict",
              "core.any", "core.event", "core.file"):
        assert t in types


def test_basic_compatibility(types):
    assert types.check("core.float", "core.float") is None
    assert types.check("core.int", "core.any") is None
    assert types.check("core.int", "core.float") is not None  # no silent conversion
    assert types.check("core.any", "core.float") is not None  # any is input-only
    assert "unknown" in types.check("nope.x", "core.float")


def test_runtime_validation(types):
    assert types.validate_value("core.float", 1.0)
    assert not types.validate_value("core.float", 1)
    assert not types.validate_value("core.int", True)
    assert types.validate_value("core.any", object())


def test_register_custom_type_parent_and_rule(types):
    types.register(TypeDef("ext.series", "Series", owner="ext"))
    types.register(TypeDef("ext.price_series", "Price series", parent="ext.series", owner="ext"))
    types.register(TypeDef("ext.table", "Table", owner="ext"))
    assert types.check("ext.price_series", "ext.series") is None
    assert types.check("ext.series", "ext.price_series") is not None
    assert types.check("ext.series", "ext.table") is not None
    types.add_compatibility("ext.series", "ext.table", owner="ext")
    assert types.check("ext.series", "ext.table") is None
    with pytest.raises(TypeRegistryError):
        types.register(TypeDef("ext.series", "dup"))
    with pytest.raises(TypeRegistryError):
        types.register(TypeDef("ext.child", "x", parent="ext.missing"))


def test_metadata_constraints(types):
    types.register(TypeDef("ext.tensor", "Tensor", owner="ext"))
    assert types.check("ext.tensor", "ext.tensor", {"ndim": 2}, {"ndim": 2}) is None
    assert "mismatch" in types.check("ext.tensor", "ext.tensor", {"ndim": 3}, {"ndim": 2})
    assert "does not declare" in types.check("ext.tensor", "ext.tensor", {}, {"ndim": 2})
    assert types.check("ext.tensor", "ext.tensor", {}, {"ndim": "*"}) is None


def test_custom_constraint_checker(types):
    def checker(out_c, in_c):
        return None if out_c.get("ndim", 0) <= in_c.get("max_ndim", 99) else "too many dimensions"
    types.register(TypeDef("ext.arr", "Array", constraint_checker=checker, owner="ext"))
    assert types.check("ext.arr", "ext.arr", {"ndim": 2}, {"max_ndim": 3}) is None
    assert types.check("ext.arr", "ext.arr", {"ndim": 4}, {"max_ndim": 3}) == "too many dimensions"


def test_inspect_is_library_agnostic(types):
    class FakeArray:
        shape = (3, 4)
        dtype = "float32"
    info = types.inspect("core.any", FakeArray())
    assert info["shape"] == (3, 4) and info["dtype"] == "float32"
    assert types.preview("core.string", "x" * 1000)["text"].endswith("...")


def test_preview_of_large_containers_is_bounded_and_fast():
    """A Rolling Buffer publishes a list of arrays each block: previewing it must not format every element."""
    import time

    import numpy as np

    from quanta.types.registry import bounded_repr
    big = [np.random.rand(513) for _ in range(1000)]
    t0 = time.perf_counter()
    text = bounded_repr(big)
    assert time.perf_counter() - t0 < 0.05
    assert len(text) <= 203 and "ndarray" in text
    assert bounded_repr([1, 2, 3]) == "[1, 2, 3]" and bounded_repr("abc") == "'abc'"
    assert bounded_repr(np.arange(4)) == repr(np.arange(4))
    assert "(1000, 513)" in bounded_repr(np.zeros((1000, 513)))
    assert bounded_repr(list(range(500))).startswith("[0, 1, 2") and len(bounded_repr(list(range(500)))) <= 203
