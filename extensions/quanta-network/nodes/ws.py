"""WebSocket client and server nodes (the ``websockets`` library, asyncio API). Messages are
framed by the protocol: each receive is one whole text or binary message. As with TCP, one
WebSocket Receive Stream node reads every connection it is given and outputs the connection
with each message, so a WebSocket Send wired to it replies to the right client."""
from __future__ import annotations

import asyncio
import hmac
import json
from urllib.parse import parse_qsl

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter

from .common import WS, LoopResource, bind_params, check_bind, client_tls, peer, register_type, server_tls, tls_params

CAT = "Network/WebSocket"
WS_SERVER = "quanta.network.websocket_server"


def _exc():
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI
    return ConnectionClosed, InvalidHandshake, InvalidURI


class WebSocketConnection(LoopResource):
    kind = "websocket"

    def __init__(self, ws, label: str = "") -> None:
        self.ws = ws
        self.remote = peer(getattr(ws, "remote_address", None))
        super().__init__(label or self.remote)
        self.path = ""
        self.received = self.sent = 0
        self.reading: str | None = None

    def _close_now(self) -> None:
        pass

    async def _aclose(self) -> None:
        await self.ws.close()

    def claim(self, node: str) -> None:
        self.check()
        if self.reading and self.reading != node:
            raise NodeError(f"{self} is already being read by {self.reading}")
        self.reading = node

    def info(self):
        return {"remote": self.remote, "path": self.path, "received": self.received, "sent": self.sent}


class WebSocketServer(LoopResource):
    kind = "websocket_server"

    def __init__(self, label: str = "") -> None:
        super().__init__(label)
        self.server = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.clients: set[WebSocketConnection] = set()
        self.port = 0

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
        return {"port": self.port, "clients": len([c for c in self.clients if not c.closed])}


register_type(WS, WebSocketConnection, "WebSocket", "#5c6bc0", "An open WebSocket connection")
register_type(WS_SERVER, WebSocketServer, "WebSocket Server", "#3949ab", "A listening WebSocket server")


def _conn():
    return {"connection": Input(WS)}, {"connection": Output(WS, description="the same connection, for chaining")}


def _max_size():
    return {"max_message": Parameter("int", default=16 * 1024 * 1024, minimum=1, unit="B",
                                     description="larger incoming messages close the connection")}


class WebSocketConnect(Node):
    """Connects to a ws:// or wss:// URL. ``headers`` (JSON object) adds request headers, for
    instance ``{"Authorization": "Bearer ..."}``; ``token`` (a secret) is sent as a bearer token."""
    identifier = "quanta.network.websocket_connect"
    display_name = "WebSocket Connect"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {"url": Input("core.string", optional=True, description="overrides the parameter")}
    outputs = {"connection": Output(WS), "subprotocol": Output("core.string")}
    parameters = {"url": Parameter("string", default="ws://127.0.0.1:8765/"),
                  "headers": Parameter("json", default={}),
                  "token": Parameter("secret", default="", description="sent as Authorization: Bearer"),
                  "subprotocols": Parameter("string", default="", description="comma separated"),
                  "timeout": Parameter("float", default=10.0, minimum=0.1, maximum=600, unit="s"),
                  "ping_interval": Parameter("float", default=20.0, minimum=0, maximum=3600, unit="s",
                                             description="keepalive; 0 = off"),
                  **_max_size(), **tls_params()}

    async def process(self, inputs, ctx):
        from websockets.asyncio.client import connect
        Closed, Handshake, BadUri = _exc()
        p = self.parameters
        url = (inputs.get("url") or p["url"]).strip()
        headers = dict(p["headers"] or {})
        if p["token"]:
            headers["Authorization"] = f"Bearer {p['token']}"
        kw = {}
        if url.startswith("wss://"):
            kw["ssl"] = client_tls({**p, "tls": True})
        subs = [s.strip() for s in p["subprotocols"].split(",") if s.strip()]
        try:
            ws = await connect(url, additional_headers=headers or None, subprotocols=subs or None,
                               open_timeout=p["timeout"], ping_interval=p["ping_interval"] or None,
                               max_size=p["max_message"], proxy=None, **kw)
        except (OSError, asyncio.TimeoutError, Handshake, BadUri) as exc:
            raise NodeError(f"cannot connect to {url}: {exc or type(exc).__name__}") from None
        c = ctx.own(WebSocketConnection(ws, url))
        return {"connection": c, "subprotocol": ws.subprotocol or ""}


