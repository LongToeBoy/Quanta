"""UDP nodes. A socket is bound once (UDP Open) and then sends and receives datagrams. Received
datagrams wait in a bounded queue; when it is full the oldest are dropped and counted."""
from __future__ import annotations

import asyncio
import collections

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter

from .common import UDP, LoopResource, check_bind, decode, peer, register_type, to_bytes

CAT = "Network/UDP"


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, sock: "UdpSocket") -> None:
        self.sock = sock

    def datagram_received(self, data, addr):
        self.sock._push((data, addr))

    def error_received(self, exc):
        self.sock.errors += 1

    def connection_lost(self, exc):
        self.sock._push(None)


class UdpSocket(LoopResource):
    kind = "udp"

    def __init__(self, label: str, queue_size: int) -> None:
        super().__init__(label)
        self.transport: asyncio.DatagramTransport | None = None
        self.queue: collections.deque = collections.deque(maxlen=queue_size)
        self._ready = asyncio.Event()
        self.received = self.sent = self.dropped = self.errors = 0
        self.local = ""
        self.default_remote: tuple[str, int] | None = None

    def _push(self, item) -> None:
        if item is not None:
            self.received += 1
            if len(self.queue) == self.queue.maxlen:
                self.dropped += 1
        self.queue.append(item)
        self._ready.set()

    async def next(self):
        """The next (data, addr), or None once closed."""
        while not self.queue:
            if self.closed:
                return None
            self._ready.clear()
            await self._ready.wait()
        return self.queue.popleft()

    def _close_now(self) -> None:
        if self.transport is not None:
            self.transport.close()
        self.queue.append(None)
        self._ready.set()

    def info(self):
        return {"local": self.local, "received": self.received, "sent": self.sent, "dropped": self.dropped,
                "queued": len([x for x in self.queue if x is not None])}


register_type(UDP, UdpSocket, "UDP Socket", "#7e57c2", "A bound UDP socket")


def _sock():
    return {"socket": Input(UDP)}, {"socket": Output(UDP, description="the same socket, for chaining")}


class UdpOpen(Node):
    """Binds a UDP socket. Port 0 picks a free port (fine for sending only). ``remote_host`` and
    ``remote_port`` set a default destination for UDP Send. ``broadcast`` allows sending to
    broadcast addresses."""
    identifier = "quanta.network.udp_open"
    display_name = "UDP Open"
    category = CAT
    side_effects = True
    run_in_thread = False
    outputs = {"socket": Output(UDP), "port": Output("core.int", description="the bound port")}
    parameters = {"host": Parameter("string", default="127.0.0.1",
                                    description="interface to bind; 0.0.0.0 receives from the network"),
                  "port": Parameter("int", default=0, minimum=0, maximum=65535, description="0 = any free port"),
                  "remote_host": Parameter("string", default="", description="default destination (optional)"),
                  "remote_port": Parameter("int", default=0, minimum=0, maximum=65535),
                  "broadcast": Parameter("bool", default=False),
                  "queue_size": Parameter("int", default=1024, minimum=1, maximum=1_000_000,
                                          description="received datagrams kept; older ones are dropped")}

    async def process(self, inputs, ctx):
        p = self.parameters
        check_bind(p["host"], ctx)
        s = UdpSocket(f"{p['host']}:{p['port']}", p["queue_size"])
        try:
            tr, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Proto(s), local_addr=(p["host"], p["port"]), allow_broadcast=p["broadcast"])
        except OSError as exc:
            raise NodeError(f"cannot bind UDP {p['host']}:{p['port']}: {exc}") from None
        s.transport = tr
        port = tr.get_extra_info("sockname")[1]
        s.local = peer(tr.get_extra_info("sockname"))
        s.label = s.local
        if p["remote_host"] and p["remote_port"]:
            s.default_remote = (p["remote_host"], p["remote_port"])
        return {"socket": ctx.own(s), "port": port}


class UdpSend(Node):
    """Sends one datagram (bytes, text, byte list or JSON) to ``host:port``, or to the socket's
    default destination when they are empty."""
    identifier = "quanta.network.udp_send"
    display_name = "UDP Send"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {**_sock()[0], "data": Input("core.any"),
              "host": Input("core.string", optional=True), "port": Input("core.int", optional=True)}
    outputs = {**_sock()[1], "bytes_sent": Output("core.int")}
    parameters = {"host": Parameter("string", default=""),
                  "port": Parameter("int", default=0, minimum=0, maximum=65535),
                  "encoding": Parameter("string", default="utf-8")}

    async def process(self, inputs, ctx):
        s: UdpSocket = inputs["socket"]
        s.check()
        host = inputs.get("host") or self.parameters["host"]
        port = inputs.get("port") or self.parameters["port"]
        dest = (host, int(port)) if host and port else s.default_remote
        if dest is None:
            raise NodeError("no destination: set host and port, or remote_host/remote_port on UDP Open")
        data = to_bytes(inputs.get("data"), self.parameters["encoding"])
        if len(data) > 65507:
            raise NodeError(f"datagram of {len(data)} bytes is larger than UDP allows (65507)")
        s.transport.sendto(data, dest)
        s.sent += 1
        return {"socket": s, "bytes_sent": len(data)}


class UdpReceive(Node):
    """Emits every received datagram with its sender (a streaming node)."""
    identifier = "quanta.network.udp_receive"
    display_name = "UDP Receive Stream"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = _sock()[0]
    outputs = {"data": Output("core.bytes"), "text": Output("core.string"),
               "sender": Output("core.string", description="host:port of the sender"),
               "sender_host": Output("core.string"), "sender_port": Output("core.int")}
    event_outputs = {"received": EventOutput(description="payload: the datagram (text when encoding is set)")}
    parameters = {"encoding": Parameter("string", default="utf-8", description="also decode (empty = no)")}

    def setup(self, ctx):
        self._stream = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        s: UdpSocket = inputs["socket"]
        s.check()
        enc = self.parameters["encoding"]
        if self._stream is not None:
            self._stream.cancel()

        async def body(stream):
            while True:
                item = await s.next()
                if item is None:
                    break
                data, addr = item
                text = decode(data, enc)
                stream.count("datagrams")
                await stream.emit({"data": data, "text": text, "sender": peer(addr), "sender_host": addr[0],
                                   "sender_port": addr[1]}, {"received": text if enc else data})
        self._stream = ctx.stream(body)


class UdpClose(Node):
    """Closes the socket now (owned sockets also close when the run ends)."""
    identifier = "quanta.network.udp_close"
    display_name = "UDP Close"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = _sock()[0]
    outputs = {"closed": Output("core.bool")}

    async def process(self, inputs, ctx):
        return {"closed": inputs["socket"].close(f"closed by {ctx.node_id}")}


UDP_NODES = [UdpOpen, UdpSend, UdpReceive, UdpClose]
