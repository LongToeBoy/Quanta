"""Raw USB nodes (pyusb). Blocking transfers run in worker threads with a timeout."""
from __future__ import annotations

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import backend
from .backend import parse_id
from .handles import UsbHandle

CAT = "Hardware/USB"
DEV = "quanta.usb.device"
EP_TYPES = ("control", "isochronous", "bulk", "interrupt")


def _id_params():
    return {"vid": Parameter("string", default="", description="vendor id in hex, e.g. 0x2341; empty = any"),
            "pid": Parameter("string", default="", description="product id in hex; empty = any"),
            "serial_number": Parameter("string", default="", description="empty = any"),
            "bus": Parameter("int", default=-1, minimum=-1, maximum=255, description="-1 = any"),
            "address": Parameter("int", default=-1, minimum=-1, maximum=255, description="-1 = any")}


def summary(dev) -> dict:
    b = backend.usb()
    return {"vid": dev.idVendor, "pid": dev.idProduct, "vid_hex": f"0x{dev.idVendor:04x}",
            "pid_hex": f"0x{dev.idProduct:04x}", "bus": getattr(dev, "bus", None),
            "address": getattr(dev, "address", None), "serial_number": b.get_string(dev, "serial_number"),
            "manufacturer": b.get_string(dev, "manufacturer"), "product": b.get_string(dev, "product"),
            "device_class": getattr(dev, "bDeviceClass", None)}


def matching(p: dict) -> list:
    vid, pid = parse_id(p["vid"], "vid"), parse_id(p["pid"], "pid")
    out = []
    for d in backend.usb().find():
        if vid is not None and d.idVendor != vid or pid is not None and d.idProduct != pid:
            continue
        if p["bus"] >= 0 and getattr(d, "bus", None) != p["bus"]:
            continue
        if p["address"] >= 0 and getattr(d, "address", None) != p["address"]:
            continue
        if p["serial_number"] and backend.usb().get_string(d, "serial_number") != p["serial_number"]:
            continue
        out.append(d)
    return out


def descriptors(dev) -> list[dict]:
    configs = []
    for cfg in dev:
        intfs = []
        for intf in cfg:
            eps = [{"address": ep.bEndpointAddress, "address_hex": f"0x{ep.bEndpointAddress:02x}",
                    "direction": "in" if ep.bEndpointAddress & 0x80 else "out",
                    "type": EP_TYPES[ep.bmAttributes & 3], "max_packet_size": ep.wMaxPacketSize}
                   for ep in intf]
            intfs.append({"number": intf.bInterfaceNumber, "alternate_setting": intf.bAlternateSetting,
                          "class": intf.bInterfaceClass, "subclass": intf.bInterfaceSubClass,
                          "protocol": intf.bInterfaceProtocol, "endpoints": eps})
        configs.append({"value": cfg.bConfigurationValue, "interfaces": intfs})
    return configs


class UsbDiscover(Node):
    """Lists connected USB devices matching the filters. Strings (serial number, manufacturer,
    product) are None when the operating system does not allow reading them."""
    identifier = "quanta.usb.discover"
    display_name = "USB Discover"
    category = CAT
    outputs = {"devices": Output("core.list"), "count": Output("core.int")}
    parameters = _id_params()

    def process(self, inputs, ctx):
        devs = [summary(d) for d in matching(self.parameters)]
        return {"devices": devs, "count": len(devs)}


