"""quanta.usb with simulated pyusb and hidapi backends (no hardware, no drivers)."""
import sys
from collections import deque

import pytest

from conftest import wf
from nodekit import Harness, call
from quanta.sdk import NodeError, ResourceClosed


class FakeUSBError(Exception):
    pass


class FakeTimeout(FakeUSBError):
    pass


class Obj:
    def __init__(self, items=(), **kw):
        self._items = list(items)
        self.__dict__.update(kw)

    def __iter__(self):
        return iter(self._items)


class FakeDevice:
    def __init__(self, vid, pid, serial, bus=1, address=4):
        self.idVendor, self.idProduct, self.serial_number = vid, pid, serial
        self.bus, self.address, self.bDeviceClass = bus, address, 0
        self.manufacturer, self.product = "ACME", "Widget"
        eps = [Obj(bEndpointAddress=0x81, bmAttributes=2, wMaxPacketSize=64),
               Obj(bEndpointAddress=0x01, bmAttributes=2, wMaxPacketSize=64)]
        intf = Obj(eps, bInterfaceNumber=0, bAlternateSetting=0, bInterfaceClass=255, bInterfaceSubClass=0,
                   bInterfaceProtocol=0)
        self.cfg = Obj([intf], bConfigurationValue=1)
        self.configured = False
        self.inq = deque()
        self.unplugged = False

    def __iter__(self):
        return iter([self.cfg])

    def get_active_configuration(self):
        if not self.configured:
            raise FakeUSBError("not configured")
        return self.cfg

    def set_configuration(self, value=None):
        self.configured = True

    def _check(self):
        if self.unplugged:
            raise FakeUSBError("No such device")

    def read(self, ep, size, timeout):
        self._check()
        assert ep == 0x81
        if not self.inq:
            raise FakeTimeout("timeout")
        return bytearray(self.inq.popleft()[:size])

    def write(self, ep, data, timeout):
        self._check()
        assert ep == 0x01
        self.inq.append(bytes(data).upper())
        return len(data)

    def ctrl_transfer(self, rt, req, value, index, data_or_len, timeout):
        self._check()
        if rt & 0x80:
            return bytearray([req, value & 0xFF][:data_or_len])
        return len(data_or_len)


class FakeUSB:
    name = "fake"

    def __init__(self, devs):
        self.devs, self.claimed, self.disposed = devs, [], []

    def find(self):
        return list(self.devs)

    def claim(self, dev, i):
        self.claimed.append((dev.serial_number, i))

    def release(self, dev, i):
        self.claimed.remove((dev.serial_number, i))

    def dispose(self, dev):
        self.disposed.append(dev.serial_number)

    def get_string(self, dev, attr):
        return getattr(dev, attr, None)

    def is_timeout(self, exc):
        return isinstance(exc, FakeTimeout)

    def errors(self):
        return (FakeUSBError,)


class FakeHidDevice:
    def __init__(self):
        self.reports, self.sent, self.closed = deque([[1, 2, 3]]), [], False

    def open_path(self, path):
        if path != b"hid#1":
            raise OSError("open failed")

    def read(self, size, timeout):
        return self.reports.popleft()[:size] if self.reports else []

    def write(self, data):
        self.sent.append(bytes(data))
        return len(data)

    def get_feature_report(self, rid, size):
        return [rid, 9, 9][:size]

    def send_feature_report(self, data):
        self.sent.append(bytes(data))
        return len(data)

    def close(self):
        self.closed = True


class FakeHID:
    def __init__(self):
        self.devices = []

    def enumerate(self, vid=0, pid=0):
        d = {"path": b"hid#1", "vendor_id": 0x046D, "product_id": 0xC52B, "serial_number": "H1",
             "manufacturer_string": "Logi", "product_string": "Receiver", "usage_page": 0xFF00, "usage": 1,
             "interface_number": 2, "release_number": 0x1200}
        return [d] if vid in (0, 0x046D) and pid in (0, 0xC52B) else []

    def device(self):
        dev = FakeHidDevice()
        self.devices.append(dev)
        return dev

    def errors(self):
        return (OSError,)


@pytest.fixture
def fakes(app):
    backend = sys.modules[app.nodes.get("quanta.usb.open").__module__].backend
    usb = FakeUSB([FakeDevice(0x2341, 0x0043, "A"), FakeDevice(0x2341, 0x0043, "B"), FakeDevice(0x1234, 1, "C")])
    hid = FakeHID()
    prev = backend.set_backends(usb, hid)
    yield usb, hid
    backend.set_backends(*prev)


