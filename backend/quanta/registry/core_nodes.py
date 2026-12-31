"""Structural node types of subgraphs: the instance and its Group Input/Output boundary nodes.

They are registered so that port checks and the catalog know about them, but they never execute:
validation and the engine flatten every subgraph first (see ``quanta.graph.subgraph``). Their
ports are always dynamic; an instance's ports come from its definition's interface, and a group
node's ports are the interface with the directions swapped.
"""
from __future__ import annotations

from typing import ClassVar

from quanta.sdk.node import Node, NodeError

_ALL = {"inputs": True, "outputs": True, "event_inputs": True, "event_outputs": True}


class _Structural(Node):
    structural: ClassVar[bool] = True
    category = "Subgraphs"
    dynamic_interface = _ALL
    run_in_thread = False

    def process(self, inputs, context):
        raise NodeError("subgraph structure nodes are flattened before execution and never run")


class SubgraphInstance(_Structural):
    identifier = "core.subgraph"
    display_name = "Subgraph"
    description = "An instance of a subgraph definition. Its ports are the definition's interface."


class GroupInput(_Structural):
    identifier = "core.group_input"
    display_name = "Group Input"
    description = "Inside a subgraph: provides the subgraph's inputs as outputs."


class GroupOutput(_Structural):
    identifier = "core.group_output"
    display_name = "Group Output"
    description = "Inside a subgraph: its inputs become the subgraph's outputs."


CORE_NODES = (SubgraphInstance, GroupInput, GroupOutput)
