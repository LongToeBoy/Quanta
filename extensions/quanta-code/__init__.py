"""quanta.code: run user-written Python inside a workflow (not sandboxed; see the node description)."""
from .python_node import PythonCode, generate_template


def register(api):
    api.register_nodes(PythonCode)