def test_extension_loads_without_backends(app):
    assert app.nodes.get("quanta.usb.discover") is not None and app.nodes.get("quanta.usb.hid_open") is not None


def test_usb_discover_and_filters(app, fakes):
    assert call(app, "quanta.usb.discover")["count"] == 3
    out = call(app, "quanta.usb.discover", vid="0x2341", pid="43")
    assert [d["serial_number"] for d in out["devices"]] == ["A", "B"] and out["devices"][0]["vid_hex"] == "0x2341"
    assert call(app, "quanta.usb.discover", vid="2341", serial_number="B")["count"] == 1
    with pytest.raises(NodeError, match="hexadecimal"):
        call(app, "quanta.usb.discover", vid="zz")


def test_usb_open_transfer_and_release(app, fakes):
    usb, _ = fakes
    h = Harness(app, "quanta.usb.open", vid="0x2341", serial_number="B")
    dev = h()["device"]
    assert usb.claimed == [("B", 0)] and dev.dev.configured
    try:
        info = call(app, "quanta.usb.info", {"device": dev})
        eps = info["configurations"][0]["interfaces"][0]["endpoints"]
        assert [(e["address_hex"], e["direction"], e["type"]) for e in eps] == [("0x81", "in", "bulk"),
                                                                                  ("0x01", "out", "bulk")]
        assert call(app, "quanta.usb.write", {"device": dev, "data": "ping"})["bytes_written"] == 4
        r = call(app, "quanta.usb.read", {"device": dev})
        assert r["data"] == b"PING" and not r["timed_out"]
        assert call(app, "quanta.usb.read", {"device": dev})["timed_out"] is True
        c = call(app, "quanta.usb.control", {"device": dev}, request_type=0xC0, request=7, value=5, length=2)
        assert c["data"] == b"\x07\x05"
        c = call(app, "quanta.usb.control", {"device": dev, "data": b"abc"}, request_type=0x40)
        assert c["bytes_written"] == 3
    finally:
        h.close()
    assert usb.claimed == [] and usb.disposed == ["B"] and dev.closed


def test_usb_disconnect_invalidates(app, fakes):
    h = Harness(app, "quanta.usb.open", vid="0x1234")
    dev = h()["device"]
    try:
        dev.dev.unplugged = True
        with pytest.raises(NodeError, match="No such device"):
            call(app, "quanta.usb.read", {"device": dev}, endpoint=0x81)
        assert dev.closed and "device error" in dev.reason
        with pytest.raises(ResourceClosed):
            call(app, "quanta.usb.read", {"device": dev})
    finally:
        h.close()
    with pytest.raises(NodeError, match="no USB device matches"):
        call(app, "quanta.usb.open", vid="0xdead")


def test_hid_round_trip(app, fakes):
    _, hid = fakes
    found = call(app, "quanta.usb.hid_discover", vid="0x046d", usage_page=0xFF00)
    assert found["count"] == 1 and found["devices"][0]["path"] == "hid#1"
    assert call(app, "quanta.usb.hid_discover", usage=5)["count"] == 0
    h = Harness(app, "quanta.usb.hid_open", vid="0x046d")
    dev = h()["device"]
    try:
        assert call(app, "quanta.usb.hid_read", {"device": dev})["data"] == b"\x01\x02\x03"
        assert call(app, "quanta.usb.hid_read", {"device": dev}, timeout=0)["timed_out"] is True
        assert call(app, "quanta.usb.hid_write", {"device": dev, "data": [0xA0]}, report_id=2)["bytes_written"] == 2
        g = call(app, "quanta.usb.hid_feature_report", {"device": dev}, report_id=3, size=3)
        assert g["data"] == b"\x03\x09\x09"
        call(app, "quanta.usb.hid_feature_report", {"device": dev, "data": b"\x01"}, mode="send", report_id=4)
        assert hid.devices[0].sent == [b"\x02\xa0", b"\x04\x01"]
        assert call(app, "quanta.usb.hid_close", {"device": dev})["closed"] is True
    finally:
        h.close()
    assert hid.devices[0].closed


def test_hid_open_in_workflow_is_released(app, fakes):
    _, hid = fakes
    w = wf([("o", "quanta.usb.hid_open", {"path": "hid#1"}), ("r", "quanta.usb.hid_read", {"timeout": 0})],
           [("o.device", "r.device")])
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", {k: v.error for k, v in res.nodes.items() if v.error}
    assert res.output("r", "data") == b"\x01\x02\x03" and hid.devices[0].closed
