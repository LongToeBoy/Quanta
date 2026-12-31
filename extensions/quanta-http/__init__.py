"""HTTP extension. ``httpx`` is declared in quanta.toml and installed through the extension manager;
it is imported only here, so a missing dependency is reported before any of this code runs."""
from .http import HTTP_NODES, JSON_TYPE


def register(api):
    api.register_type(JSON_TYPE)
    api.register_nodes(*HTTP_NODES)
