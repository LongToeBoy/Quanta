import random

from quanta.sdk import Node, Output, Parameter


class RandomNumber(Node):
    """Generates a uniformly distributed random float."""

    identifier = "quanta.random.uniform"
    display_name = "Random Number"
    category = "Random/Generators"
    version = "1.0.0"

    outputs = {
        "value": Output("core.float")
    }

    parameters = {
        "minimum": Parameter(
            "float", default=0.0, runtime_mutable=True
        ),
        "maximum": Parameter(
            "float", default=1.0, runtime_mutable=True
        )
    }

    auto = "once"
    deterministic = False
    run_in_thread = False

    def process(self, inputs, context):
        return {
            "value": random.uniform(
                self.parameters["minimum"],
                self.parameters["maximum"]
            )
        }


def register(api):
    api.register_node(RandomNumber)