class UsbOpen(Node):
    """Opens the matching device (``index`` picks among several), selects a configuration and
    claims ``interface``. ``detach_kernel_driver`` (Linux only) detaches a kernel driver that
    holds the interface and reattaches it at close; drivers are never replaced."""
    identifier = "quanta.usb.open"
    display_name = "USB Open"
    category = CAT
    side_effects = True
    outputs = {"device": Output(DEV), "info": Output("core.dict")}
    parameters = {**_id_params(),
                  "index": Parameter("int", default=0, minimum=0, description="which match, in discovery order"),
                  "configuration": Parameter("int", default=0, minimum=0, maximum=255,
                                             description="0 = keep the active one (or the first)"),
                  "interface": Parameter("int", default=0, minimum=0, maximum=255),
                  "alternate_setting": Parameter("int", default=0, minimum=0, maximum=255),
                  "detach_kernel_driver": Parameter("bool", default=False),
                  "timeout": Parameter("int", default=1000, minimum=1, maximum=600000, unit="ms",
                                       description="default transfer timeout (libusb treats 0 as forever, "
                                                   "so the minimum is 1)")}

    def process(self, inputs, ctx):
        p = self.parameters
        devs = matching(p)
        if len(devs) <= p["index"]:
            raise NodeError(f"no USB device matches (found {len(devs)})")
        dev, b = devs[p["index"]], backend.usb()
        i = p["interface"]
        detached = claimed = False
        try:
            if p["configuration"]:
                dev.set_configuration(p["configuration"])
            else:
                try:
                    dev.get_active_configuration()
                except b.errors():
                    dev.set_configuration()
            if p["detach_kernel_driver"]:
                try:
                    if dev.is_kernel_driver_active(i):
                        dev.detach_kernel_driver(i)
                        detached = True
                except NotImplementedError:
                    pass
            b.claim(dev, i)
            claimed = True
            if p["alternate_setting"]:
                dev.set_interface_altsetting(i, p["alternate_setting"])
        except (*b.errors(), ValueError) as exc:
            # undo what succeeded: no handle exists yet that could do it later
            for undo in ((lambda: b.release(dev, i)) if claimed else None,
                         (lambda: dev.attach_kernel_driver(i)) if detached else None,
                         lambda: b.dispose(dev)):
                try:
                    undo and undo()
                except Exception:  # noqa: BLE001
                    pass
            raise NodeError(f"cannot open USB device 0x{dev.idVendor:04x}:0x{dev.idProduct:04x}: {exc} "
                            "(check permissions and that it uses a libusb-compatible driver)") from None
        h = ctx.own(UsbHandle(dev, i, f"{dev.idVendor:04x}:{dev.idProduct:04x}", detached, p["timeout"]))
        return {"device": h, "info": summary(dev)}


class UsbInfo(Node):
    """Identifiers plus configuration, interface and endpoint descriptors of an open device."""
    identifier = "quanta.usb.info"
    display_name = "USB Device Information"
    category = CAT
    inputs = {"device": Input(DEV)}
    outputs = {"device": Output(DEV), "info": Output("core.dict"), "configurations": Output("core.list")}

    def process(self, inputs, ctx):
        h: UsbHandle = inputs["device"]
        configs = h.io(descriptors)
        return {"device": h, "info": summary(h.dev), "configurations": configs}


def _endpoint(h: UsbHandle, ep: int, direction: str) -> int:
    if ep:
        return ep
    for cfg in h.io(descriptors):
        for intf in cfg["interfaces"]:
            if intf["number"] == h.interface:
                for e in intf["endpoints"]:
                    if e["direction"] == direction and e["type"] in ("bulk", "interrupt"):
                        return e["address"]
    raise NodeError(f"interface {h.interface} has no bulk or interrupt {direction} endpoint; set endpoint")


def _timeout(h, t):
    return max(1, h.timeout_ms if t < 0 else t)  # libusb: 0 would mean wait forever


class UsbRead(Node):
    """Reads up to ``size`` bytes from an IN endpoint (0 = the interface's first bulk or
    interrupt IN endpoint). A timeout returns empty data with ``timed_out``."""
    identifier = "quanta.usb.read"
    display_name = "USB Read"
    category = CAT
    inputs = {"device": Input(DEV)}
    outputs = {"device": Output(DEV), "data": Output("core.bytes"), "timed_out": Output("core.bool")}
    parameters = {"endpoint": Parameter("int", default=0, minimum=0, maximum=255, description="e.g. 129 for 0x81"),
                  "size": Parameter("int", default=64, minimum=1, maximum=16 * 1024 * 1024, unit="B"),
                  "timeout": Parameter("int", default=-1, minimum=-1, maximum=600000, unit="ms",
                                       description="-1 = the device's default")}

    def process(self, inputs, ctx):
        h: UsbHandle = inputs["device"]
        p = self.parameters
        ep = _endpoint(h, p["endpoint"], "in")
        try:
            data = bytes(h.io(lambda d: d.read(ep, p["size"], _timeout(h, p["timeout"]))))
        except TimeoutError:
            return {"device": h, "data": b"", "timed_out": True}
        ctx.count("bytes", len(data))
        return {"device": h, "data": data, "timed_out": False}


