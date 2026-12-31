"""USB and HID extension. pyusb and hidapi are imported only when a node needs them."""
from .nodes.handles import HID_TYPE, USB_TYPE
from .nodes.hid_nodes import HID_NODES
from .nodes.usb_nodes import USB_NODES


def register(api):
    api.register_type(USB_TYPE)
    api.register_type(HID_TYPE)
    api.register_nodes(*USB_NODES, *HID_NODES)
