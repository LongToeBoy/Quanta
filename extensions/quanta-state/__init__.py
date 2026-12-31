"""State extension. Every node keeps its state on the instance: two nodes never share it, and
``reset()`` (run start) restores the initial state. Absorbs the former demo Counter and Delay and
timing Sample; their old identifiers are aliases."""
from .nodes.buffers import BUFFER_NODES
from .nodes.detectors import DETECTOR_NODES
from .nodes.memory import MEMORY_NODES


def register(api):
    api.register_nodes(*MEMORY_NODES, *BUFFER_NODES, *DETECTOR_NODES)
