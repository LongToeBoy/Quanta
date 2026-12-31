"""Controls extension: buttons, switches, sliders, inputs and selections operated from the editor
or the dashboard, emitting typed values through ordinary ports."""
from .nodes.nodes import CONTROL_NODES


def register(api):
    api.register_nodes(*CONTROL_NODES)
