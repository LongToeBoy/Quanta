"""Processes extension: command execution and persistent subprocess handles."""
from .nodes.handle import PROCESS_TYPE
from .nodes.commands import PROCESS_NODES


def register(api):
    api.register_type(PROCESS_TYPE)
    api.register_nodes(*PROCESS_NODES)
