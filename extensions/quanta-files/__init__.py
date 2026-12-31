"""Files extension: filesystem operations with one documented path-resolution rule."""
from .nodes.io import IO_NODES
from .nodes.manage import MANAGE_NODES
from .nodes.paths import PATH_NODES
from .nodes.watch import WATCH_NODES


def register(api):
    api.register_nodes(*IO_NODES, *MANAGE_NODES, *PATH_NODES, *WATCH_NODES)