class UsbWrite(Node):
    """Writes bytes to an OUT endpoint (0 = the first bulk or interrupt OUT endpoint)."""
    identifier = "quanta.usb.write"
    display_name = "USB Write"
    category = CAT
    side_effects = True
    inputs = {"device": Input(DEV), "data": Input("core.any", description="bytes, string or list of 0-255")}
    outputs = {"device": Output(DEV), "bytes_written": Output("core.int")}
    parameters = {"endpoint": Parameter("int", default=0, minimum=0, maximum=255, description="e.g. 1 for 0x01"),
                  "timeout": UsbRead.parameters["timeout"], "encoding": Parameter("string", default="utf-8")}

    def process(self, inputs, ctx):
        h: UsbHandle = inputs["device"]
        p = self.parameters
        data = to_bytes(inputs["data"], p["encoding"])
        ep = _endpoint(h, p["endpoint"], "out")
        try:
            n = h.io(lambda d: d.write(ep, data, _timeout(h, p["timeout"])))
        except TimeoutError:
            raise NodeError(f"{h}: write timed out") from None
        ctx.count("bytes", n)
        return {"device": h, "bytes_written": n}


class UsbControl(Node):
    """A control transfer. Bit 7 of ``request_type`` selects the direction: device-to-host
    (IN, e.g. 0xC0 = 192) reads ``length`` bytes; host-to-device (OUT, e.g. 0x40 = 64) sends
    ``data``."""
    identifier = "quanta.usb.control"
    display_name = "USB Control Transfer"
    category = CAT
    side_effects = True
    inputs = {"device": Input(DEV), "data": Input("core.any", optional=True)}
    outputs = {"device": Output(DEV), "data": Output("core.bytes", description="IN transfers"),
               "bytes_written": Output("core.int", description="OUT transfers")}
    parameters = {"request_type": Parameter("int", default=0xC0, minimum=0, maximum=255),
                  "request": Parameter("int", default=0, minimum=0, maximum=255),
                  "value": Parameter("int", default=0, minimum=0, maximum=0xFFFF),
                  "index": Parameter("int", default=0, minimum=0, maximum=0xFFFF),
                  "length": Parameter("int", default=64, minimum=0, maximum=0xFFFF, unit="B"),
                  "timeout": UsbRead.parameters["timeout"]}

    def process(self, inputs, ctx):
        h: UsbHandle = inputs["device"]
        p = self.parameters
        t = _timeout(h, p["timeout"])
        is_in = bool(p["request_type"] & 0x80)
        payload = p["length"] if is_in else to_bytes(inputs.get("data"), "utf-8")
        try:
            r = h.io(lambda d: d.ctrl_transfer(p["request_type"], p["request"], p["value"], p["index"], payload, t))
        except TimeoutError:
            raise NodeError(f"{h}: control transfer timed out") from None
        if is_in:
            return {"device": h, "data": bytes(r), "bytes_written": 0}
        return {"device": h, "data": b"", "bytes_written": int(r or 0)}


class UsbClose(Node):
    """Releases the interface and closes the device now (also done when the run ends)."""
    identifier = "quanta.usb.close"
    display_name = "USB Close"
    category = CAT
    side_effects = True
    inputs = {"device": Input(DEV)}
    outputs = {"closed": Output("core.bool")}

    def process(self, inputs, ctx):
        return {"closed": inputs["device"].close("closed by USB Close")}


def to_bytes(value, encoding: str) -> bytes:
    if value is None:
        return b""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode(encoding)
    if isinstance(value, list) and all(isinstance(x, int) and 0 <= x <= 255 for x in value):
        return bytes(value)
    raise NodeError(f"cannot send a {type(value).__name__}: use bytes, a string or a list of 0-255 integers")


USB_NODES = [UsbDiscover, UsbInfo, UsbOpen, UsbRead, UsbWrite, UsbControl, UsbClose]