class WebSocketListen(Node):
    """A WebSocket server (a streaming node). Outputs the server at once, then each client's
    connection and request path, firing ``accepted``. Binds to 127.0.0.1 unless told otherwise.
    With ``token`` set, clients must send ``Authorization: Bearer <token>`` (or ``?token=``)."""
    identifier = "quanta.network.websocket_listen"
    display_name = "WebSocket Listen"
    category = CAT
    side_effects = True
    streaming = True
    run_in_thread = False
    outputs = {"server": Output(WS_SERVER), "port": Output("core.int"),
               "connection": Output(WS, description="the latest client"), "path": Output("core.string"),
               "remote": Output("core.string")}
    event_outputs = {"listening": EventOutput(description="payload: the bound port"),
                     "accepted": EventOutput(description="payload: the request path")}
    parameters = {**bind_params(8765), "token": Parameter("secret", default="",
                                                          description="required bearer token (empty = none)"),
                  "max_clients": Parameter("int", default=64, minimum=1, maximum=100000),
                  **_max_size(), **tls_params(server=True)}

    def setup(self, ctx):
        self._stream = None
        self._server = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        from websockets.asyncio.server import serve
        from websockets.http11 import Response
        from websockets.datastructures import Headers
        p = self.parameters
        check_bind(p["host"], ctx)
        tls = server_tls(p)
        if self._stream is not None:
            self._stream.cancel()
        if self._server is not None:
            self._server.close("restarted")
        srv = ctx.own(WebSocketServer())
        self._server = srv
        token = p["token"]

        def refuse(status, text):
            return Response(status, text, Headers([("Content-Type", "text/plain")]), text.encode())

        def check(conn, request):
            if len([c for c in srv.clients if not c.closed]) >= p["max_clients"]:
                return refuse(503, "Too many clients")
            if token:
                auth = request.headers.get("Authorization", "")
                q = request.path.partition("?")[2]
                given = [v for k, v in parse_qsl(q) if k == "token"]
                if not (hmac.compare_digest(auth, f"Bearer {token}")
                        or any(hmac.compare_digest(v, token) for v in given)):
                    return refuse(401, "Unauthorized")
            return None

        async def handler(ws):
            c = WebSocketConnection(ws)
            c.path = ws.request.path if ws.request else ""
            srv.clients.add(c)
            srv.queue.put_nowait(c)
            await ws.wait_closed()
            c.close("closed by peer")
        try:
            srv.server = await serve(handler, p["host"], p["port"], ssl=tls, process_request=check,
                                     max_size=p["max_message"])
        except OSError as exc:
            srv.close(f"bind failed: {exc}")
            raise NodeError(f"cannot listen on {p['host']}:{p['port']}: {exc}") from None
        srv.port = list(srv.server.sockets)[0].getsockname()[1]
        srv.label = f"{p['host']}:{srv.port}"

        async def body(stream):
            await stream.emit({}, {"listening": srv.port})
            while True:
                c = await srv.queue.get()
                if c is None:
                    break
                stream.own(c)
                srv.clients = {x for x in srv.clients if not x.closed}
                stream.count("accepted")
                await stream.emit({"connection": c, "path": c.path, "remote": c.remote}, {"accepted": c.path})
        self._stream = ctx.stream(body)
        return {"server": srv, "port": srv.port}


