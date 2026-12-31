"""List nodes (category Collections/Lists). Indexes are 0-based; negative indexes count from the
end, as in Python."""
from __future__ import annotations

import operator

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import ITEM, ITEM_TYPE, MAX_ITEMS, as_int, as_list, pick

CAT = "Collections/Lists"
LIST = Input("core.list")


class MakeList(Node):
    """List constructor: one item per input, in port order. Add or remove inputs in the port
    editor. Rebuilds when any input is new (once every input has a value)."""
    identifier = "quanta.collections.make_list"
    display_name = "Make List"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"item0": Input("core.any"), "item1": Input("core.any")}
    outputs = {"list": Output("core.list")}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"list": [inputs.get(p) for p in self.inputs]}


class Append(Node):
    """A copy of the list with ``item`` added at the end."""
    identifier = "quanta.collections.append"
    display_name = "Append"
    category = CAT
    inputs = {"list": LIST, "item": Input("core.any")}
    outputs = {"list": Output("core.list")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"list": [*as_list(inputs["list"]), inputs["item"]]}


class Extend(Node):
    """A new list: the items of ``list`` followed by the items of ``other``."""
    identifier = "quanta.collections.extend"
    display_name = "Extend"
    category = CAT
    inputs = {"list": LIST, "other": Input("core.list")}
    outputs = {"list": Output("core.list")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"list": as_list(inputs["list"]) + as_list(inputs["other"], "other")}


