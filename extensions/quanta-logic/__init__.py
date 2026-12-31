"""Logic extension. Data nodes (boolean values, comparisons, selection) are kept apart from event
nodes (routing and synchronizing events). Absorbs the former timing Gate, Barrier and Event
Counter; their old identifiers are aliases."""
from .nodes.boolean import BOOLEAN_NODES
from .nodes.events import EVENT_NODES
from .nodes.select import SELECT_NODES


def register(api):
    api.register_nodes(*BOOLEAN_NODES, *SELECT_NODES, *EVENT_NODES)