class WebSocketReceive(Node):
    """Emits every message of each connection it is given (a streaming node). Text messages
    come out on ``text`` and binary ones on ``data``; ``json`` holds the parsed value when
    ``parse_json`` is on and the text is valid JSON."""
    identifier = "quanta.network.websocket_receive"
    display_name = "WebSocket Receive Stream"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = _conn()[0]
    outputs = {"text": Output("core.string"), "data": Output("core.bytes"), "json": Output("core.any"),
               "binary": Output("core.bool"), "connection": Output(WS, description="where it came from")}
    event_outputs = {"received": EventOutput(description="payload: the message"),
                     "closed": EventOutput(description="payload: the close reason")}
    parameters = {"parse_json": Parameter("bool", default=False)}

    def setup(self, ctx):
        self._streams: dict[int, object] = {}

    def cancel(self):
        for s in self._streams.values():
            s.cancel()

    async def process(self, inputs, ctx):
        Closed = _exc()[0]
        c: WebSocketConnection = inputs["connection"]
        old = self._streams.pop(c.id, None)
        if old is not None:
            old.cancel()
            c.reading = None
        c.claim(ctx.node_id)
        self._streams = {k: s for k, s in self._streams.items() if s.running}
        parse = self.parameters["parse_json"]

        async def body(stream):
            try:
                while not c.closed:
                    try:
                        msg = await c.ws.recv()
                    except Closed as exc:
                        c.close(f"closed: {exc.rcvd.reason if exc.rcvd else 'no close frame'}")
                        break
                    c.received += 1
                    binary = isinstance(msg, bytes)
                    text = "" if binary else msg
                    value = None
                    if parse and not binary:
                        try:
                            value = json.loads(msg)
                        except ValueError:
                            stream.count("invalid_json")
                    await stream.emit({"text": text, "data": msg if binary else msg.encode(), "json": value,
                                       "binary": binary, "connection": c}, {"received": msg})
                await stream.emit({"connection": c}, {"closed": c.reason or ""})
            finally:
                if c.reading == ctx.node_id:
                    c.reading = None
        self._streams[c.id] = ctx.stream(body)


class WebSocketSend(Node):
    """Sends one message: bytes go as a binary message, everything else as text (dict and list
    as JSON). ``mode`` forces text or binary."""
    identifier = "quanta.network.websocket_send"
    display_name = "WebSocket Send"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {**_conn()[0], "data": Input("core.any")}
    outputs = _conn()[1]
    parameters = {"mode": Parameter("choice", default="auto", choices=["auto", "text", "binary"]),
                  "timeout": Parameter("float", default=10.0, minimum=0, maximum=3600, unit="s",
                                       description="0 waits forever")}

    async def process(self, inputs, ctx):
        Closed = _exc()[0]
        c: WebSocketConnection = inputs["connection"]
        c.check()
        v, mode = inputs.get("data"), self.parameters["mode"]
        if isinstance(v, (bytes, bytearray, memoryview)):
            msg = bytes(v) if mode != "text" else bytes(v).decode("utf-8", errors="replace")
        else:
            s = v if isinstance(v, str) else json.dumps(v)
            msg = s.encode() if mode == "binary" else s
        try:
            await asyncio.wait_for(c.ws.send(msg), self.parameters["timeout"] or None)
        except asyncio.TimeoutError:
            raise NodeError(f"{c}: send timed out") from None
        except Closed as exc:
            c.close("closed")
            raise NodeError(f"{c} is closed: {exc}") from None
        c.sent += 1
        return {"connection": c}


class WebSocketClose(Node):
    """Closes a connection (with a close code and reason) or a server."""
    identifier = "quanta.network.websocket_close"
    display_name = "WebSocket Close"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {"connection": Input(WS, optional=True), "server": Input(WS_SERVER, optional=True)}
    outputs = {"closed": Output("core.bool")}
    parameters = {"code": Parameter("int", default=1000, minimum=1000, maximum=4999),
                  "reason": Parameter("string", default="")}

    async def process(self, inputs, ctx):
        done = False
        c = inputs.get("connection")
        if c is not None and not c.closed:
            try:
                await asyncio.wait_for(c.ws.close(self.parameters["code"], self.parameters["reason"]), 5)
            except Exception:  # noqa: BLE001
                pass
            done = c.close(self.parameters["reason"] or "closed") or True
        if inputs.get("server") is not None:
            done = inputs["server"].close(f"closed by {ctx.node_id}") or done
        return {"closed": done}


WS_NODES = [WebSocketConnect, WebSocketListen, WebSocketReceive, WebSocketSend, WebSocketClose]
