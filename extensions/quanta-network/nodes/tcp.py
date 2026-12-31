"""TCP client and server nodes.

TCP Listen starts a server and emits one ``accepted`` event per client with that client's
connection handle; TCP Receive keeps one background reader per connection it is given, so a
single Receive node serves every client of a Listen node. Receive outputs the connection with
each message, so a TCP Send wired to it answers the right client."""
from __future__ import annotations

import asyncio
import struct

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter

from .common import (PREFIX, TCP, TCP_SERVER, Framer, LoopResource, bind_params, check_bind, client_tls, decode,
                     escapes, framing_params, peer, register_type, server_tls, tls_params, to_bytes)

CAT = "Network/TCP"
LIMIT = 16 * 1024 * 1024  # StreamReader line/until limit


class TcpConnection(LoopResource):
    kind = "tcp"

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, label: str = "") -> None:
        self.reader, self.writer = reader, writer
        self.remote = peer(writer.get_extra_info("peername"))
        self.local = peer(writer.get_extra_info("sockname"))
        super().__init__(label or self.remote)
        self.bytes_in = self.bytes_out = 0
        self.reading: str | None = None  # node holding the reader, if any
        self._wlock = asyncio.Lock()

    def _close_now(self) -> None:
        try:
            self.writer.close()
        except Exception:  # noqa: BLE001
            pass

    async def _aclose(self) -> None:
        await self.writer.wait_closed()

    def claim(self, node: str) -> None:
        self.check()
        if self.reading and self.reading != node:
            raise NodeError(f"{self} is already being read by {self.reading}")
        self.reading = node

    def release(self, node: str) -> None:
        if self.reading == node:
            self.reading = None

    async def send(self, data: bytes, timeout: float) -> int:
        self.check()
        async with self._wlock:
            self.check()
            try:
                self.writer.write(data)
                await asyncio.wait_for(self.writer.drain(), timeout if timeout > 0 else None)
            except asyncio.TimeoutError:
                raise NodeError(f"{self}: send timed out (the peer is not reading)") from None
            except (ConnectionError, OSError) as exc:
                self.invalidate(f"connection lost: {exc}")
                raise NodeError(f"{self}: {exc}") from None
        self.bytes_out += len(data)
        return len(data)

    def info(self):
        return {"local": self.local, "remote": self.remote, "bytes_in": self.bytes_in, "bytes_out": self.bytes_out}


class TcpServer(LoopResource):
    kind = "tcp_server"

    def __init__(self, label: str = "") -> None:
        super().__init__(label)
        self.server: asyncio.base_events.Server | None = None
        self.clients: set[TcpConnection] = set()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.accepted = self.rejected = 0
        self.port = 0
        self.host = ""

    def _close_now(self) -> None:
        if self.server is not None:
            self.server.close()
        for c in list(self.clients):
            c.close("server closed")
        self.queue.put_nowait(None)

    async def _aclose(self) -> None:
        if self.server is not None:
            await self.server.wait_closed()

    def info(self):
        return {"host": self.host, "port": self.port, "clients": len([c for c in self.clients if not c.closed]),
                "accepted": self.accepted, "rejected": self.rejected}


register_type(TCP, TcpConnection, "TCP Connection", "#26a69a", "An open TCP connection (client or accepted)")
register_type(TCP_SERVER, TcpServer, "TCP Server", "#00897b", "A listening TCP server")


def _conn():
    return {"connection": Input(TCP)}, {"connection": Output(TCP, description="the same connection, for chaining")}


class TcpConnect(Node):
    """Connects to a TCP server. The connection stays open for the run (or until TCP Close)."""
    identifier = "quanta.network.tcp_connect"
    display_name = "TCP Connect"
    category = CAT
    side_effects = True
    inputs = {"host": Input("core.string", optional=True, description="overrides the parameter"),
              "port": Input("core.int", optional=True, description="overrides the parameter")}
    outputs = {"connection": Output(TCP), "remote": Output("core.string"), "local": Output("core.string")}
    parameters = {"host": Parameter("string", default="127.0.0.1"),
                  "port": Parameter("int", default=9000, minimum=1, maximum=65535),
                  "timeout": Parameter("float", default=10.0, minimum=0.1, maximum=600, unit="s"),
                  **tls_params()}

    async def process(self, inputs, ctx):
        p = self.parameters
        host = inputs.get("host") or p["host"]
        port = int(inputs.get("port") or p["port"])
        tls = client_tls(p)
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=tls, limit=LIMIT,
                                                                  server_hostname=host if tls else None),
                                          p["timeout"])
        except asyncio.TimeoutError:
            raise NodeError(f"connecting to {host}:{port} timed out") from None
        except OSError as exc:
            raise NodeError(f"cannot connect to {host}:{port}: {exc}") from None
        c = ctx.own(TcpConnection(r, w, f"{host}:{port}"))
        return {"connection": c, "remote": c.remote, "local": c.local}


