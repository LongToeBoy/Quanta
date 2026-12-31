"""HTTP Listener and HTTP Response: serve HTTP requests from a workflow.

This is a separate server on its own port, never the QUANTA API. Each request becomes an
emission of HTTP Listener carrying a ``request`` handle; the HTTP Response node that receives
that handle answers exactly that request, so concurrent requests never mix even when their
answers are produced out of order. A request nobody answers within ``timeout`` gets 504."""
from __future__ import annotations

import asyncio
import hmac
import json
import time
from urllib.parse import parse_qsl, unquote, urlsplit

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter

from .common import HTTP_REQ, LoopResource, bind_params, check_bind, peer, register_type, server_tls, tls_params

CAT = "Network/HTTP Server"
HTTP_SERVER = "quanta.network.http_server"
REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
           405: "Method Not Allowed", 413: "Payload Too Large", 500: "Internal Server Error", 503: "Service Unavailable",
           504: "Gateway Timeout"}


class HttpRequest(LoopResource):
    """One pending request. ``respond`` answers it once; closing it unanswered sends 503."""
    kind = "http_request"

    def __init__(self, method: str, target: str, label: str = "") -> None:
        super().__init__(label or f"{method} {target}")
        self.method, self.target = method, target
        self.future: asyncio.Future = self.loop.create_future()
        self.received_at = time.time()

    def respond(self, status: int, headers: list[tuple[str, str]], body: bytes) -> bool:
        if self.future.done():
            return False
        self.future.set_result((status, headers, body))
        return True

    def _close_now(self) -> None:
        self.respond(503, [("Content-Type", "text/plain")], b"server stopping")

    def info(self):
        return {"method": self.method, "target": self.target, "answered": self.future.done()}


class HttpServer(LoopResource):
    kind = "http_server"

    def __init__(self, label: str = "") -> None:
        super().__init__(label)
        self.server = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.pending: set[HttpRequest] = set()
        self.port = 0
        self.served = self.timeouts = 0

    def _close_now(self) -> None:
        if self.server is not None:
            self.server.close()
        for r in list(self.pending):
            r.close("server closed")
        self.queue.put_nowait(None)

    async def _aclose(self) -> None:
        if self.server is not None:
            await self.server.wait_closed()

    def info(self):
        return {"port": self.port, "pending": len(self.pending), "served": self.served, "timeouts": self.timeouts}


register_type(HTTP_REQ, HttpRequest, "HTTP Request", "#ef6c00", "A received HTTP request awaiting its response")
register_type(HTTP_SERVER, HttpServer, "HTTP Server", "#e65100", "A listening HTTP server")


def _text(status, msg):
    return status, [("Content-Type", "text/plain; charset=utf-8")], msg.encode()


