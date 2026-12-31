"""Network extension: TCP, UDP, WebSockets, HTTP listener and MQTT on the engine's event loop."""
from .nodes.common import TYPES
from .nodes.http_server import HTTP_NODES
from .nodes.mqtt import MQTT_NODES
from .nodes.tcp import TCP_NODES
from .nodes.udp import UDP_NODES
from .nodes.ws import WS_NODES


def register(api):
    for t in TYPES:
        api.register_type(t)
    api.register_nodes(*TCP_NODES, *UDP_NODES, *WS_NODES, *HTTP_NODES, *MQTT_NODES)
