"""Visualization extension: display sinks that keep bounded histories and describe what to draw
as declarative specs, sent through rate-limited ctx.show(); the frontend renders them."""
from .nodes.nodes import VISUALIZATION_NODES


def register(api):
    api.register_nodes(*VISUALIZATION_NODES)
