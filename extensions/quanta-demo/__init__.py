"""Demo extension. Uses only the public SDK, exactly like a third-party extension."""
from .nodes.basic import ALL_NODES


def register(api):
    api.register_nodes(*ALL_NODES)