class HttpListener(Node):
    """Serves HTTP (a streaming node). For every request it outputs method, path, query,
    headers, body (and ``json`` when the body is JSON) plus the ``request`` handle, and fires
    ``received``. Wire ``request`` to an HTTP Response node to answer.

    Binds to 127.0.0.1 by default. ``token`` (a secret) requires ``Authorization: Bearer``.
    ``methods`` and ``path_prefix`` restrict what is accepted (others get 405/404)."""
    identifier = "quanta.network.http_listener"
    display_name = "HTTP Listener"
    category = CAT
    side_effects = True
    streaming = True
    run_in_thread = False
    outputs = {"server": Output(HTTP_SERVER), "port": Output("core.int"),
               "request": Output(HTTP_REQ, description="answer it with HTTP Response"),
               "method": Output("core.string"), "path": Output("core.string"), "query": Output("core.dict"),
               "headers": Output("core.dict", description="lower-case names"), "body": Output("core.bytes"),
               "text": Output("core.string"), "json": Output("core.any", description="None unless JSON"),
               "client": Output("core.string")}
    event_outputs = {"listening": EventOutput(description="payload: the bound port"),
                     "received": EventOutput(description="payload: 'METHOD /path'")}
    parameters = {**bind_params(8080),
                  "path_prefix": Parameter("string", default="/", description="other paths get 404"),
                  "methods": Parameter("string", default="GET,POST,PUT,PATCH,DELETE",
                                       description="comma separated; others get 405"),
                  "token": Parameter("secret", default="", description="required bearer token (empty = none)"),
                  "timeout": Parameter("float", default=30.0, minimum=0.1, maximum=3600, unit="s",
                                       description="unanswered requests get 504 after this"),
                  "max_body": Parameter("int", default=10 * 1024 * 1024, minimum=0, unit="B",
                                        description="larger bodies get 413"),
                  "max_pending": Parameter("int", default=256, minimum=1, maximum=100000,
                                           description="requests waiting for an answer; more get 503"),
                  **tls_params(server=True)}

    def setup(self, ctx):
        self._stream = None
        self._server = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        import h11
        p = dict(self.parameters)
        check_bind(p["host"], ctx)
        tls = server_tls(p)
        methods = {m.strip().upper() for m in p["methods"].split(",") if m.strip()}
        prefix = p["path_prefix"] or "/"
        token = p["token"]
        if self._stream is not None:
            self._stream.cancel()
        if self._server is not None:
            self._server.close("restarted")
        srv = ctx.own(HttpServer())
        self._server = srv

        async def write(conn, writer, status, headers, body, head=False):
            hs = [(k, v) for k, v in headers if k.lower() not in ("content-length", "transfer-encoding")]
            hs.append(("Content-Length", str(len(body))))
            if not any(k.lower() == "server" for k, _ in hs):
                hs.append(("Server", "QUANTA"))
            writer.write(conn.send(h11.Response(status_code=status, headers=hs,
                                                reason=REASONS.get(status, "").encode())))
            if body and not head:
                writer.write(conn.send(h11.Data(data=body)))
            writer.write(conn.send(h11.EndOfMessage()))
            await writer.drain()

        async def handle(reader, writer):
            conn = h11.Connection(h11.SERVER, max_incomplete_event_size=64 * 1024)
            client = peer(writer.get_extra_info("peername"))
            try:
                while not srv.closed:
                    ev = await next_event(conn, reader)
                    if ev is None or isinstance(ev, h11.ConnectionClosed):
                        break
                    if not isinstance(ev, h11.Request):
                        break
                    method = ev.method.decode("ascii", "replace").upper()
                    target = ev.target.decode("utf-8", "replace")
                    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in ev.headers}
                    body, too_big = bytearray(), False
                    while True:
                        e = await next_event(conn, reader)
                        if e is None:
                            return
                        if isinstance(e, h11.Data):
                            if len(body) + len(e.data) > p["max_body"]:
                                too_big = True
                            else:
                                body += e.data
                        elif isinstance(e, h11.EndOfMessage):
                            break
                        else:
                            return
                    url = urlsplit(target)
                    path = unquote(url.path)
                    if too_big:
                        status, hs, out = _text(413, "body too large")
                    elif token and not hmac.compare_digest(headers.get("authorization", ""), f"Bearer {token}"):
                        status, hs, out = _text(401, "unauthorized")
                        hs.append(("WWW-Authenticate", "Bearer"))
                    elif not path.startswith(prefix):
                        status, hs, out = _text(404, "not found")
                    elif method not in methods and not (method == "HEAD" and "GET" in methods):
                        status, hs, out = _text(405, "method not allowed")
                    elif len(srv.pending) >= p["max_pending"]:
                        status, hs, out = _text(503, "busy")
                    else:
                        req = HttpRequest(method, target)
                        req.owner, req.run_id = ctx.node_id, ctx.run_id
                        srv.pending.add(req)
                        text = bytes(body).decode("utf-8", "replace")
                        value = None
                        if body and "json" in headers.get("content-type", ""):
                            try:
                                value = json.loads(text)
                            except ValueError:
                                value = None
                        srv.queue.put_nowait(({"request": req, "method": method, "path": path,
                                               "query": dict(parse_qsl(url.query, keep_blank_values=True)),
                                               "headers": headers, "body": bytes(body), "text": text,
                                               "json": value, "client": client}, f"{method} {path}"))
                        try:
                            status, hs, out = await asyncio.wait_for(asyncio.shield(req.future), p["timeout"])
                        except asyncio.TimeoutError:
                            srv.timeouts += 1
                            status, hs, out = _text(504, "no response from the workflow")
                        finally:
                            req.close("answered")
                            srv.pending.discard(req)
                    srv.served += 1
                    await write(conn, writer, status, hs, out, head=method == "HEAD")
                    if conn.our_state is h11.MUST_CLOSE or conn.their_state is h11.MUST_CLOSE:
                        break
                    try:
                        conn.start_next_cycle()
                    except h11.LocalProtocolError:
                        break
            except h11.RemoteProtocolError:
                try:
                    await write(conn, writer, *_text(400, "bad request"))
                except Exception:  # noqa: BLE001
                    pass
            except (ConnectionError, OSError):
                pass
            finally:
                writer.close()

        async def next_event(conn, reader):
            while True:
                ev = conn.next_event()
                if ev is not h11.NEED_DATA:
                    return ev
                try:
                    data = await asyncio.wait_for(reader.read(65536), 300)
                except asyncio.TimeoutError:
                    return None
                conn.receive_data(data)
        try:
            srv.server = await asyncio.start_server(handle, p["host"], p["port"], ssl=tls)
        except OSError as exc:
            srv.close(f"bind failed: {exc}")
            raise NodeError(f"cannot listen on {p['host']}:{p['port']}: {exc}") from None
        srv.port = srv.server.sockets[0].getsockname()[1]
        srv.label = f"http://{p['host']}:{srv.port}"

        async def body(stream):
            await stream.emit({}, {"listening": srv.port})
            while True:
                item = await srv.queue.get()
                if item is None:
                    break
                outputs, label = item
                if outputs["request"].closed:  # timed out while queued
                    continue
                stream.count("requests")
                await stream.emit(outputs, {"received": label})
        self._stream = ctx.stream(body)
        return {"server": srv, "port": srv.port}


