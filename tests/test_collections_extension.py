"""quanta.collections: list and dict nodes. Inputs are never mutated."""
from __future__ import annotations

import copy

import pytest

from quanta.sdk import NodeError

from conftest import wf
from nodekit import call

C = "quanta.collections."


def c(app, name, inputs=None, **params):
    frozen = copy.deepcopy(inputs)
    out = call(app, C + name, inputs, **params)
    assert inputs == frozen, f"{name} mutated its input"
    return out


def test_registered(app):
    ids = [e.cls.identifier for e in app.nodes.all() if e.owner == "quanta.collections"]
    assert len(ids) >= 25 and all(app.nodes.get(i).describe()["description"] for i in ids)


def test_list_building_and_editing(app):
    assert c(app, "make_list", {"item0": 1, "item1": "a"}) == {"list": [1, "a"]}
    assert c(app, "append", {"list": [1], "item": 2}) == {"list": [1, 2]}
    assert c(app, "extend", {"list": [1], "other": [2, 3]}) == {"list": [1, 2, 3]}
    assert c(app, "insert", {"list": [1, 3], "item": 2, "index": 1}) == {"list": [1, 2, 3]}
    assert c(app, "remove", {"list": [1, 2, 1], "item": 1}) == {"list": [2, 1], "removed": True}
    assert c(app, "remove", {"list": [1], "item": 9}) == {"list": [1], "removed": False}
    with pytest.raises(NodeError):
        c(app, "remove", {"list": [1], "item": 9}, missing="error")
    assert c(app, "remove", {"list": ["a", "b"], "item": 0}, by="index") == {"list": ["b"], "removed": True}
    assert c(app, "set", {"list": [1, 2], "item": 9, "index": -1}) == {"list": [1, 9]}
    with pytest.raises(NodeError):
        c(app, "set", {"list": [1], "item": 9, "index": 3})
    nested = {"list": [[1], [2]], "item": [3]}
    out = c(app, "append", nested)
    out["list"].append("x")
    assert nested["list"] == [[1], [2]]  # a new list (items are shared: values are read-only by convention)


def test_list_access(app):
    assert c(app, "get", {"list": [1, 2, 3], "index": -1}) == {"item": 3}
    assert c(app, "get", {"list": []}, default="none") == {"item": "none"}
    with pytest.raises(NodeError):
        c(app, "get", {"list": [], "index": 0})
    assert c(app, "slice", {"list": list(range(6))}, start=1, stop=5, step=2) == {"list": [1, 3]}
    assert c(app, "length", {"value": "abc"}) == {"length": 3}
    assert c(app, "length", {"value": {"a": 1}}) == {"length": 1}
    with pytest.raises(NodeError):
        c(app, "length", {"value": 5})
    assert c(app, "contains", {"list": [1, 2], "item": 2}) == {"result": True}
    assert c(app, "reverse", {"list": [1, 2]}) == {"list": [2, 1]}
    assert c(app, "range", {}, start=0, stop=5, step=2) == {"list": [0, 2, 4]}
    with pytest.raises(NodeError):
        c(app, "range", {}, step=0)


def test_sort_and_filter(app):
    assert c(app, "sort", {"list": [3, 1, 2]}) == {"list": [1, 2, 3]}
    assert c(app, "sort", {"list": [3, 1, 2]}, descending=True) == {"list": [3, 2, 1]}
    rows = [{"n": "b", "v": 2}, {"n": "a", "v": 1}]
    assert c(app, "sort", {"list": rows}, key="v")["list"][0]["n"] == "a"
    with pytest.raises(NodeError):
        c(app, "sort", {"list": [1, "a"]})
    with pytest.raises(NodeError):
        c(app, "sort", {"list": rows}, key="missing")
    out = c(app, "filter", {"list": [1, 5, 3, 8]}, op=">", value=3)
    assert out == {"list": [5, 8], "rejected": [1, 3]}
    assert c(app, "filter", {"list": rows, "value": 2}, op="==", key="v")["list"] == [rows[0]]
    assert c(app, "filter", {"list": [0, 1, None, "", "x"]}, op="truthy")["list"] == [1, "x"]
    assert c(app, "filter", {"list": ["ab", "cd"]}, op="contains", value="c")["list"] == ["cd"]


def test_unpack_and_zip(app):
    assert c(app, "unpack", {"list": [1, 2]}) == {"item0": 1, "item1": 2}
    with pytest.raises(NodeError):
        c(app, "unpack", {"list": [1, 2, 3]})
    assert c(app, "unpack", {"list": [1, 2, 3]}, strict=False) == {"item0": 1, "item1": 2}
    assert c(app, "zip", {"a": [1, 2], "b": ["x", "y", "z"]}) == {"list": [[1, "x"], [2, "y"]]}
    with pytest.raises(NodeError):
        c(app, "zip", {"a": [1, 2], "b": ["x"]}, strict=True)


def test_dicts(app):
    assert c(app, "make_dict", {"key": "a", "value": 1}) == {"dict": {"key": "a", "value": 1}}  # port names are keys
    d = {"a": 1, "b": {"c": 2}}
    assert c(app, "dict_get", {"dict": d, "key": "a"}) == {"value": 1}
    assert c(app, "dict_get", {"dict": d}, key="zz", default=0) == {"value": 0}
    with pytest.raises(NodeError):
        c(app, "dict_get", {"dict": d}, key="zz")
    assert c(app, "dict_set", {"dict": d, "value": 5}, key="a")["dict"]["a"] == 5
    assert c(app, "dict_remove", {"dict": d}, key="a") == {"dict": {"b": {"c": 2}}, "removed": True}
    assert c(app, "dict_contains", {"dict": d, "key": "b"}) == {"result": True}
    assert c(app, "dict_keys", {"dict": d}) == {"list": ["a", "b"]}
    assert c(app, "dict_values", {"dict": {"a": 1}}) == {"list": [1]}
    assert c(app, "dict_items", {"dict": {"a": 1}}) == {"list": [["a", 1]]}
    assert c(app, "dict_merge", {"a": d, "b": {"b": {"x": 3}}}) == {"dict": {"a": 1, "b": {"x": 3}}}
    assert c(app, "dict_merge", {"a": d, "b": {"b": {"x": 3}}}, deep=True) == \
        {"dict": {"a": 1, "b": {"c": 2, "x": 3}}}
    with pytest.raises(NodeError):
        c(app, "dict_get", {"dict": [1], "key": "a"})


def test_dict_unpack_outputs_are_keys(app):
    iface = [{"id": "x", "name": "x", "kind": "data", "direction": "out", "type": "core.int"},
             {"id": "y", "name": "y", "kind": "data", "direction": "out", "type": "core.string"}]
    w = wf([("u", C + "dict_unpack", {}, {"interface": iface}), ("j", "quanta.serialization.json_parse"),
            ("s", "quanta.string.constant", {"value": '{"x": 1, "y": "a"}'})],
           [("s.value", "j.text"), ("j.value", "u.dict")])
    rep = app.validate(w)
    assert rep.ok, rep.to_dict()
    res = app.run_sync(w)
    assert res.status == "completed", res.reason
    assert res.outputs["u"] == {"x": 1, "y": "a"}
