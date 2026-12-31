"""Collections extension. Inputs are never mutated: every node that "modifies" a list or a dict
publishes a new (shallow) copy, so upstream values stay as they were published."""
from .nodes.dicts import DICT_NODES
from .nodes.lists import LIST_NODES


def register(api):
    api.register_nodes(*LIST_NODES, *DICT_NODES)
