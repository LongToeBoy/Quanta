"""Serialization extension. Decoders only ever produce plain data (None, bool, int, float, str,
bytes, list, dict): no pickle, no class hooks, no MessagePack extension types."""
from .nodes.formats import SERIALIZATION_NODES


def register(api):
    api.register_nodes(*SERIALIZATION_NODES)
