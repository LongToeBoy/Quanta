"""Serial nodes. Nodes that use a connection pass it on through ``connection``, so chaining
them by that output orders their operations."""
from __future__ import annotations

import asyncio

import serial
from serial.tools import list_ports

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter, ResourceClosed

from .handle import (KEEP, PARITY, SETTING_KEYS, STOPBITS, SerialHandle, delimiter_bytes, open_port, port_settings,
                     to_bytes)
from .simulated import PROFILES

CAT = "Hardware/Serial"
CONN = "quanta.serial.connection"


def _conn():
    return {"connection": Input(CONN)}, {"connection": Output(CONN, description="the same connection, for chaining")}


def _settings_params():
    return {"baudrate": Parameter("int", default=115200, minimum=50, maximum=20_000_000, unit="Bd"),
            "bytesize": Parameter("choice", default="8", choices=["5", "6", "7", "8"]),
            "parity": Parameter("choice", default="none", choices=list(PARITY)),
            "stopbits": Parameter("choice", default="1", choices=list(STOPBITS)),
            "xonxoff": Parameter("bool", default=False, description="software flow control"),
            "rtscts": Parameter("bool", default=False, description="hardware (RTS/CTS) flow control"),
            "dsrdtr": Parameter("bool", default=False, description="hardware (DSR/DTR) flow control"),
            "timeout": Parameter("float", default=1.0, minimum=-1, maximum=3600, unit="s",
                                 description="read timeout; -1 waits forever"),
            "write_timeout": Parameter("float", default=1.0, minimum=-1, maximum=3600, unit="s",
                                       description="-1 waits forever")}


class ListPorts(Node):
    """Lists the serial ports the operating system reports, with USB identifiers when known."""
    identifier = "quanta.serial.list_ports"
    display_name = "List Serial Ports"
    category = CAT
    outputs = {"ports": Output("core.list", description="list of {device, description, hwid, vid, pid, "
                                                         "serial_number, manufacturer, product, location}"),
               "devices": Output("core.list", description="just the port names")}
    parameters = {"include_simulated": Parameter("bool", default=False, description="also list the sim:// devices")}

    def process(self, inputs, ctx):
        ports = [{"device": p.device, "description": p.description, "hwid": p.hwid, "vid": p.vid, "pid": p.pid,
                  "serial_number": p.serial_number, "manufacturer": p.manufacturer, "product": p.product,
                  "location": p.location} for p in sorted(list_ports.comports(), key=lambda p: p.device)]
        if self.parameters["include_simulated"]:
            ports += [{"device": f"sim://{n}", "description": f"simulated {n} device", "hwid": "", "vid": None,
                       "pid": None, "serial_number": None, "manufacturer": "QUANTA", "product": n,
                       "location": None} for n in PROFILES]
        return {"ports": ports, "devices": [p["device"] for p in ports]}


class SerialOpen(Node):
    """Opens a serial port and keeps it open for the run. ``port`` is a device name (COM3,
    /dev/ttyUSB0), a pyserial URL (loop://, socket://host:port, rfc2217://host:port) or a
    simulated device (sim://echo, sim://telemetry, sim://lines)."""
    identifier = "quanta.serial.open"
    display_name = "Serial Open"
    category = CAT
    side_effects = True
    inputs = {"port": Input("core.string", optional=True, description="overrides the parameter")}
    outputs = {"connection": Output(CONN), "port": Output("core.string")}
    parameters = {"port": Parameter("string", default="sim://echo"), **_settings_params()}

    def process(self, inputs, ctx):
        url = (inputs.get("port") or self.parameters["port"] or "").strip()
        if not url:
            raise NodeError("no port")
        h = ctx.own(SerialHandle(open_port(url, port_settings(self.parameters)), url))
        return {"connection": h, "port": url}


