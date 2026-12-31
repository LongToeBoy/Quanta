"""Serial extension: persistent serial connections, streaming reception, simulated devices."""
from .nodes.handle import SERIAL_TYPE
from .nodes.nodes import NODES


def register(api):
    api.register_type(SERIAL_TYPE)
    api.register_nodes(*NODES)
