"""Recording extension: record any workflow values with timestamps and replay them, so the same
processing workflow can run on live or recorded data."""
from .nodes.nodes import RECORDING_NODES


def register(api):
    api.register_nodes(*RECORDING_NODES)