class TcpListen(Node):
    """Listens for TCP clients (a streaming node). Outputs the server at once; then, for every
    client, outputs ``connection`` and fires ``accepted``. Clients beyond ``max_clients`` are
    refused. Binds to this computer only (127.0.0.1) unless ``host`` says otherwise. Accepted
    connections close with the server or when the run ends."""
    identifier = "quanta.network.tcp_listen"
    display_name = "TCP Listen"
    category = CAT
    side_effects = True
    streaming = True
    run_in_thread = False
    outputs = {"server": Output(TCP_SERVER), "port": Output("core.int", description="the bound port"),
               "connection": Output(TCP, description="the latest client"),
               "remote": Output("core.string", description="the latest client's address")}
    event_outputs = {"listening": EventOutput(description="payload: the bound port"),
                     "accepted": EventOutput(description="payload: the client address")}
    parameters = {**bind_params(9000), "max_clients": Parameter("int", default=64, minimum=1, maximum=100000),
                  **tls_params(server=True)}

    def setup(self, ctx):
        self._stream = None
        self._server = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        p = self.parameters
        check_bind(p["host"], ctx)
        tls = server_tls(p)
        if self._stream is not None:
            self._stream.cancel()
        if self._server is not None:
            self._server.close("restarted")
        srv = ctx.own(TcpServer(f"{p['host']}:{p['port']}"))
        self._server = srv

        async def on_client(r, w):
            if srv.closed or len([c for c in srv.clients if not c.closed]) >= p["max_clients"]:
                srv.rejected += 1
                w.close()
                return
            srv.accepted += 1
            c = TcpConnection(r, w)
            srv.clients.add(c)
            srv.queue.put_nowait(c)
        try:
            srv.server = await asyncio.start_server(on_client, p["host"], p["port"], ssl=tls, limit=LIMIT)
        except OSError as exc:
            srv.close(f"bind failed: {exc}")
            raise NodeError(f"cannot listen on {p['host']}:{p['port']}: {exc}") from None
        srv.host, srv.port = p["host"], srv.server.sockets[0].getsockname()[1]
        srv.label = f"{srv.host}:{srv.port}"

        async def body(stream):
            await stream.emit({}, {"listening": srv.port})
            while not srv.closed:
                c = await srv.queue.get()
                if c is None:
                    break
                stream.own(c)
                srv.clients = {x for x in srv.clients if not x.closed}
                stream.count("accepted")
                await stream.emit({"connection": c, "remote": c.remote}, {"accepted": c.remote})
        self._stream = ctx.stream(body)
        return {"server": srv, "port": srv.port}


class TcpReceive(Node):
    """Receives continuously from each connection it is given (a streaming node) and emits one
    message per ``framing`` unit, together with the connection it came from. Fires ``closed``
    when a peer disconnects. Feeding it a new connection adds a reader; feeding it the same one
    again restarts that reader."""
    identifier = "quanta.network.tcp_receive"
    display_name = "TCP Receive Stream"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = _conn()[0]
    outputs = {"data": Output("core.bytes"), "text": Output("core.string"),
               "connection": Output(TCP, description="where the message came from (reply with TCP Send)")}
    event_outputs = {"received": EventOutput(description="payload: the message (text when encoding is set)"),
                     "closed": EventOutput(description="payload: the peer address")}
    parameters = {**framing_params(), "encoding": Parameter("string", default="utf-8",
                                                           description="also decode to text (empty = no)"),
                  "chunk_size": Parameter("int", default=65536, minimum=1, maximum=16 * 1024 * 1024, unit="B")}

    def setup(self, ctx):
        self._streams: dict[int, object] = {}

    def cancel(self):
        for s in self._streams.values():
            s.cancel()

    async def process(self, inputs, ctx):
        c: TcpConnection = inputs["connection"]
        p = dict(self.parameters)
        framer = Framer(p)
        enc = p["encoding"]
        old = self._streams.pop(c.id, None)
        if old is not None:
            old.cancel()
            c.release(ctx.node_id)
        c.claim(ctx.node_id)
        self._streams = {k: s for k, s in self._streams.items() if s.running}

        async def body(stream):
            try:
                while not c.closed:
                    try:
                        chunk = await c.reader.read(p["chunk_size"])
                    except (ConnectionError, OSError) as exc:
                        c.invalidate(f"connection lost: {exc}")
                        break
                    if not chunk:
                        c.close("closed by peer")
                        break
                    c.bytes_in += len(chunk)
                    stream.count("bytes", len(chunk))
                    for msg in framer.feed(chunk):
                        text = decode(msg, enc)
                        await stream.emit({"data": msg, "text": text, "connection": c},
                                          {"received": text if enc else msg})
                rest = framer.rest()
                if rest and p["framing"] == "delimiter":  # a last line without its delimiter
                    await stream.emit({"data": rest, "text": decode(rest, enc), "connection": c},
                                      {"received": decode(rest, enc) if enc else rest})
                await stream.emit({"connection": c}, {"closed": c.remote})
            finally:
                c.release(ctx.node_id)
        self._streams[c.id] = ctx.stream(body)


