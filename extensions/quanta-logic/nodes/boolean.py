"""Boolean values and comparisons (data, not events)."""
from __future__ import annotations

import operator

from quanta.sdk import Input, Node, NodeError, Output, Parameter


def _bool(v, name: str) -> bool:
    if not isinstance(v, bool):
        raise NodeError(f"'{name}' must be a bool, got {type(v).__name__}")
    return v


class BoolConstant(Node):
    """Publishes a configured boolean."""
    identifier = "quanta.logic.bool_constant"
    display_name = "Boolean"
    category = "Logic/Boolean"
    outputs = {"value": Output("core.bool")}
    parameters = {"value": Parameter("bool", default=False, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"value": self.parameters["value"]}


def _gate(ident: str, name: str, op, doc: str):
    def process(self, inputs, ctx):
        return {"result": op(_bool(inputs["a"], "a"), _bool(inputs["b"], "b"))}

    return type(name, (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name,
        "category": "Logic/Boolean", "inputs": {"a": Input("core.bool"), "b": Input("core.bool")},
        "outputs": {"result": Output("core.bool")}, "run_in_thread": False, "process": process})


And = _gate("quanta.logic.and", "AND", lambda a, b: a and b, "True when both a and b are true.")
Or = _gate("quanta.logic.or", "OR", lambda a, b: a or b, "True when a or b (or both) is true.")
Xor = _gate("quanta.logic.xor", "XOR", operator.xor, "True when exactly one of a and b is true.")


class Not(Node):
    """Logical negation."""
    identifier = "quanta.logic.not"
    display_name = "NOT"
    category = "Logic/Boolean"
    inputs = {"value": Input("core.bool")}
    outputs = {"result": Output("core.bool")}
    run_in_thread = False

    def process(self, inputs, ctx):
        return {"result": not _bool(inputs["value"], "value")}


def _compare(ident: str, name: str, op, doc: str, *, ordered: bool):
    def process(self, inputs, ctx):
        a, b = inputs["a"], inputs["b"]
        tol = self.parameters.get("tolerance", 0.0)
        num = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b))
        if tol and num and not ordered:
            eq = abs(a - b) <= tol
            return {"result": eq if op is operator.eq else not eq}
        try:
            return {"result": bool(op(a, b))}
        except TypeError:
            raise NodeError(f"cannot compare {type(a).__name__} with {type(b).__name__}") from None

    params = {} if ordered else {"tolerance": Parameter(
        "float", default=0.0, minimum=0.0, runtime_mutable=True,
        description="numbers within this distance count as equal (0 = exact)")}
    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name,
        "category": "Logic/Compare", "inputs": {"a": Input("core.any"), "b": Input("core.any")},
        "outputs": {"result": Output("core.bool")}, "parameters": params,
        "run_in_thread": False, "process": process})


CMP = "Numbers compare numerically; strings, lists and other values by Python's ordering. " \
      "Values that cannot be ordered (a string and a number) fail the activation."
Equal = _compare("quanta.logic.equal", "Equal", operator.eq, "a == b (Python equality; see tolerance).",
                 ordered=False)
NotEqual = _compare("quanta.logic.not_equal", "Not Equal", operator.ne, "a != b (see tolerance).", ordered=False)
Greater = _compare("quanta.logic.greater", "Greater Than", operator.gt, "a > b. " + CMP, ordered=True)
Less = _compare("quanta.logic.less", "Less Than", operator.lt, "a < b. " + CMP, ordered=True)
GreaterEqual = _compare("quanta.logic.greater_equal", "Greater or Equal", operator.ge, "a >= b. " + CMP, ordered=True)
LessEqual = _compare("quanta.logic.less_equal", "Less or Equal", operator.le, "a <= b. " + CMP, ordered=True)

BOOLEAN_NODES = [BoolConstant, And, Or, Xor, Not, Equal, NotEqual, Greater, Less, GreaterEqual, LessEqual]
