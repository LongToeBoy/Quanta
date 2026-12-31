"""Simulated serial devices, opened with ``sim://<profile>[?options]`` wherever a port name
is accepted. They behave like pyserial ports (timeouts, in_waiting, line reads), so workflows
and tests run without hardware.

Profiles:

* ``sim://echo`` returns everything written to it (like pyserial's ``loop://``).
* ``sim://telemetry?interval=0.05&frequency=0.5`` sends a binary frame every ``interval``
  seconds: the header ``AA 55`` then little-endian ``<Iff``: sequence number (uint32), time
  since open in seconds (float32), and ``sin(2*pi*frequency*time)`` (float32). 14 bytes.
* ``sim://lines?interval=0.05&frequency=0.5`` sends the same measurement as the text line
  ``seq,time,value\\n``.

Writes to the telemetry and lines profiles are recorded in ``written`` and otherwise ignored.
``unplug()`` simulates a disconnect: further reads and writes raise ``SerialException``."""
from __future__ import annotations

import math
import queue
import struct
import threading
import time
import urllib.parse

from serial import SerialException
from serial.urlhandler import protocol_loop

PROFILES = ("echo", "telemetry", "lines")
FRAME = struct.Struct("<Iff")
HEADER = b"\xaa\x55"


class SimulatedSerial(protocol_loop.Serial):
    def __init__(self, *args, **kw):
        self.profile, self.interval, self.frequency = "echo", 0.05, 0.5
        self.written = bytearray()
        self.overruns = 0
        self._unplugged = False
        self._stop = threading.Event()
        self._thread = None
        super().__init__(*args, **kw)

    def from_url(self, url):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "sim":
            raise SerialException(f"expected sim://<profile>, got {url!r}")
        profile = parts.netloc or parts.path.strip("/") or "echo"
        if profile not in PROFILES:
            raise SerialException(f"unknown simulated device {profile!r}; choose one of {', '.join(PROFILES)}")
        self.profile = profile
        try:
            for k, v in urllib.parse.parse_qs(parts.query, True).items():
                if k == "interval":
                    self.interval = max(0.001, float(v[0]))
                elif k == "frequency":
                    self.frequency = float(v[0])
                else:
                    raise ValueError(f"unknown option {k!r}")
        except ValueError as exc:
            raise SerialException(f"{url}: {exc}") from None

    def open(self):
        super().open()
        self._stop.clear()
        if self.profile != "echo":
            self._thread = threading.Thread(target=self._generate, name=f"sim-serial-{self.profile}", daemon=True)
            self._thread.start()

    def _generate(self):
        t0 = time.monotonic()
        seq = 0
        while not self._stop.wait(self.interval if seq else 0):
            t = time.monotonic() - t0
            v = math.sin(2 * math.pi * self.frequency * t)
            msg = (HEADER + FRAME.pack(seq, t, v) if self.profile == "telemetry"
                   else f"{seq},{t:.4f},{v:.6f}\n".encode())
            for b in msg:
                try:
                    self.queue.put_nowait(bytes((b,)))
                except queue.Full:
                    self.overruns += 1
            seq += 1

    def _check_plugged(self):
        if self._unplugged:
            raise SerialException("device disconnected")

    def read(self, size=1):
        self._check_plugged()
        data = super().read(size)
        self._check_plugged()
        return data

    def write(self, data):
        self._check_plugged()
        if self.profile == "echo":
            return super().write(data)
        self.written += bytes(data)
        return len(data)

    @property
    def in_waiting(self):
        self._check_plugged()
        return super().in_waiting

    def unplug(self):
        self._unplugged = True
        self._stop.set()
        self.cancel_read()

    def close(self):
        self._stop.set()
        super().close()


def open_simulated(url: str, **settings) -> SimulatedSerial:
    s = SimulatedSerial(None, **settings)
    s.port = url
    s.open()
    return s
