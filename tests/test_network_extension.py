"""quanta.network over loopback: TCP (framings, echo, read), UDP, WebSocket, HTTP listener with
concurrent out-of-order answers, MQTT with a fake paho client, localhost defaults, cleanup."""
import asyncio
import json
import socket
import struct

import pytest

from conftest import wf

N = "quanta.network."


def free_port(kind=socket.SOCK_STREAM):
    s = socket.socket(socket.AF_INET, kind)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def run_with(app, w, client, settle=0.3, after=0.2):
    """Run ``w`` in realtime mode, run ``client()`` against it, then stop the run."""
    async def scenario():
        r = app.prepare(w, retain_all=True)
        task = asyncio.create_task(r.execute())
        await asyncio.sleep(settle)
        try:
            got = await asyncio.wait_for(client(), 10)
        finally:
            await asyncio.sleep(after)
            r.cancel()
            res = await asyncio.wait_for(task, 10)
            await r.close()
        return res, got
    return asyncio.run(scenario())


def test_defaults_bind_to_localhost(app):
    for t in ("tcp_listen", "websocket_listen", "http_listener", "udp_open"):
        assert app.nodes.get(N + t).parameters["host"].default == "127.0.0.1", t


@pytest.mark.parametrize("framing,extra,encode,expect", [
    ("delimiter", {}, lambda m: m + b"\n", None),
    ("length_prefixed", {"prefix_size": "2"}, lambda m: struct.pack(">H", len(m)) + m, None),
    ("frames", {"frame_size": 5}, lambda m: m, None),
])
def test_tcp_echo_server_framings(app, framing, extra, encode, expect):
    port = free_port()
    params = {"framing": framing, **extra}
    w = wf([("ls", N + "tcp_listen", {"port": port}),
            ("rx", N + "tcp_receive", params),
            ("tx", N + "tcp_send", params)],
           [("ls.connection", "rx.connection"), ("rx.connection", "tx.connection"), ("rx.data", "tx.data")])
    assert app.validate(w).ok, app.validate(w).issues
    msgs = [b"alpha", b"bravo", b"chars"]

    async def client():
        out = []
        for _ in range(2):  # two clients, each gets its own echoes
            r, wr = await asyncio.open_connection("127.0.0.1", port)
            wr.write(b"".join(encode(m) for m in msgs)[:7])  # split mid-message
            await wr.drain()
            await asyncio.sleep(0.05)
            wr.write(b"".join(encode(m) for m in msgs)[7:])
            await wr.drain()
            want = len(b"".join(encode(m) for m in msgs))
            data = b""
            while len(data) < want:
                data += await asyncio.wait_for(r.read(1024), 3)
            out.append(data)
            wr.close()
        return out
    res, got = run_with(app, w, client)
    full = b"".join(encode(m) for m in msgs)
    assert got == [full, full]
    srv = res.output("ls", "server")
    assert srv.closed and srv.accepted == 2
    assert res.output("rx", "connection").closed


def test_tcp_connect_send_read(app):
    port = free_port()

    async def client():
        async def handle(r, w):
            line = await r.readline()
            w.write(b"echo:" + line)
            await w.drain()
        server = await asyncio.start_server(handle, "127.0.0.1", port)
        async with server:
            w = wf([("c", N + "tcp_connect", {"port": port}),
                    ("s", N + "tcp_send", {"framing": "delimiter"}),
                    ("v", "quanta.string.constant", {"value": "ping"}),
                    ("rd", N + "tcp_read", {"framing": "delimiter", "timeout": 3})],
                   [("c.connection", "s.connection"), ("v.value", "s.data"), ("s.connection", "rd.connection")])
            res = await app.run(w, retain_all=True)
            return res
    async def scenario():
        return await client()
    res = asyncio.run(scenario())
    assert res.status == "completed", {k: v.error for k, v in res.nodes.items()}
    assert res.output("rd", "text") == "echo:ping"
    assert res.output("c", "connection").closed


