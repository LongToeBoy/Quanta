"""Timing extension: clocks and coordination nodes. Nothing here is privileged; any extension
can implement its own clocks or synchronization logic the same way."""
from .nodes.clocks import CLOCK_NODES
from .nodes.coordination import COORDINATION_NODES


def register(api):
    api.register_nodes(*CLOCK_NODES, *COORDINATION_NODES)
