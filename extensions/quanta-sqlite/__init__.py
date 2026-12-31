"""SQLite extension: one connection handle, explicit transactions, parameterized SQL."""
from .nodes.connection import CONNECTION_TYPE
from .nodes.nodes import NODES


def register(api):
    api.register_type(CONNECTION_TYPE)
    api.register_nodes(*NODES)
