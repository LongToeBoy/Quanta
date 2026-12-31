"""Shared pieces: loop-bound resources, byte conversion, message framing, TLS and bind checks.

Network handles live on the engine's event loop. Nodes that use them define
``async def process`` (run on the loop) and streaming bodies await the sockets directly, so no
worker threads are involved. ``LoopResource`` closes its native objects on that loop whichever
thread calls ``close()``."""
from __future__ import annotations

import asyncio
import codecs
import json
import ssl
import struct
from typing import Any

from quanta.sdk import NodeError, Parameter, Resource, resource_type

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class LoopResource(Resource):
    """A resource whose native objects belong to an asyncio loop. Override ``_close_now`` (sync,
    run at once on the loop) and/or ``async _aclose`` (awaited on the loop)."""

    def __init__(self, label: str = "") -> None:
        super().__init__(label)
        self.loop = asyncio.get_running_loop()

    def _close_now(self) -> None:
        pass

    async def _aclose(self) -> None:
        pass

    async def _aclose_safe(self) -> None:
        try:
            await asyncio.wait_for(self._aclose(), 3)
        except BaseException:  # noqa: BLE001 - closing must not raise
            pass

    def _release(self) -> None:
        loop = self.loop
        if loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            try:
                self._close_now()
            finally:
                loop.create_task(self._aclose_safe())
            return

        async def both():
            try:
                self._close_now()
            finally:
                await self._aclose_safe()
        try:
            asyncio.run_coroutine_threadsafe(both(), loop).result(5)
        except Exception:  # loop stopped meanwhile
            pass


def to_bytes(value: Any, encoding: str = "utf-8") -> bytes:
    if value is None:
        return b""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode(encoding)
    if isinstance(value, list) and all(isinstance(x, int) and 0 <= x <= 255 for x in value):
        return bytes(value)
    if isinstance(value, (dict, list, int, float, bool)):
        return json.dumps(value).encode(encoding)
    raise NodeError(f"cannot send a {type(value).__name__}")


def escapes(text: str, what: str = "delimiter") -> bytes:
    try:
        return codecs.decode(text, "unicode_escape").encode("latin-1")
    except (UnicodeError, ValueError) as exc:
        raise NodeError(f"invalid {what} {text!r}: {exc}") from None


# ----- framing -----
FRAMINGS = ["chunks", "delimiter", "frames", "length_prefixed"]
PREFIX = {"1": "B", "2": "H", "4": "I"}


def framing_params():
    return {"framing": Parameter("choice", default="chunks", choices=FRAMINGS,
                                 description="chunks: as received; delimiter: split on delimiter; frames: "
                                             "fixed size; length_prefixed: a length header before each message"),
            "delimiter": Parameter("string", default="\\n", description="escapes like \\n, \\r\\n, \\x00"),
            "frame_size": Parameter("int", default=1, minimum=1, maximum=16 * 1024 * 1024, unit="B"),
            "prefix_size": Parameter("choice", default="2", choices=list(PREFIX), unit="B"),
            "prefix_order": Parameter("choice", default="big", choices=["big", "little"]),
            "max_message": Parameter("int", default=16 * 1024 * 1024, minimum=1, unit="B",
                                     description="longer messages fail the node (length) or are emitted as is")}


