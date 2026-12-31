"""Statistics over a list of numbers (``core.list``). Booleans and non-numbers are rejected.
An empty list fails Mean, Median, Variance and Standard Deviation; Sum gives 0 and Product 1."""
from __future__ import annotations

import math
import statistics

from quanta.sdk import Input, Node, NodeError, Output, Parameter


def _numbers(v) -> list:
    if not isinstance(v, (list, tuple)):
        raise NodeError(f"expected a list of numbers, got {type(v).__name__}")
    for i, x in enumerate(v):
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise NodeError(f"item {i} is not a number ({type(x).__name__})")
    return list(v)


KIND = Parameter("choice", default="sample", choices=["sample", "population"],
                 description="sample divides by n - 1 (needs 2 values), population by n")


def _stat(ident: str, name: str, fn, doc: str, *, out: str = "core.float", kind: bool = False, minimum: int = 1):
    def process(self, inputs, ctx):
        xs = _numbers(inputs["values"])
        need = 2 if kind and self.parameters["kind"] == "sample" else minimum
        if len(xs) < need:
            raise NodeError(f"{name} needs at least {need} value(s), got {len(xs)}")
        r = fn(xs, self.parameters["kind"]) if kind else fn(xs)
        return {"result": float(r) if out == "core.float" else r}

    return type(name.replace(" ", ""), (Node,), {
        "__doc__": doc, "__module__": __name__, "identifier": ident, "display_name": name,
        "category": "Math/Statistics", "inputs": {"values": Input("core.list", "a list of numbers")},
        "outputs": {"result": Output(out)}, "parameters": {"kind": KIND} if kind else {},
        "run_in_thread": False, "process": process})


def _variance(xs, kind):
    return statistics.variance(xs) if kind == "sample" else statistics.pvariance(xs)


def _stdev(xs, kind):
    return statistics.stdev(xs) if kind == "sample" else statistics.pstdev(xs)


STATISTICS_NODES = [
    _stat("quanta.math.mean", "Mean", statistics.fmean, "Arithmetic mean."),
    _stat("quanta.math.median", "Median", statistics.median, "Middle value (mean of the two middle values for even n)."),
    _stat("quanta.math.variance", "Variance", _variance, "Variance (sample or population).", kind=True),
    _stat("quanta.math.stdev", "Standard Deviation", _stdev, "Standard deviation (sample or population).", kind=True),
    _stat("quanta.math.sum", "Sum", sum, "Sum of the values (0 for an empty list); "
          "integers stay integers.", out="core.number", minimum=0),
    _stat("quanta.math.product", "Product", math.prod, "Product of the values (1 for an empty list).",
          out="core.number", minimum=0),
]
