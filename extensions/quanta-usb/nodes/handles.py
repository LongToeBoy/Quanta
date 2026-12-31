"""USB and HID handles. Each holds one opened device; all I/O goes through ``use()``.
An I/O error other than a timeout means the device is gone or unusable: the handle is
invalidated and the node fails. Closing releases the claimed interface, reattaches a kernel
driver this extension detached (Linux), and frees the device."""
from __future__ import annotations

from typing import Any

from quanta.sdk import NodeError, Resource, resource_type

from . import backend


class UsbHandle(Resource):
    kind = "usb"

    def __init__(self, dev, interface: int, label: str, detached: bool, timeout_ms: int) -> None:
        super().__init__(label)
        self.dev = dev
        self.interface = interface
        self.detached = detached
        self.timeout_ms = timeout_ms
        self.backend = backend.usb()

    def io(self, fn, *args):
        with self.use():
            try:
                return fn(self.dev, *args)
            except ValueError as exc:  # a bad endpoint or argument: the device is fine
                raise NodeError(f"{self}: {exc}") from None
            except self.backend.errors() as exc:
                if self.backend.is_timeout(exc):
                    raise TimeoutError(str(exc)) from None
                self.invalidate(f"device error: {exc}")
                raise NodeError(f"{self}: {exc}") from None

    def _release(self) -> None:
        got = self._lock.acquire(timeout=2)
        try:
            for step in (lambda: self.backend.release(self.dev, self.interface),
                         lambda: self.detached and self.dev.attach_kernel_driver(self.interface),
                         lambda: self.backend.dispose(self.dev)):
                try:
                    step()
                except Exception:
                    pass
        finally:
            if got:
                self._lock.release()

    def info(self) -> dict[str, Any]:
        return {"vid": f"0x{self.dev.idVendor:04x}", "pid": f"0x{self.dev.idProduct:04x}",
                "interface": self.interface}


class HidHandle(Resource):
    kind = "hid"

    def __init__(self, dev, label: str, meta: dict) -> None:
        super().__init__(label)
        self.dev = dev
        self.meta = meta
        self.backend = backend.hid()

    def io(self, fn, *args):
        with self.use():
            try:
                return fn(self.dev, *args)
            except ValueError as exc:  # a bad argument (hidapi raises ValueError for those too)
                raise NodeError(f"{self}: {exc}") from None
            except self.backend.errors() as exc:
                self.invalidate(f"device error: {exc}")
                raise NodeError(f"{self}: {exc}") from None

    def _release(self) -> None:
        got = self._lock.acquire(timeout=2)
        try:
            self.dev.close()
        except Exception:
            pass
        finally:
            if got:
                self._lock.release()

    def info(self) -> dict[str, Any]:
        return dict(self.meta)


USB_TYPE = resource_type("quanta.usb.device", UsbHandle, "USB Device", color="#5c6bc0",
                         description="An opened USB device with one claimed interface.")
HID_TYPE = resource_type("quanta.usb.hid_device", HidHandle, "HID Device", color="#7e57c2",
                         description="An opened HID device.")