class Framer:
    """Turns a byte stream into messages. ``feed`` returns complete messages."""

    def __init__(self, p: dict) -> None:
        self.mode = p["framing"]
        self.delim = escapes(p["delimiter"]) if self.mode == "delimiter" else b""
        if self.mode == "delimiter" and not self.delim:
            raise NodeError("delimiter is empty")
        self.size = p["frame_size"]
        self.max = p["max_message"]
        self.prefix = struct.Struct((">" if p["prefix_order"] == "big" else "<") + PREFIX[p["prefix_size"]])
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        if self.mode == "chunks":
            return [data] if data else []
        self.buf += data
        out = []
        while True:
            if self.mode == "delimiter":
                i = self.buf.find(self.delim)
                if i < 0:
                    if len(self.buf) >= self.max:
                        out.append(bytes(self.buf))
                        self.buf.clear()
                    break
                out.append(bytes(self.buf[:i]))
                del self.buf[:i + len(self.delim)]
            elif self.mode == "frames":
                if len(self.buf) < self.size:
                    break
                out.append(bytes(self.buf[:self.size]))
                del self.buf[:self.size]
            else:
                n = self.prefix.size
                if len(self.buf) < n:
                    break
                (length,) = self.prefix.unpack_from(self.buf)
                if length > self.max:
                    raise NodeError(f"message length {length} exceeds max_message ({self.max})")
                if len(self.buf) < n + length:
                    break
                out.append(bytes(self.buf[n:n + length]))
                del self.buf[:n + length]
        return out

    def rest(self) -> bytes:
        b, self.buf = bytes(self.buf), bytearray()
        return b

    def encode(self, data: bytes, line_ending: bytes = b"") -> bytes:
        """The outgoing counterpart: append the delimiter or prepend the length."""
        if self.mode == "delimiter":
            return data + self.delim
        if self.mode == "length_prefixed":
            if len(data) >= 1 << (8 * self.prefix.size):
                raise NodeError(f"message of {len(data)} bytes does not fit a {self.prefix.size}-byte length")
            return self.prefix.pack(len(data)) + data
        return data + line_ending


def decode(data: bytes, encoding: str) -> str:
    return data.decode(encoding, errors="replace") if encoding else ""


# ----- TLS and binding -----
def tls_params(server: bool = False):
    if server:
        return {"tls": Parameter("bool", default=False),
                "certificate": Parameter("file", default="", description="PEM certificate chain (TLS)"),
                "private_key": Parameter("file", default="", description="PEM private key (TLS)")}
    return {"tls": Parameter("bool", default=False),
            "verify": Parameter("bool", default=True, description="check the server certificate and name"),
            "ca_file": Parameter("file", default="", description="extra CA bundle (PEM); empty = system"),
            "certificate": Parameter("file", default="", description="client certificate (PEM), optional"),
            "private_key": Parameter("file", default="", description="client key (PEM), optional")}


def client_tls(p: dict) -> ssl.SSLContext | None:
    if not p.get("tls"):
        return None
    try:
        ctx = ssl.create_default_context(cafile=p.get("ca_file") or None)
        if not p.get("verify", True):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        if p.get("certificate"):
            ctx.load_cert_chain(p["certificate"], p.get("private_key") or None)
    except (OSError, ssl.SSLError) as exc:
        raise NodeError(f"TLS setup failed: {exc}") from None
    return ctx


def server_tls(p: dict) -> ssl.SSLContext | None:
    if not p.get("tls"):
        return None
    if not p.get("certificate"):
        raise NodeError("TLS needs a certificate (and its private key)")
    try:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(p["certificate"], p.get("private_key") or None)
    except (OSError, ssl.SSLError) as exc:
        raise NodeError(f"TLS setup failed: {exc}") from None
    return ctx


def bind_params(default_port: int = 0):
    return {"host": Parameter("string", default="127.0.0.1",
                              description="interface to listen on; 127.0.0.1 = this computer only. "
                                          "0.0.0.0 or a LAN address exposes it to the network"),
            "port": Parameter("int", default=default_port, minimum=0, maximum=65535, description="0 = any free port")}


def check_bind(host: str, ctx) -> None:
    """Exposure beyond loopback is allowed only when explicitly configured: a non-local host must
    be set on the node, and is logged."""
    if not host:
        raise NodeError("host is empty (use 127.0.0.1 for this computer only)")
    if host not in LOCAL_HOSTS:
        ctx.log(f"listening on {host}: reachable from other computers") if hasattr(ctx, "log") else None
        ctx.count("exposed_listeners")


def peer(addr) -> str:
    if not addr:
        return ""
    if isinstance(addr, tuple):
        return f"[{addr[0]}]:{addr[1]}" if ":" in str(addr[0]) else f"{addr[0]}:{addr[1]}"
    return str(addr)


# ----- handle types (declared here so every module can name them) -----
TCP = "quanta.network.tcp_connection"
TCP_SERVER = "quanta.network.tcp_server"
UDP = "quanta.network.udp_socket"
WS = "quanta.network.websocket"
HTTP_REQ = "quanta.network.http_request"
MQTT = "quanta.network.mqtt_client"

TYPES: list = []


def register_type(id_: str, cls, name: str, color: str, description: str):
    TYPES.append(resource_type(id_, cls, name, color=color, description=description))
    return cls