class SerialConfigure(Node):
    """Changes the settings of an open port. ``settings`` (input or parameter) is a dict with any
    of: baudrate, bytesize, parity (N/E/O/M/S), stopbits, xonxoff, rtscts, dsrdtr, timeout,
    write_timeout, inter_byte_timeout. ``dtr`` and ``rts`` set the modem control lines."""
    identifier = "quanta.serial.configure"
    display_name = "Serial Configure"
    category = CAT
    side_effects = True
    inputs = {**_conn()[0], "settings": Input("core.dict", optional=True)}
    outputs = {**_conn()[1], "settings": Output("core.dict", description="the settings now in effect")}
    parameters = {"settings": Parameter("json", default={}),
                  "dtr": Parameter("choice", default="keep", choices=["keep", "on", "off"]),
                  "rts": Parameter("choice", default="keep", choices=["keep", "on", "off"])}

    def process(self, inputs, ctx):
        h: SerialHandle = inputs["connection"]
        s = {**(self.parameters["settings"] or {}), **(inputs.get("settings") or {})}
        bad = set(s) - set(SETTING_KEYS)
        if bad:
            raise NodeError(f"unknown serial settings: {', '.join(sorted(bad))}")

        def f(port):
            try:
                port.apply_settings(s)
            except ValueError as exc:
                raise NodeError(f"invalid setting: {exc}") from None
            for line in ("dtr", "rts"):
                if self.parameters[line] != "keep":
                    setattr(port, line, self.parameters[line] == "on")
            return port.get_settings()
        return {"connection": h, "settings": h.io(f)}


class _Reader(Node):
    category = CAT
    inputs, outputs = _conn()
    outputs = {**outputs, "data": Output("core.bytes"), "text": Output("core.string"),
               "timed_out": Output("core.bool", description="fewer bytes than asked for arrived in time")}

    def setup(self, ctx):
        self._h = None

    def cancel(self):
        if self._h is not None:
            self._h.interrupt()

    def _out(self, h, data, complete, enc):
        h.bytes_read += len(data)
        return {"connection": h, "data": data, "text": data.decode(enc, errors="replace") if enc else "",
                "timed_out": not complete}


def _timeout(v):
    """-2: keep the port's read timeout; -1: wait forever; else seconds."""
    return KEEP if v == -2 else None if v < 0 else v


class SerialRead(_Reader):
    """Reads ``size`` bytes, waiting up to ``timeout`` (or the port's read timeout when
    ``timeout`` is -2). Returns what arrived; ``timed_out`` tells whether it is short."""
    identifier = "quanta.serial.read"
    display_name = "Serial Read"
    parameters = {"size": Parameter("int", default=1, minimum=1, maximum=16 * 1024 * 1024, unit="B"),
                  "timeout": Parameter("float", default=-2, minimum=-2, maximum=3600, unit="s",
                                       description="-2: the port's timeout; -1: wait forever"),
                  "encoding": Parameter("string", default="", description="also decode to text (empty = no)")}

    def process(self, inputs, ctx):
        h = self._h = inputs["connection"]
        n, t = self.parameters["size"], self.parameters["timeout"]
        data = h.io(lambda port: port.read(n), timeout=_timeout(t))
        return self._out(h, data, len(data) == n, self.parameters["encoding"])


class SerialReadLine(_Reader):
    """Reads up to and including ``delimiter`` (escapes such as \\n, \\r\\n, \\x00 work) or
    ``max_size`` bytes, waiting up to the timeout. ``strip`` removes the delimiter."""
    identifier = "quanta.serial.read_line"
    display_name = "Serial Read Line"
    parameters = {"delimiter": Parameter("string", default="\\n"),
                  "max_size": Parameter("int", default=65536, minimum=1, maximum=16 * 1024 * 1024, unit="B"),
                  "timeout": SerialRead.parameters["timeout"],
                  "strip": Parameter("bool", default=True),
                  "encoding": Parameter("string", default="utf-8", description="empty = bytes only")}

    def process(self, inputs, ctx):
        h = self._h = inputs["connection"]
        p = self.parameters
        d = delimiter_bytes(p["delimiter"])
        t = p["timeout"]
        data = h.io(lambda port: port.read_until(d, p["max_size"]), timeout=_timeout(t))
        complete = data.endswith(d)
        if complete and p["strip"]:
            data = data[:-len(d)]
        return self._out(h, data, complete, p["encoding"])


