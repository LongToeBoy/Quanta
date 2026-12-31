"""HID nodes (hidapi). Reports are bytes; the first byte of an output or feature report is its
report id (0 for devices without numbered reports), which ``report_id`` adds for you."""
from __future__ import annotations

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import backend
from .backend import parse_id
from .handles import HidHandle
from .usb_nodes import to_bytes

CAT = "Hardware/HID"
DEV = "quanta.usb.hid_device"


def _info(d: dict) -> dict:
    path = d.get("path")
    return {"path": path.decode(errors="replace") if isinstance(path, bytes) else path,
            "vid": d.get("vendor_id"), "pid": d.get("product_id"),
            "vid_hex": f"0x{d.get('vendor_id', 0):04x}", "pid_hex": f"0x{d.get('product_id', 0):04x}",
            "serial_number": d.get("serial_number") or None, "manufacturer": d.get("manufacturer_string") or None,
            "product": d.get("product_string") or None, "usage_page": d.get("usage_page"),
            "usage": d.get("usage"), "interface_number": d.get("interface_number"),
            "release": d.get("release_number")}


def _filters():
    return {"vid": Parameter("string", default="", description="hex, e.g. 0x046d; empty = any"),
            "pid": Parameter("string", default="", description="hex; empty = any"),
            "serial_number": Parameter("string", default=""),
            "usage_page": Parameter("int", default=-1, minimum=-1, maximum=0xFFFF, description="-1 = any"),
            "usage": Parameter("int", default=-1, minimum=-1, maximum=0xFFFF, description="-1 = any")}


def _match(p) -> list[dict]:
    vid, pid = parse_id(p["vid"], "vid") or 0, parse_id(p["pid"], "pid") or 0
    out = []
    for d in backend.hid().enumerate(vid, pid):
        i = _info(d)
        if p["serial_number"] and i["serial_number"] != p["serial_number"]:
            continue
        if p["usage_page"] >= 0 and i["usage_page"] != p["usage_page"]:
            continue
        if p["usage"] >= 0 and i["usage"] != p["usage"]:
            continue
        out.append(i)
    return out


class HidDiscover(Node):
    """Lists HID devices (one entry per HID interface or top-level collection)."""
    identifier = "quanta.usb.hid_discover"
    display_name = "HID Discover"
    category = CAT
    outputs = {"devices": Output("core.list"), "count": Output("core.int")}
    parameters = _filters()

    def process(self, inputs, ctx):
        devs = _match(self.parameters)
        return {"devices": devs, "count": len(devs)}


class HidOpen(Node):
    """Opens a HID device by ``path`` (from HID Discover) or by the filters (``index`` picks
    among several matches)."""
    identifier = "quanta.usb.hid_open"
    display_name = "HID Open"
    category = CAT
    side_effects = True
    inputs = {"path": Input("core.string", optional=True)}
    outputs = {"device": Output(DEV), "info": Output("core.dict")}
    parameters = {"path": Parameter("string", default="", description="overrides the filters"), **_filters(),
                  "index": Parameter("int", default=0, minimum=0)}

    def process(self, inputs, ctx):
        p = self.parameters
        path = inputs.get("path") or p["path"]
        found = _match({**p, "vid": "", "pid": "", "serial_number": "", "usage_page": -1, "usage": -1}) if path \
            else _match(p)
        if path:
            found = [d for d in found if d["path"] == path]
        if len(found) <= (0 if path else p["index"]):
            raise NodeError(f"no HID device matches (found {len(found)})")
        info = found[0 if path else p["index"]]
        b = backend.hid()
        dev = b.device()
        try:
            dev.open_path(info["path"].encode())
        except b.errors() as exc:
            raise NodeError(f"cannot open HID device {info['vid_hex']}:{info['pid_hex']}: {exc} "
                            "(check permissions; on Linux add a udev rule)") from None
        label = info["product"] or f"{info['vid_hex']}:{info['pid_hex']}"
        h = ctx.own(HidHandle(dev, label, info))
        return {"device": h, "info": info}


class HidRead(Node):
    """Reads one input report (up to ``size`` bytes), waiting up to ``timeout`` ms (0 = do not
    wait). No report in time gives empty data and ``timed_out``."""
    identifier = "quanta.usb.hid_read"
    display_name = "HID Read"
    category = CAT
    inputs = {"device": Input(DEV)}
    outputs = {"device": Output(DEV), "data": Output("core.bytes"), "timed_out": Output("core.bool")}
    parameters = {"size": Parameter("int", default=64, minimum=1, maximum=65536, unit="B"),
                  "timeout": Parameter("int", default=1000, minimum=0, maximum=600000, unit="ms")}

    def process(self, inputs, ctx):
        h: HidHandle = inputs["device"]
        p = self.parameters
        data = bytes(h.io(lambda d: d.read(p["size"], p["timeout"])) or b"")
        return {"device": h, "data": data, "timed_out": not data}


class HidWrite(Node):
    """Sends an output report: ``report_id`` followed by the data."""
    identifier = "quanta.usb.hid_write"
    display_name = "HID Write"
    category = CAT
    side_effects = True
    inputs = {"device": Input(DEV), "data": Input("core.any", description="bytes, string or list of 0-255")}
    outputs = {"device": Output(DEV), "bytes_written": Output("core.int")}
    parameters = {"report_id": Parameter("int", default=0, minimum=0, maximum=255)}

    def process(self, inputs, ctx):
        h: HidHandle = inputs["device"]
        report = bytes([self.parameters["report_id"]]) + to_bytes(inputs["data"], "utf-8")
        n = h.io(lambda d: d.write(report))
        if n is not None and n < 0:
            raise NodeError(f"{h}: write failed")
        return {"device": h, "bytes_written": n if n is not None else len(report)}


class HidFeatureReport(Node):
    """Gets (``get``: reads ``size`` bytes including the report id) or sends (``send``:
    ``report_id`` then the data) a feature report."""
    identifier = "quanta.usb.hid_feature_report"
    display_name = "HID Feature Report"
    category = CAT
    side_effects = True
    inputs = {"device": Input(DEV), "data": Input("core.any", optional=True)}
    outputs = {"device": Output(DEV), "data": Output("core.bytes"), "bytes_written": Output("core.int")}
    parameters = {"mode": Parameter("choice", default="get", choices=["get", "send"]),
                  "report_id": Parameter("int", default=0, minimum=0, maximum=255),
                  "size": Parameter("int", default=64, minimum=1, maximum=65536, unit="B")}

    def process(self, inputs, ctx):
        h: HidHandle = inputs["device"]
        p = self.parameters
        if p["mode"] == "get":
            data = bytes(h.io(lambda d: d.get_feature_report(p["report_id"], p["size"])))
            return {"device": h, "data": data, "bytes_written": 0}
        report = bytes([p["report_id"]]) + to_bytes(inputs.get("data"), "utf-8")
        n = h.io(lambda d: d.send_feature_report(report))
        if n is not None and n < 0:
            raise NodeError(f"{h}: sending the feature report failed")
        return {"device": h, "data": b"", "bytes_written": n if n is not None else len(report)}


class HidClose(Node):
    """Closes the HID device now (also done when the run ends)."""
    identifier = "quanta.usb.hid_close"
    display_name = "HID Close"
    category = CAT
    side_effects = True
    inputs = {"device": Input(DEV)}
    outputs = {"closed": Output("core.bool")}

    def process(self, inputs, ctx):
        return {"closed": inputs["device"].close("closed by HID Close")}


HID_NODES = [HidDiscover, HidOpen, HidRead, HidWrite, HidFeatureReport, HidClose]
