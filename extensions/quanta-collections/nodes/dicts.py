"""Dictionary nodes (category Collections/Dictionaries). Keys are strings."""
from __future__ import annotations

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import ITEM, ITEM_TYPE, as_dict, pick

CAT = "Collections/Dictionaries"
DICT = Input("core.dict")


def _key(v) -> str:
    if not isinstance(v, str):
        raise NodeError(f"key must be a string, got {type(v).__name__}")
    return v


class MakeDict(Node):
    """Dictionary constructor: one entry per input, keyed by the input's name. Add, rename or
    remove inputs in the port editor. Rebuilds when any input is new."""
    identifier = "quanta.collections.make_dict"
    display_name = "Make Dictionary"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"key": Input("core.any"), "value": Input("core.any")}
    outputs = {"dict": Output("core.dict")}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"dict": {p: inputs.get(p) for p in self.inputs}}


class GetValue(Node):
    """The value under ``key``. A missing key fails, unless ``default`` is set (non-null)."""
    identifier = "quanta.collections.dict_get"
    display_name = "Get Value"
    category = CAT
    type_vars = ITEM
    inputs = {"dict": DICT, "key": Input("core.string", optional=True)}
    outputs = {"value": Output("$T")}
    parameters = {"key": Parameter("string", default="", runtime_mutable=True),
                  "default": Parameter("json", default=None, description="published when the key is missing (null = fail)"),
                  "item_type": ITEM_TYPE}
    run_in_thread = False

    def process(self, inputs, ctx):
        d, k = inputs["dict"], _key(pick(inputs, self.parameters, "key"))
        if not isinstance(d, dict):
            raise NodeError(f"'dict' must be a dict, got {type(d).__name__}")
        if k in d:
            return {"value": d[k]}
        if self.parameters["default"] is not None:
            return {"value": self.parameters["default"]}
        raise NodeError(f"key {k!r} not found")


class SetValue(Node):
    """A copy of the dict with ``key`` set to ``value``."""
    identifier = "quanta.collections.dict_set"
    display_name = "Set Value"
    category = CAT
    inputs = {"dict": DICT, "value": Input("core.any"), "key": Input("core.string", optional=True)}
    outputs = {"dict": Output("core.dict")}
    parameters = {"key": Parameter("string", default="", runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        out = as_dict(inputs["dict"])
        out[_key(pick(inputs, self.parameters, "key"))] = inputs["value"]
        return {"dict": out}


class RemoveKey(Node):
    """A copy of the dict without ``key``. ``missing`` decides what a missing key does."""
    identifier = "quanta.collections.dict_remove"
    display_name = "Remove Key"
    category = CAT
    inputs = {"dict": DICT, "key": Input("core.string", optional=True)}
    outputs = {"dict": Output("core.dict"), "removed": Output("core.bool")}
    parameters = {"key": Parameter("string", default="", runtime_mutable=True),
                  "missing": Parameter("choice", default="ignore", choices=["ignore", "error"])}
    run_in_thread = False

    def process(self, inputs, ctx):
        out, k = as_dict(inputs["dict"]), _key(pick(inputs, self.parameters, "key"))
        if k not in out:
            if self.parameters["missing"] == "error":
                raise NodeError(f"key {k!r} not found")
            return {"dict": out, "removed": False}
        del out[k]
        return {"dict": out, "removed": True}


class ContainsKey(Node):
    """True when the dict has ``key``."""
    identifier = "quanta.collections.dict_contains"
    display_name = "Contains Key"
    category = CAT
    inputs = {"dict": DICT, "key": Input("core.string", optional=True)}
    outputs = {"result": Output("core.bool")}
    parameters = {"key": Parameter("string", default="", runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        d = inputs["dict"]
        if not isinstance(d, dict):
            raise NodeError(f"'dict' must be a dict, got {type(d).__name__}")
        return {"result": _key(pick(inputs, self.parameters, "key")) in d}


def _view(ident: str, name: str, fn, doc: str):
    def process(self, inputs, ctx):
        d = inputs["dict"]
        if not isinstance(d, dict):
            raise NodeError(f"'dict' must be a dict, got {type(d).__name__}")
        return {"list": fn(d)}

    return type(name, (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name, "category": CAT,
        "inputs": {"dict": DICT}, "outputs": {"list": Output("core.list")}, "run_in_thread": False,
        "process": process})


Keys = _view("quanta.collections.dict_keys", "Keys", lambda d: list(d), "The keys, in insertion order.")
Values = _view("quanta.collections.dict_values", "Values", lambda d: list(d.values()), "The values, in key order.")
Items = _view("quanta.collections.dict_items", "Items", lambda d: [[k, v] for k, v in d.items()],
              "[key, value] pairs, in key order.")


def _deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


class Merge(Node):
    """A new dict with the entries of all inputs; later inputs win on equal keys. ``deep`` merges
    nested dicts instead of replacing them. Add inputs in the port editor."""
    identifier = "quanta.collections.dict_merge"
    display_name = "Merge"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"a": Input("core.dict"), "b": Input("core.dict")}
    outputs = {"dict": Output("core.dict")}
    parameters = {"deep": Parameter("bool", default=False)}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        out: dict = {}
        for p in self.inputs:
            d = as_dict(inputs[p], p)
            out = _deep_merge(out, d) if self.parameters["deep"] else {**out, **d}
        return {"dict": out}


class UnpackDict(Node):
    """Publishes the values of selected keys on outputs named after them. Add one output per
    key in the port editor (the output name is the key). A missing key fails when ``strict``;
    otherwise that output is not published."""
    identifier = "quanta.collections.dict_unpack"
    display_name = "Unpack Dictionary"
    category = CAT
    type_vars = ITEM
    dynamic_interface = {"outputs": True}
    inputs = {"dict": DICT}
    outputs = {"value": Output("$T")}
    parameters = {"strict": Parameter("bool", default=True), "item_type": ITEM_TYPE}
    run_in_thread = False

    def process(self, inputs, ctx):
        d = inputs["dict"]
        if not isinstance(d, dict):
            raise NodeError(f"'dict' must be a dict, got {type(d).__name__}")
        missing = [k for k in self.outputs if k not in d]
        if missing and self.parameters["strict"]:
            raise NodeError(f"missing key(s): {missing}")
        return {k: d[k] for k in self.outputs if k in d}


DICT_NODES = [MakeDict, GetValue, SetValue, RemoveKey, ContainsKey, Keys, Values, Items, Merge, UnpackDict]
