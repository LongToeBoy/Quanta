"""The serial connection handle and port opening.

Every operation runs under the handle's lock (``Resource.use``), so a Read node and a Receive
Stream on the same port never interleave inside one read; they compete for the incoming bytes,
so normally only one of them reads a port. A ``SerialException`` or ``OSError`` during I/O
means the device is gone or broken: the handle is invalidated (closed, with the reason) and the
node fails through the ordinary error path. Reopen the port with a new Serial Open activation."""
from __future__ import annotations

import codecs
from typing import Any

import serial

from quanta.sdk import NodeError, Resource, resource_type

from .simulated import SimulatedSerial, open_simulated

PARITY = {"none": serial.PARITY_NONE, "even": serial.PARITY_EVEN, "odd": serial.PARITY_ODD,
          "mark": serial.PARITY_MARK, "space": serial.PARITY_SPACE}
STOPBITS = {"1": serial.STOPBITS_ONE, "1.5": serial.STOPBITS_ONE_POINT_FIVE, "2": serial.STOPBITS_TWO}
KEEP = object()  # io(): leave the port timeout as it is
SETTING_KEYS = ("baudrate", "bytesize", "parity", "stopbits", "xonxoff", "rtscts", "dsrdtr", "timeout",
                "write_timeout", "inter_byte_timeout")


class SerialHandle(Resource):
    kind = "serial"

    def __init__(self, port: serial.SerialBase, url: str) -> None:
        super().__init__(url)
        self.port = port
        self.url = url
        self.bytes_read = 0
        self.bytes_written = 0

    @property
    def simulated(self) -> bool:
        return isinstance(self.port, SimulatedSerial)

    def io(self, fn, *args, timeout: Any = KEEP):
        """Run ``fn(port, *args)`` under the lock; device errors invalidate the handle.
        ``timeout`` temporarily replaces the read timeout (None waits forever)."""
        with self.use():
            old = self.port.timeout
            try:
                if timeout is not KEEP:
                    self.port.timeout = timeout
                return fn(self.port, *args)
            except (serial.SerialException, OSError) as exc:
                self.invalidate(f"device error: {exc}")
                raise NodeError(f"{self}: {exc}") from None
            finally:
                if timeout is not KEEP and not self.closed:
                    try:
                        self.port.timeout = old
                    except (serial.SerialException, OSError):
                        pass

    def read_available(self, limit: int = 65536) -> bytes:
        def f(p):
            n = p.in_waiting
            return p.read(min(n, limit)) if n else b""
        data = self.io(f)
        self.bytes_read += len(data)
        return data

    release_waits_for_use = False  # closing the port is how pyserial aborts a blocked read

    def interrupt(self) -> None:
        try:
            self.port.cancel_read()
        except Exception:
            pass

    def _release(self) -> None:
        self.interrupt()
        got = self._lock.acquire(timeout=2)
        try:
            self.port.close()
        except Exception:
            pass
        finally:
            if got:
                self._lock.release()

    def settings(self) -> dict[str, Any]:
        try:
            return self.port.get_settings()
        except Exception:
            return {}

    def info(self) -> dict[str, Any]:
        return {"url": self.url, "simulated": self.simulated, "bytes_read": self.bytes_read,
                "bytes_written": self.bytes_written}


SERIAL_TYPE = resource_type("quanta.serial.connection", SerialHandle, "Serial Connection", color="#6d8b3c",
                            description="An open serial port (or simulated sim:// device).")


def open_port(url: str, settings: dict[str, Any]) -> serial.SerialBase:
    try:
        if url.startswith("sim://"):
            return open_simulated(url, **settings)
        return serial.serial_for_url(url, **settings)
    except (serial.SerialException, OSError, ValueError) as exc:
        raise NodeError(f"cannot open {url}: {exc}") from None


def port_settings(p: dict) -> dict[str, Any]:
    def t(v):
        return None if v is None or v < 0 else v
    return {"baudrate": p["baudrate"], "bytesize": int(p["bytesize"]), "parity": PARITY[p["parity"]],
            "stopbits": STOPBITS[p["stopbits"]], "xonxoff": p["xonxoff"], "rtscts": p["rtscts"],
            "dsrdtr": p["dsrdtr"], "timeout": t(p["timeout"]), "write_timeout": t(p["write_timeout"])}


def delimiter_bytes(text: str) -> bytes:
    """``\\n``, ``\\r\\n``, ``\\x00`` style escapes are understood."""
    try:
        d = codecs.decode(text, "unicode_escape").encode("latin-1")
    except (UnicodeError, ValueError) as exc:
        raise NodeError(f"invalid delimiter {text!r}: {exc}") from None
    if not d:
        raise NodeError("delimiter is empty")
    return d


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