class SerialReceive(Node):
    """Receives continuously in the background and emits as data arrives (a streaming node).

    * ``chunks``: whatever arrived since the last poll.
    * ``delimiter``: one emission per delimited message (the delimiter removed).
    * ``frames``: fixed-size frames of ``frame_size`` bytes; with ``header`` (hex) set, each frame
      starts at the header and bytes before it are skipped (counted as ``resync_bytes``).

    A device error fails the node and closes the connection; ``closed`` fires when the handle is
    closed by someone else (Serial Close)."""
    identifier = "quanta.serial.receive"
    display_name = "Serial Receive Stream"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = _conn()[0]
    outputs = {"data": Output("core.bytes"), "text": Output("core.string")}
    event_outputs = {"received": EventOutput(description="payload: the bytes (or text when encoding is set)"),
                     "closed": EventOutput(description="the connection was closed")}
    parameters = {"mode": Parameter("choice", default="chunks", choices=["chunks", "delimiter", "frames"]),
                  "delimiter": Parameter("string", default="\\n"),
                  "frame_size": Parameter("int", default=1, minimum=1, maximum=1024 * 1024, unit="B"),
                  "header": Parameter("string", default="", description="frames: hex sync bytes, e.g. aa55"),
                  "max_message": Parameter("int", default=1024 * 1024, minimum=1, unit="B",
                                           description="delimiter: longer messages are emitted as they are"),
                  "poll_interval": Parameter("float", default=0.005, minimum=0.0005, maximum=1, unit="s"),
                  "encoding": Parameter("string", default="", description="also decode to text (empty = no)")}

    def setup(self, ctx):
        self._stream = None

    def cancel(self):
        stream = getattr(self, "_stream", None)  # a run can be cancelled before setup()
        if stream is not None:
            stream.cancel()

    def process(self, inputs, ctx):
        h: SerialHandle = inputs["connection"]
        h.check()
        p = dict(self.parameters)
        mode, enc = p["mode"], p["encoding"]
        delim = delimiter_bytes(p["delimiter"]) if mode == "delimiter" else b""
        try:
            header = bytes.fromhex(p["header"]) if mode == "frames" and p["header"] else b""
        except ValueError:
            raise NodeError(f"header must be hex, got {p['header']!r}") from None
        size = p["frame_size"]
        if header and size < len(header):
            raise NodeError("frame_size must include the header")
        if self._stream is not None:
            self._stream.cancel()

        async def body(stream):
            buf = bytearray()

            async def emit(msg: bytes):
                text = msg.decode(enc, errors="replace") if enc else ""
                await stream.emit({"data": msg, "text": text}, {"received": text if enc else msg})

            while not h.closed:
                try:
                    chunk = await stream.run_blocking(h.read_available)
                except ResourceClosed:  # closed by Serial Close between the check and the read
                    break
                if not chunk:
                    await asyncio.sleep(p["poll_interval"])
                    continue
                stream.count("bytes", len(chunk))
                if mode == "chunks":
                    await emit(chunk)
                    continue
                buf += chunk
                if mode == "delimiter":
                    while True:
                        i = buf.find(delim)
                        if i < 0:
                            if len(buf) >= p["max_message"]:
                                await emit(bytes(buf))
                                buf.clear()
                            break
                        msg = bytes(buf[:i])
                        del buf[:i + len(delim)]
                        await emit(msg)
                else:
                    while True:
                        if header:
                            i = buf.find(header)
                            if i < 0:
                                keep = len(header) - 1
                                if len(buf) > keep:
                                    stream.count("resync_bytes", len(buf) - keep)
                                    del buf[:len(buf) - keep]
                                break
                            if i:
                                stream.count("resync_bytes", i)
                                del buf[:i]
                        if len(buf) < size:
                            break
                        msg = bytes(buf[:size])
                        del buf[:size]
                        await emit(msg)
            await stream.emit({}, {"closed": h.reason})
        self._stream = ctx.stream(body)


