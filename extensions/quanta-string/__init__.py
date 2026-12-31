"""Strings extension. An ordinary extension: it uses only the public SDK and the standard library."""
from .nodes.text import STRING_NODES


def register(api):
    api.register_nodes(*STRING_NODES)