def test_udp_round_trip(app):
    port = free_port(socket.SOCK_DGRAM)
    w = wf([("u", N + "udp_open", {"port": port}),
            ("rx", N + "udp_receive", {}),
            ("buf", "quanta.state.rolling_buffer", {"capacity": 10})],
           [("u.socket", "rx.socket"), ("rx.text", "buf.value")])

    async def client():
        loop = asyncio.get_running_loop()
        tr, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, remote_addr=("127.0.0.1", port))
        for m in (b"one", b"two", b"three"):
            tr.sendto(m)
        await asyncio.sleep(0.2)
        tr.close()
    res, _ = run_with(app, w, client)
    assert list(res.output("buf", "window")) == ["one", "two", "three"]
    assert res.output("u", "socket").closed


def test_websocket_echo_and_token(app):
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus
    port = free_port()
    w = wf([("ls", N + "websocket_listen", {"port": port, "token": "s3cret"}),
            ("rx", N + "websocket_receive", {"parse_json": True}),
            ("tx", N + "websocket_send", {})],
           [("ls.connection", "rx.connection"), ("rx.connection", "tx.connection"), ("rx.json", "tx.data")])

    async def client():
        with pytest.raises(InvalidStatus):
            await connect(f"ws://127.0.0.1:{port}/x", proxy=None)
        async with connect(f"ws://127.0.0.1:{port}/feed?token=s3cret", proxy=None) as ws:
            await ws.send(json.dumps({"a": 1}))
            return json.loads(await asyncio.wait_for(ws.recv(), 3))
    res, got = run_with(app, w, client)
    assert got == {"a": 1}
    assert res.output("ls", "path") == "/feed?token=s3cret"
    assert res.output("ls", "server").closed


def test_websocket_client_nodes(app):
    from websockets.asyncio.server import serve
    port = free_port()

    async def scenario():
        async def echo(ws):
            async for m in ws:
                await ws.send(m.upper())
        async with serve(echo, "127.0.0.1", port):
            w = wf([("c", N + "websocket_connect", {"url": f"ws://127.0.0.1:{port}/"}),
                    ("rx", N + "websocket_receive", {}),
                    ("v", "quanta.string.constant", {"value": "hi"}),
                    ("tx", N + "websocket_send", {}),
                    ("buf", "quanta.state.rolling_buffer", {"capacity": 5})],
                   [("c.connection", "rx.connection"), ("c.connection", "tx.connection"), ("v.value", "tx.data"),
                    ("rx.text", "buf.value")])
            r = app.prepare(w, retain_all=True)
            task = asyncio.create_task(r.execute())
            await asyncio.sleep(0.5)
            r.cancel()
            res = await asyncio.wait_for(task, 10)
            await r.close()
            return res
    res = asyncio.run(scenario())
    assert list(res.output("buf", "window")) == ["HI"]
    assert res.output("c", "connection").closed


def test_http_concurrent_requests_answered_out_of_order(app):
    import httpx
    port = free_port()
    # /slow waits 0.4 s before its answer, /fast answers at once: answers leave in the
    # opposite order of arrival and must still reach the right client.
    w = wf([("http", N + "http_listener", {"port": port, "timeout": 5}),
            ("wait", "tests.delay", {}, {"timing": {"busy": "parallel"}}),
            ("resp", N + "http_response", {})],
           [("http.request", "wait.request"), ("http.path", "wait.path"), ("http.query", "wait.query"),
            ("http.json", "wait.json"),
            ("wait.request", "resp.request"), ("wait.body", "resp.body")])
    _install_delay_node(app)
    assert app.validate(w).ok, app.validate(w).issues

    async def client():
        async with httpx.AsyncClient(timeout=5) as c:
            slow = asyncio.create_task(c.get(f"http://127.0.0.1:{port}/slow?x=1"))
            await asyncio.sleep(0.05)
            fast = asyncio.create_task(c.post(f"http://127.0.0.1:{port}/fast", json={"v": 2}))
            rs, rf = await slow, await fast
            nf = await c.get(f"http://127.0.0.1:{port}/fast", headers={"X": "1"})
            return rs, rf, nf
    res, (rs, rf, nf) = run_with(app, w, client)
    assert rs.status_code == 200 and rs.json() == {"path": "/slow", "query": {"x": "1"}}
    assert rf.status_code == 200 and rf.json() == {"path": "/fast", "json": {"v": 2}}
    assert nf.status_code == 200
    assert res.output("http", "server").closed


