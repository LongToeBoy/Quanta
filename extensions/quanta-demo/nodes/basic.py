from __future__ import annotations

import asyncio
import random

from quanta.sdk import Input, Node, NodeError, Output, Parameter


class Constant(Node):
    """Emits a configured float."""
    identifier = "quanta.demo.constant"
    display_name = "Constant"
    category = "Demo/Values"
    outputs = {"value": Output("core.float")}
    parameters = {"value": Parameter("float", default=0.0, runtime_mutable=True)}
    run_in_thread = False

    def process(self, inputs, context):
        return {"value": self.parameters["value"]}


class Add(Node):
    """(a + b) * scale."""
    identifier = "quanta.demo.add"
    display_name = "Add"
    category = "Demo/Math"
    inputs = {"a": Input("core.float"), "b": Input("core.float")}
    outputs = {"result": Output("core.float")}
    parameters = {"scale": Parameter("float", default=1.0)}
    run_in_thread = False

    def process(self, inputs, context):
        return {"result": (inputs["a"] + inputs["b"]) * self.parameters["scale"]}


class Multiply(Node):
    """a * b."""
    identifier = "quanta.demo.multiply"
    display_name = "Multiply"
    category = "Demo/Math"
    inputs = {"a": Input("core.float"), "b": Input("core.float")}
    outputs = {"result": Output("core.float")}
    run_in_thread = False

    def process(self, inputs, context):
        return {"result": inputs["a"] * inputs["b"]}


class ToFloat(Node):
    """Explicit integer to float conversion."""
    identifier = "quanta.demo.to_float"
    display_name = "Int to Float"
    category = "Demo/Convert"
    inputs = {"value": Input("core.int")}
    outputs = {"value": Output("core.float")}
    run_in_thread = False

    def process(self, inputs, context):
        return {"value": float(inputs["value"])}


class Display(Node):
    """Shows the incoming value in the run log / UI."""
    identifier = "quanta.demo.display"
    display_name = "Display"
    category = "Demo/Output"
    inputs = {"value": Input("core.any")}
    parameters = {"label": Parameter("string", default="")}
    run_in_thread = False

    def process(self, inputs, context):
        label = self.parameters["label"]
        text = f"{label}: {inputs['value']!r}" if label else repr(inputs["value"])
        context.show("text", {"text": text})
        return {}


class Counter(Node):
    """Emits start, start+step, ... on successive ticks."""
    identifier = "quanta.demo.counter"
    display_name = "Counter"
    category = "Demo/State"
    outputs = {"count": Output("core.int")}
    parameters = {"start": Parameter("int", default=0), "step": Parameter("int", default=1)}
    stateful = True
    deterministic = False
    run_in_thread = False

    def reset(self):
        self._n = self.parameters["start"]

    def process(self, inputs, context):
        value = self._n
        self._n += self.parameters["step"]
        return {"count": value}


class Delay(Node):
    """Clocked unit delay. Each @exec event publishes the value latched at that moment
    (the input's previous publication), or ``initial`` before the first one. Its input never
    causes an activation, so it is a state boundary and may close feedback loops."""
    identifier = "quanta.demo.delay"
    display_name = "Delay"
    category = "Demo/State"
    inputs = {"value": Input("core.float", optional=True)}
    outputs = {"value": Output("core.float")}
    parameters = {"initial": Parameter("float", default=0.0)}
    auto = "never"
    state_boundary = True
    run_in_thread = False

    def process(self, inputs, context):
        return {"value": inputs.get("value", self.parameters["initial"])}


class Wait(Node):
    """Asynchronously waits, then passes its input through. For concurrency and cancellation tests."""
    identifier = "quanta.demo.wait"
    display_name = "Wait"
    category = "Demo/Time"
    inputs = {"value": Input("core.any", optional=True)}
    outputs = {"value": Output("core.any")}
    parameters = {"seconds": Parameter("float", default=0.1, minimum=0.0, unit="s")}
    deterministic = False
    concurrent_safe = True

    async def process(self, inputs, context):
        await asyncio.sleep(self.parameters["seconds"])
        return {"value": inputs.get("value")}


class Fail(Node):
    """Always fails. For error-handling tests."""
    identifier = "quanta.demo.fail"
    display_name = "Fail"
    category = "Demo/Testing"
    inputs = {"value": Input("core.any", optional=True)}
    outputs = {"value": Output("core.float")}
    parameters = {"message": Parameter("string", default="deliberate failure")}
    run_in_thread = False

    def process(self, inputs, context):
        raise NodeError(self.parameters["message"])


class Random(Node):
    """Seeded uniform random float in [minimum, maximum). The same seed gives the same sequence;
    the bounds can change while the run is live."""
    identifier = "quanta.demo.random"
    display_name = "Random"
    category = "Demo/Values"
    outputs = {"value": Output("core.float")}
    parameters = {
        "seed": Parameter("int", default=0),
        "minimum": Parameter("float", default=0.0, runtime_mutable=True),
        "maximum": Parameter("float", default=1.0, runtime_mutable=True),
    }
    stateful = True
    run_in_thread = False

    def reset(self):
        self._rng = random.Random(self.parameters["seed"])

    def process(self, inputs, context):
        lo, hi = self.parameters["minimum"], self.parameters["maximum"]
        return {"value": lo + self._rng.random() * (hi - lo)}


# Constant, Add, Multiply, ToFloat, Counter and Delay moved to quanta-math and
# quanta-state, which register the old identifiers as aliases.
ALL_NODES = [Display, Wait, Fail, Random]