class TcpRead(Node):
    """Reads one message and returns it (request/response style). Waits up to ``timeout``.
    Do not use it on a connection a TCP Receive Stream is reading."""
    identifier = "quanta.network.tcp_read"
    display_name = "TCP Read"
    category = CAT
    run_in_thread = False
    inputs = _conn()[0]
    outputs = {**_conn()[1], "data": Output("core.bytes"), "text": Output("core.string"),
               "eof": Output("core.bool", description="the peer closed the connection")}
    parameters = {**framing_params(), "encoding": Parameter("string", default="utf-8"),
                  "timeout": Parameter("float", default=10.0, minimum=0, maximum=3600, unit="s",
                                       description="0 waits forever"),
                  "chunk_size": Parameter("int", default=65536, minimum=1, maximum=16 * 1024 * 1024, unit="B")}

    async def process(self, inputs, ctx):
        c: TcpConnection = inputs["connection"]
        p = self.parameters
        c.claim(ctx.node_id)
        r, eof = c.reader, False

        async def one() -> bytes:
            mode = p["framing"]
            if mode == "chunks":
                return await r.read(p["chunk_size"])
            if mode == "delimiter":
                d = escapes(p["delimiter"])
                return (await r.readuntil(d))[:-len(d)]
            if mode == "frames":
                return await r.readexactly(p["frame_size"])
            pre = struct.Struct((">" if p["prefix_order"] == "big" else "<") + PREFIX[p["prefix_size"]])
            (n,) = pre.unpack(await r.readexactly(pre.size))
            if n > p["max_message"]:
                raise NodeError(f"message length {n} exceeds max_message")
            return await r.readexactly(n)
        try:
            data = await asyncio.wait_for(one(), p["timeout"] or None)
            eof = not data and p["framing"] == "chunks"
        except asyncio.TimeoutError:
            raise NodeError(f"{c}: no message within {p['timeout']} s") from None
        except asyncio.IncompleteReadError as exc:
            data, eof = exc.partial, True
        except asyncio.LimitOverrunError:
            raise NodeError(f"{c}: delimiter not found within {LIMIT} bytes") from None
        except (ConnectionError, OSError) as exc:
            c.invalidate(f"connection lost: {exc}")
            raise NodeError(f"{c}: {exc}") from None
        finally:
            c.release(ctx.node_id)
        c.bytes_in += len(data)
        if eof:
            c.close("closed by peer")
        return {"connection": c, "data": data, "text": decode(data, p["encoding"]), "eof": eof}


class TcpSend(Node):
    """Sends bytes, text, a list of byte values, or JSON (dict/list). With ``delimiter`` or
    ``length_prefixed`` framing the message is terminated or prefixed accordingly."""
    identifier = "quanta.network.tcp_send"
    display_name = "TCP Send"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {**_conn()[0], "data": Input("core.any")}
    outputs = {**_conn()[1], "bytes_sent": Output("core.int")}
    parameters = {**framing_params(), "encoding": Parameter("string", default="utf-8"),
                  "timeout": Parameter("float", default=10.0, minimum=0, maximum=3600, unit="s",
                                       description="0 waits forever")}

    async def process(self, inputs, ctx):
        c: TcpConnection = inputs["connection"]
        data = Framer(self.parameters).encode(to_bytes(inputs.get("data"), self.parameters["encoding"]))
        n = await c.send(data, self.parameters["timeout"])
        ctx.count("bytes", n)
        return {"connection": c, "bytes_sent": n}


class TcpClose(Node):
    """Closes a connection or a server now. Owned handles also close when the run ends."""
    identifier = "quanta.network.tcp_close"
    display_name = "TCP Close"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {"connection": Input(TCP, optional=True), "server": Input(TCP_SERVER, optional=True)}
    outputs = {"closed": Output("core.bool", description="false if nothing was open")}

    async def process(self, inputs, ctx):
        done = False
        for k in ("connection", "server"):
            if inputs.get(k) is not None:
                done = inputs[k].close(f"closed by {ctx.node_id}") or done
        return {"closed": done}


TCP_NODES = [TcpConnect, TcpListen, TcpReceive, TcpRead, TcpSend, TcpClose]