class SerialWrite(Node):
    """Writes bytes, a string (encoded) or a list of byte values. ``line_ending`` is appended."""
    identifier = "quanta.serial.write"
    display_name = "Serial Write"
    category = CAT
    side_effects = True
    inputs = {**_conn()[0], "data": Input("core.any", description="bytes, string, or list of 0-255 integers")}
    outputs = {**_conn()[1], "bytes_written": Output("core.int")}
    parameters = {"encoding": Parameter("string", default="utf-8"),
                  "line_ending": Parameter("string", default="", description="e.g. \\n or \\r\\n; empty = none"),
                  "flush": Parameter("bool", default=True, description="wait until the data is sent")}

    def process(self, inputs, ctx):
        h: SerialHandle = inputs["connection"]
        data = to_bytes(inputs.get("data"), self.parameters["encoding"])
        if self.parameters["line_ending"]:
            data += delimiter_bytes(self.parameters["line_ending"])

        def f(port):
            try:
                n = port.write(data)
            except serial.SerialTimeoutException:
                raise NodeError(f"{h}: write timed out") from None
            if self.parameters["flush"]:
                port.flush()
            return n or 0
        n = h.io(f)
        h.bytes_written += n
        ctx.count("bytes", n)
        return {"connection": h, "bytes_written": n}


class SerialFlush(Node):
    """``output`` waits until written data is sent; ``discard_input`` and ``discard_output``
    drop buffered bytes."""
    identifier = "quanta.serial.flush"
    display_name = "Serial Flush"
    category = CAT
    side_effects = True
    inputs, outputs = _conn()
    parameters = {"action": Parameter("choice", default="output",
                                      choices=["output", "discard_input", "discard_output", "discard_both"])}

    def process(self, inputs, ctx):
        h: SerialHandle = inputs["connection"]
        a = self.parameters["action"]

        def f(port):
            if a == "output":
                port.flush()
            if a in ("discard_input", "discard_both"):
                port.reset_input_buffer()
            if a in ("discard_output", "discard_both"):
                port.reset_output_buffer()
        h.io(f)
        return {"connection": h}


class SerialStatus(Node):
    """Whether the connection is open, buffered byte counts, settings and modem lines."""
    identifier = "quanta.serial.status"
    display_name = "Serial Status"
    category = CAT
    inputs, outputs = _conn()
    outputs = {**outputs, "open": Output("core.bool"), "reason": Output("core.any", description="why it closed"),
               "in_waiting": Output("core.int"), "settings": Output("core.dict"),
               "lines": Output("core.dict", description="cts, dsr, ri, cd when the port reports them"),
               "bytes_read": Output("core.int"), "bytes_written": Output("core.int")}

    def process(self, inputs, ctx):
        h: SerialHandle = inputs["connection"]
        out = {"connection": h, "open": not h.closed, "reason": h.reason, "in_waiting": 0, "settings": {},
               "lines": {}, "bytes_read": h.bytes_read, "bytes_written": h.bytes_written}
        if h.closed:
            return out

        def f(port):
            lines = {}
            for n in ("cts", "dsr", "ri", "cd"):
                try:
                    lines[n] = bool(getattr(port, n))
                except Exception:
                    pass
            return port.in_waiting, port.get_settings(), lines
        out["in_waiting"], out["settings"], out["lines"] = h.io(f)
        return out


class SerialClose(Node):
    """Closes the port now. Owned ports are also closed when the run ends."""
    identifier = "quanta.serial.close"
    display_name = "Serial Close"
    category = CAT
    side_effects = True
    inputs = _conn()[0]
    outputs = {"closed": Output("core.bool", description="false if it was already closed")}

    def process(self, inputs, ctx):
        return {"closed": inputs["connection"].close("closed by Serial Close")}


NODES = [ListPorts, SerialOpen, SerialConfigure, SerialRead, SerialReadLine, SerialReceive, SerialWrite,
         SerialFlush, SerialStatus, SerialClose]
