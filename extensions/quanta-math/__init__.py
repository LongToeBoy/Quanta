"""Math extension. Standard library only. Absorbs the former demo Constant, Add, Multiply and
Int to Float nodes (their old identifiers are aliases, so saved workflows keep loading)."""
from .nodes.arithmetic import ARITHMETIC_NODES
from .nodes.functions import FUNCTION_NODES
from .nodes.statistics import STATISTICS_NODES


def register(api):
    api.register_nodes(*ARITHMETIC_NODES, *FUNCTION_NODES, *STATISTICS_NODES)