class HttpResponse(Node):
    """Answers the request it is given. ``body``: bytes and text as they are, dict and list as
    JSON (Content-Type set accordingly unless ``headers`` names one). Answering twice, or after
    the timeout, fails the node unless ``ignore_late`` is on."""
    identifier = "quanta.network.http_response"
    display_name = "HTTP Response"
    category = CAT
    side_effects = True
    run_in_thread = False
    inputs = {"request": Input(HTTP_REQ), "body": Input("core.any", optional=True),
              "status": Input("core.int", optional=True, description="overrides the parameter"),
              "headers": Input("core.dict", optional=True, description="added to the parameter's")}
    outputs = {"sent": Output("core.bool")}
    parameters = {"status": Parameter("int", default=200, minimum=100, maximum=599),
                  "headers": Parameter("json", default={}),
                  "content_type": Parameter("string", default="", description="empty = from the body"),
                  "ignore_late": Parameter("bool", default=False)}

    async def process(self, inputs, ctx):
        req: HttpRequest = inputs["request"]
        p = self.parameters
        v = inputs.get("body")
        if v is None:
            body, ctype = b"", "text/plain; charset=utf-8"
        elif isinstance(v, (bytes, bytearray, memoryview)):
            body, ctype = bytes(v), "application/octet-stream"
        elif isinstance(v, str):
            body, ctype = v.encode(), "text/plain; charset=utf-8"
        else:
            try:
                body, ctype = json.dumps(v, default=str).encode(), "application/json"
            except (TypeError, ValueError) as exc:
                raise NodeError(f"cannot encode the body as JSON: {exc}") from None
        hdrs = {**{str(k): str(x) for k, x in (p["headers"] or {}).items()},
                **{str(k): str(x) for k, x in (inputs.get("headers") or {}).items()}}
        if not any(k.lower() == "content-type" for k in hdrs):
            hdrs["Content-Type"] = p["content_type"] or ctype
        status = int(inputs.get("status") or p["status"])
        ok = not req.closed and req.respond(status, list(hdrs.items()), body)
        if not ok and not p["ignore_late"]:
            raise NodeError(f"{req} was already answered or timed out")
        return {"sent": ok}


HTTP_NODES = [HttpListener, HttpResponse]