def test_http_limits_and_timeout(app):
    import httpx
    port = free_port()
    w = wf([("http", N + "http_listener", {"port": port, "timeout": 0.3, "max_body": 10, "token": "t",
                                            "methods": "GET"})], [])

    async def client():
        async with httpx.AsyncClient(timeout=5) as c:
            u = f"http://127.0.0.1:{port}/"
            auth = {"Authorization": "Bearer t"}
            return [(await c.get(u)).status_code,
                    (await c.get(u, headers=auth)).status_code,
                    (await c.post(u, headers=auth, content=b"x")).status_code,
                    (await c.put(u, headers=auth, content=b"x" * 50)).status_code]
    res, codes = run_with(app, w, client)
    assert codes == [401, 504, 405, 413]


def _install_delay_node(app):
    from quanta.sdk import Input, Node, Output

    class Delay(Node):
        identifier = "tests.delay"
        display_name = "Delay"
        category = "Test"
        concurrent_safe = True
        run_in_thread = False
        inputs = {"request": Input("quanta.network.http_request"), "path": Input("core.string"),
                  "query": Input("core.dict"), "json": Input("core.any", optional=True)}
        outputs = {"request": Output("quanta.network.http_request"), "body": Output("core.any")}

        async def process(self, inputs, ctx):
            req, path = inputs["request"], inputs["path"]
            if path == "/slow":
                await asyncio.sleep(0.4)
            body = {"path": path}
            if inputs["query"]:
                body["query"] = inputs["query"]
            if inputs.get("json") is not None:
                body["json"] = inputs["json"]
            return {"request": req, "body": body}
    app.nodes.register(Delay, owner="tests")


class FakeInfo:
    rc = 0

    def wait_for_publish(self, timeout=None):
        pass

    def is_published(self):
        return True


class FakeMqtt:
    """Just enough of paho's Client: loops published messages back to matching subscribers."""
    def __init__(self, *a, **k):
        self.subs, self.published, self.stopped = [], [], False

    def username_pw_set(self, u, p):
        self.auth = (u, p)

    def connect_async(self, host, port, keepalive):
        self.addr = (host, port)

    def loop_start(self):
        self.on_connect(self, None, {}, 0, None)

    def loop_stop(self):
        self.stopped = True

    def disconnect(self):
        pass

    def subscribe(self, topic, qos):
        self.subs.append(topic)

    def unsubscribe(self, topic):
        self.subs.remove(topic)

    def publish(self, topic, payload, qos, retain):
        self.published.append((topic, payload))

        class M:
            pass
        m = M()
        m.topic, m.payload, m.qos, m.retain = topic, payload, qos, retain
        self.on_message(self, None, m)
        return FakeInfo()


def test_mqtt_publish_receive_with_fake_client(app, monkeypatch):
    import importlib
    mod = importlib.import_module(app.nodes.get(N + "mqtt_connect").__module__)
    clients = []
    monkeypatch.setattr(mod, "CLIENT_FACTORY", lambda *a: clients.append(FakeMqtt()) or clients[-1])
    assert mod.topic_matches("a/+/c", "a/b/c") and mod.topic_matches("a/#", "a/b/c")
    assert not mod.topic_matches("a/+", "a/b/c")
    w = wf([("m", N + "mqtt_connect", {"username": "u", "password": "p"}),
            ("rx", N + "mqtt_receive", {"topic": "sensors/+/t", "parse_json": True}),
            ("buf", "quanta.state.rolling_buffer", {"capacity": 10})],
           [("m.client", "rx.client"), ("rx.json", "buf.value")])

    async def client():
        await asyncio.sleep(0.1)
        fake = clients[0]
        for topic, v in (("sensors/a/t", 1), ("other/x", 2), ("sensors/b/t", 3)):
            fake.publish(topic, json.dumps({"v": v}).encode(), 0, False)
    res, _ = run_with(app, w, client)
    assert list(res.output("buf", "window")) == [{"v": 1}, {"v": 3}]
    assert clients[0].auth == ("u", "p") and clients[0].stopped
    assert res.output("m", "client").closed


def test_exposed_listener_is_counted(app):
    port = free_port()
    w = wf([("ls", N + "tcp_listen", {"host": "0.0.0.0", "port": port})], [])

    async def client():
        pass
    res, _ = run_with(app, w, client, settle=0.2, after=0)
    assert res.nodes["ls"].counters.get("exposed_listeners") == 1
