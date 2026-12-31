"""Thin adapters over pyusb and hidapi, so nodes never import them at load time and tests can
swap in simulated devices (``set_backends``).

USB needs pyusb plus a libusb-1.0 library: on Windows, install the ``libusb-package`` Python
package (used automatically when present) or put libusb-1.0.dll on the PATH, and the device
must use a libusb-compatible driver (WinUSB). HID needs the ``hidapi`` package and works with
the operating system's own HID driver."""
from __future__ import annotations

from typing import Any

from quanta.sdk import NodeError


def parse_id(value: Any, what: str) -> int | None:
    """``""``/None = any; ints; or strings in hex (``0x1234`` or ``1234``)."""
    if value in (None, ""):
        return None
    if isinstance(value, int):
        v = value
    else:
        s = str(value).strip().lower()
        try:
            v = int(s, 16)
        except ValueError:
            raise NodeError(f"{what} must be hexadecimal, e.g. 0x2341, got {value!r}") from None
    if not 0 <= v <= 0xFFFF:
        raise NodeError(f"{what} out of range: {value!r}")
    return v


class PyUSB:
    name = "pyusb"

    def _core(self):
        try:
            import usb.core
            import usb.util
        except ImportError:
            raise NodeError("USB nodes need the optional 'pyusb' package (pip install pyusb)") from None
        return usb

    def _backend(self):
        usb = self._core()
        try:
            import libusb_package  # type: ignore
            import usb.backend.libusb1 as lb
            return lb.get_backend(find_library=libusb_package.find_library)
        except ImportError:
            return None
        except Exception:  # pragma: no cover - environment specific
            return None

    def find(self) -> list:
        usb = self._core()
        try:
            return list(usb.core.find(find_all=True, backend=self._backend()) or [])
        except usb.core.NoBackendError:
            raise NodeError("no libusb backend found: install the 'libusb-package' Python package or the "
                            "libusb-1.0 library (see the quanta.usb README)") from None

    def claim(self, dev, interface: int) -> None:
        self._core().util.claim_interface(dev, interface)

    def release(self, dev, interface: int) -> None:
        self._core().util.release_interface(dev, interface)

    def dispose(self, dev) -> None:
        self._core().util.dispose_resources(dev)

    def get_string(self, dev, attr: str):
        try:
            return getattr(dev, attr)
        except Exception:  # permissions or no string descriptor
            return None

    def is_timeout(self, exc: Exception) -> bool:
        usb = self._core()
        return isinstance(exc, getattr(usb.core, "USBTimeoutError", ())) or getattr(exc, "errno", None) in (110, 10060)

    def errors(self) -> tuple:
        usb = self._core()
        return (usb.core.USBError, OSError, ValueError)


class HidApi:
    name = "hidapi"

    def _hid(self):
        try:
            import hid  # type: ignore
        except ImportError:
            raise NodeError("HID nodes need the optional 'hidapi' package (pip install hidapi)") from None
        if not hasattr(hid, "device"):
            raise NodeError("the installed 'hid' module is not hidapi; install 'hidapi' (pip install hidapi)")
        return hid

    def enumerate(self, vid: int = 0, pid: int = 0) -> list[dict]:
        return list(self._hid().enumerate(vid, pid))

    def device(self):
        return self._hid().device()

    def errors(self) -> tuple:
        return (OSError, IOError, ValueError)


USB = PyUSB()
HID = HidApi()


def set_backends(usb=None, hid=None):
    """Replace the backends (for simulated devices in tests). Returns the previous pair."""
    global USB, HID
    prev = (USB, HID)
    if usb is not None:
        USB = usb
    if hid is not None:
        HID = hid
    return prev


def usb():
    return USB


def hid():
    return HID