class Insert(Node):
    """A copy of the list with ``item`` inserted before ``index`` (input or parameter). An index
    past the end appends."""
    identifier = "quanta.collections.insert"
    display_name = "Insert"
    category = CAT
    inputs = {"list": LIST, "item": Input("core.any"), "index": Input("core.int", optional=True)}
    outputs = {"list": Output("core.list")}
    parameters = {"index": Parameter("int", default=0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        out = as_list(inputs["list"])
        out.insert(as_int(pick(inputs, self.parameters, "index"), "index"), inputs["item"])
        return {"list": out}


class Remove(Node):
    """A copy of the list without one item: the first item equal to ``item`` (by value), or the
    item at index ``item`` (by index). ``missing`` decides what happens when there is none."""
    identifier = "quanta.collections.remove"
    display_name = "Remove"
    category = CAT
    inputs = {"list": LIST, "item": Input("core.any", "the value, or the index when removing by index")}
    outputs = {"list": Output("core.list"), "removed": Output("core.bool")}
    parameters = {"by": Parameter("choice", default="value", choices=["value", "index"]),
                  "missing": Parameter("choice", default="ignore", choices=["ignore", "error"],
                                       description="nothing to remove: publish the list unchanged, or fail")}
    run_in_thread = False

    def process(self, inputs, ctx):
        out = as_list(inputs["list"])
        try:
            if self.parameters["by"] == "index":
                del out[as_int(inputs["item"], "item")]
            else:
                out.remove(inputs["item"])
        except (ValueError, IndexError):
            if self.parameters["missing"] == "error":
                raise NodeError(f"{inputs['item']!r} is not in the list") from None
            return {"list": out, "removed": False}
        return {"list": out, "removed": True}


class GetItem(Node):
    """The item at ``index``. Out of range fails, unless ``default`` is set (non-null)."""
    identifier = "quanta.collections.get"
    display_name = "Get by Index"
    category = CAT
    type_vars = ITEM
    inputs = {"list": LIST, "index": Input("core.int", optional=True)}
    outputs = {"item": Output("$T")}
    parameters = {"index": Parameter("int", default=0, runtime_mutable=True),
                  "default": Parameter("json", default=None, description="published when out of range (null = fail)"),
                  "item_type": ITEM_TYPE}
    run_in_thread = False

    def process(self, inputs, ctx):
        xs, i = inputs["list"], as_int(pick(inputs, self.parameters, "index"), "index")
        as_list(xs)
        try:
            return {"item": xs[i]}
        except IndexError:
            if self.parameters["default"] is not None:
                return {"item": self.parameters["default"]}
            raise NodeError(f"index {i} is out of range for a list of {len(xs)}") from None


class SetItem(Node):
    """A copy of the list with the item at ``index`` replaced."""
    identifier = "quanta.collections.set"
    display_name = "Set by Index"
    category = CAT
    inputs = {"list": LIST, "item": Input("core.any"), "index": Input("core.int", optional=True)}
    outputs = {"list": Output("core.list")}
    parameters = {"index": Parameter("int", default=0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        out, i = as_list(inputs["list"]), as_int(pick(inputs, self.parameters, "index"), "index")
        try:
            out[i] = inputs["item"]
        except IndexError:
            raise NodeError(f"index {i} is out of range for a list of {len(out)}") from None
        return {"list": out}


class Slice(Node):
    """``list[start:stop:step]``. ``stop`` null means the end. Inputs override parameters."""
    identifier = "quanta.collections.slice"
    display_name = "Slice"
    category = CAT
    inputs = {"list": LIST, "start": Input("core.int", optional=True), "stop": Input("core.int", optional=True)}
    outputs = {"list": Output("core.list")}
    parameters = {"start": Parameter("int", default=0, runtime_mutable=True),
                  "stop": Parameter("json", default=None, description="an integer, or null for the end"),
                  "step": Parameter("int", default=1, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        xs = as_list(inputs["list"])
        start = as_int(pick(inputs, self.parameters, "start"), "start")
        stop = pick(inputs, self.parameters, "stop")
        if stop is not None:
            stop = as_int(stop, "stop")
        step = self.parameters["step"]
        if step == 0:
            raise NodeError("step must not be 0")
        return {"list": xs[start:stop:step]}


class Length(Node):
    """Number of items of a list, dict, string or bytes value."""
    identifier = "quanta.collections.length"
    display_name = "Length"
    category = CAT
    inputs = {"value": Input("core.any", "a list, dict, string or bytes")}
    outputs = {"length": Output("core.int")}
    run_in_thread = False

    def process(self, inputs, ctx):
        v = inputs["value"]
        if not isinstance(v, (list, tuple, dict, str, bytes, bytearray)):
            raise NodeError(f"{type(v).__name__} has no length")
        return {"length": len(v)}


class Sort(Node):
    """A sorted copy. ``key`` (optional) sorts a list of dicts by that field. Items that cannot be
    compared (numbers with strings) fail the activation."""
    identifier = "quanta.collections.sort"
    display_name = "Sort"
    category = CAT
    inputs = {"list": LIST}
    outputs = {"list": Output("core.list")}
    parameters = {"descending": Parameter("bool", default=False, runtime_mutable=True),
                  "key": Parameter("string", default="", description="field to sort dicts by (empty = the items)")}
    run_in_thread = False

    def process(self, inputs, ctx):
        xs, key = as_list(inputs["list"]), self.parameters["key"]
        try:
            kf = (lambda d: d[key]) if key else None
            return {"list": sorted(xs, key=kf, reverse=self.parameters["descending"])}
        except TypeError as exc:
            raise NodeError(f"cannot sort: {exc}") from None
        except (KeyError, IndexError):
            raise NodeError(f"an item has no field '{key}'") from None


class Reverse(Node):
    """A copy in reverse order."""
    identifier = "quanta.collections.reverse"
    display_name = "Reverse"
    category = CAT
    inputs = {"list": LIST}
    outputs = {"list": Output("core.list")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"list": as_list(inputs["list"])[::-1]}


class Contains(Node):
    """True when the list has an item equal to ``item``."""
    identifier = "quanta.collections.contains"
    display_name = "Contains"
    category = CAT
    inputs = {"list": LIST, "item": Input("core.any")}
    outputs = {"result": Output("core.bool")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"result": inputs["item"] in as_list(inputs["list"])}


OPS = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt, ">=": operator.ge,
       "<=": operator.le, "contains": lambda a, b: b in a, "in": lambda a, b: a in b,
       "truthy": lambda a, b: bool(a), "is_null": lambda a, b: a is None, "not_null": lambda a, b: a is not None}


class Filter(Node):
    """Keeps the items for which ``item <op> value`` holds (``truthy``, ``is_null`` and ``not_null``
    ignore ``value``). With ``key`` set, a dict item is tested by that field; items without it are
    dropped. Items that cannot be compared are dropped and counted as ``incomparable``."""
    identifier = "quanta.collections.filter"
    display_name = "Filter"
    category = CAT
    inputs = {"list": LIST, "value": Input("core.any", "overrides the value parameter", optional=True)}
    outputs = {"list": Output("core.list"), "rejected": Output("core.list")}
    parameters = {"op": Parameter("choice", default="==", choices=list(OPS), runtime_mutable=True),
                  "value": Parameter("json", default=None, runtime_mutable=True),
                  "key": Parameter("string", default="", description="dict field to test (empty = the item)")}
    run_in_thread = False

    def process(self, inputs, ctx):
        op, key = OPS[self.parameters["op"]], self.parameters["key"]
        ref = pick(inputs, self.parameters, "value")
        keep, rej = [], []
        for x in as_list(inputs["list"]):
            if key:
                if not isinstance(x, dict) or key not in x:
                    rej.append(x)
                    continue
                subject = x[key]
            else:
                subject = x
            try:
                (keep if op(subject, ref) else rej).append(x)
            except TypeError:
                ctx.count("incomparable")
                rej.append(x)
        return {"list": keep, "rejected": rej}


class Unpack(Node):
    """Publishes the list's items on the outputs, in port order. Add outputs in the port editor
    (all ``$T`` unless set otherwise). ``strict`` requires the list to have exactly as many
    items as outputs; otherwise extra items are ignored and outputs without an item are not
    published."""
    identifier = "quanta.collections.unpack"
    display_name = "Unpack List"
    category = CAT
    type_vars = ITEM
    dynamic_interface = {"outputs": True}
    inputs = {"list": LIST}
    outputs = {"item0": Output("$T"), "item1": Output("$T")}
    parameters = {"strict": Parameter("bool", default=True), "item_type": ITEM_TYPE}
    run_in_thread = False

    def process(self, inputs, ctx):
        xs, outs = as_list(inputs["list"]), list(self.outputs)
        if self.parameters["strict"] and len(xs) != len(outs):
            raise NodeError(f"expected {len(outs)} items, got {len(xs)}")
        return dict(zip(outs, xs))


class Range(Node):
    """The integers start, start + step, ... below stop (above it for a negative step)."""
    identifier = "quanta.collections.range"
    display_name = "Range"
    category = CAT
    inputs = {"start": Input("core.int", optional=True), "stop": Input("core.int", optional=True)}
    outputs = {"list": Output("core.list")}
    parameters = {"start": Parameter("int", default=0, runtime_mutable=True),
                  "stop": Parameter("int", default=10, runtime_mutable=True),
                  "step": Parameter("int", default=1, runtime_mutable=True)}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        start = as_int(pick(inputs, self.parameters, "start"), "start")
        stop = as_int(pick(inputs, self.parameters, "stop"), "stop")
        step = self.parameters["step"]
        if step == 0:
            raise NodeError("step must not be 0")
        r = range(start, stop, step)
        if len(r) > MAX_ITEMS:
            raise NodeError(f"range has {len(r)} items (maximum {MAX_ITEMS})")
        return {"list": list(r)}


class Zip(Node):
    """Pairs up the input lists item by item: [[a0, b0], [a1, b1], ...]. Add inputs in the port
    editor. ``strict`` requires equal lengths; otherwise the result is as long as the shortest."""
    identifier = "quanta.collections.zip"
    display_name = "Zip"
    category = CAT
    dynamic_interface = {"inputs": True}
    inputs = {"a": Input("core.list"), "b": Input("core.list")}
    outputs = {"list": Output("core.list")}
    parameters = {"strict": Parameter("bool", default=False)}
    auto = "any_new"
    run_in_thread = False

    def process(self, inputs, ctx):
        lists = [as_list(inputs[p], p) for p in self.inputs]
        if self.parameters["strict"] and len({len(x) for x in lists}) > 1:
            raise NodeError(f"lists differ in length: {[len(x) for x in lists]}")
        return {"list": [list(t) for t in zip(*lists)]}


LIST_NODES = [MakeList, Append, Extend, Insert, Remove, GetItem, SetItem, Slice, Length, Sort, Reverse, Contains,
              Filter, Unpack, Range, Zip]
