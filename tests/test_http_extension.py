"""quanta.http: requests, parsing, HTTP errors as responses, transport failures, lifecycle, dependencies."""
from __future__ import annotations

import asyncio
import logging
import socket
from pathlib import Path

import pytest

from quanta.sdk import NodeError

from conftest import DEMO_EXTENSIONS, wf
from http_server import LocalServer
from test_extension_manager import FakeBackend, install, new_app


class Ctx:
    def __init__(self):
        self.counters = {}

    def count(self, name, n=1):
        self.counters[name] = self.counters.get(name, 0) + n


@pytest.fixture(scope="module")
def server():
    with LocalServer() as s:
        yield s


def request(app, inputs, **params):
    async def go():
        node = app.nodes.get("quanta.http.request")(params)
        await node.setup(None)
        try:
            ctx = Ctx()
            out = await node.process(inputs, ctx)
            return out, ctx.counters
        finally:
            await node.teardown(None)
            assert node.client is None
    return asyncio.run(go())


def test_definition(app):
    cls = app.nodes.get("quanta.http.request")
    assert cls.category == "Network/HTTP" and cls.auto == "never"
    assert [n for n, p in cls.inputs.items() if not p.optional] == ["url"]
    assert set(cls.outputs) == {"status", "headers", "text", "json", "raw", "elapsed", "success"}
    assert cls.outputs["json"].type == "quanta.http.json"
    assert app.types.validate_value("quanta.http.json", {"a": [1, None, 2.5, "x", True]})
    assert not app.types.validate_value("quanta.http.json", {1: "x"})
    assert not app.types.validate_value("quanta.http.json", {"a": object()})
    deep = []
    for _ in range(100_000):
        deep = [deep]
    assert app.types.validate_value("quanta.http.json", deep)  # iterative: no RecursionError


def test_get_json(app, server):
    out, counters = request(app, {"url": server.url + "/json"})
    assert out["status"] == 200 and out["success"] is True
    assert out["json"] == {"name": "quanta", "values": [1, 2, 3], "nested": {"ok": True}}
    assert out["raw"].startswith(b"{") and out["text"] == out["raw"].decode()
    assert out["headers"]["content-type"] == "application/json"
    assert isinstance(out["elapsed"], float) and out["elapsed"] >= 0
    assert counters == {"status_2xx": 1}


def test_text_charset_and_non_json(app, server):
    out, _ = request(app, {"url": server.url + "/text"})
    assert out["text"] == "héllo" and "json" not in out
    out, counters = request(app, {"url": server.url + "/badjson"})
    assert out["status"] == 200 and "json" not in out and counters["json_unavailable"] == 1
    out, _ = request(app, {"url": server.url + "/text"}, json_mode="always")
    assert "json" not in out
    out, _ = request(app, {"url": server.url + "/json"}, json_mode="never")
    assert "json" not in out


@pytest.mark.parametrize("code", [404, 500, 503])
def test_http_errors_are_responses(app, server, code):
    out, counters = request(app, {"url": f"{server.url}/status/{code}"})
    assert out["status"] == code and out["success"] is False and out["json"] == {"error": code}
    assert counters == {f"status_{code // 100}xx": 1}


def test_methods_query_headers_body(app, server):
    u = server.url + "/echo"
    out, _ = request(app, {"url": u, "query": {"a": 1, "b": "x y"}, "headers": {"X-Test": "yes"}})
    assert out["json"]["query"] == {"a": "1", "b": "x y"} and out["json"]["x_test"] == "yes"
    out, _ = request(app, {"url": u, "body": {"k": [1, 2]}}, method="POST")
    assert out["json"]["method"] == "POST" and out["json"]["body"] == '{"k": [1, 2]}'
    assert out["json"]["content_type"] == "application/json"
    out, _ = request(app, {"url": u, "body": "plain"}, method="PUT")
    assert out["json"]["body"] == "plain" and out["json"]["content_type"].startswith("text/plain")
    out, _ = request(app, {"url": u, "body": b"\x01\x02"}, method="PATCH", body_mode="bytes")
    assert out["json"]["method"] == "PATCH"
    out, _ = request(app, {"url": u, "body": {"a": "1", "b": 2}}, method="POST", body_mode="form")
    assert out["json"]["body"] == "a=1&b=2"
    out, _ = request(app, {"url": u, "body": "x", "headers": {"Content-Type": "application/xml"}}, method="POST")
    assert out["json"]["content_type"] == "application/xml"  # user headers win
    for m in ("DELETE", "OPTIONS"):
        assert request(app, {"url": u}, method=m)[0]["json"]["method"] == m
    out, _ = request(app, {"url": server.url + "/json"}, method="HEAD")
    assert out["status"] == 200 and out["raw"] == b"" and "json" not in out


def test_invalid_request_inputs(app, server):
    with pytest.raises(NodeError, match="absolute http"):
        request(app, {"url": "ftp://x/y"})
    with pytest.raises(NodeError, match="header names and values"):
        request(app, {"url": server.url, "headers": {"a": 1}})
    with pytest.raises(NodeError, match="body_mode 'text'"):
        request(app, {"url": server.url, "body": 3}, method="POST", body_mode="text")
    with pytest.raises(NodeError, match="cannot be sent as JSON"):
        request(app, {"url": server.url, "body": {"a": object()}}, method="POST")


def test_redirects(app, server):
    out, _ = request(app, {"url": server.url + "/redirect"})
    assert out["status"] == 200 and out["json"]["name"] == "quanta"
    out, _ = request(app, {"url": server.url + "/redirect"}, follow_redirects=False)
    assert out["status"] == 302 and out["success"] is False


def test_timeout_and_size_limit(app, server):
    with pytest.raises(NodeError, match="timed out"):
        request(app, {"url": server.url + "/slow", "query": {"s": "1"}}, timeout=0.1)
    with pytest.raises(NodeError, match="max_response_bytes"):
        request(app, {"url": server.url + "/big", "query": {"n": "5000"}}, max_response_bytes=1000)


def test_connection_failure_does_not_leak_secrets(app):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    with pytest.raises(NodeError, match="connection failed|timed out") as err:  # Windows may time out
        request(app, {"url": f"http://user:pw@127.0.0.1:{port}/p?token=SECRET"}, timeout=2)
    assert "SECRET" not in str(err.value) and "pw" not in str(err.value)


def test_dns_failure(app):
    with pytest.raises(NodeError):
        request(app, {"url": "http://quanta-test.invalid/"}, timeout=5)


def test_client_reused_across_activations(app, server):
    async def go():
        node = app.nodes.get("quanta.http.request")({})
        await node.setup(None)
        client = node.client
        a = await node.process({"url": server.url + "/counter"}, Ctx())
        b = await node.process({"url": server.url + "/counter"}, Ctx())
        assert node.client is client
        await node.teardown(None)
        return a, b
    a, b = asyncio.run(go())
    assert b["json"]["count"] == a["json"]["count"] + 1


def test_engine_explicit_exec_error_route_and_no_secret_logging(app, server, caplog):
    caplog.set_level(logging.DEBUG)
    w = wf([("clock", "quanta.timing.virtual_clock", {"count": 3, "interval": 1.0}),
            ("url", "quanta.string.constant", {"value": server.url + "/counter"}),
            ("hdr", "quanta.string.constant", {"value": "x"}),
            ("http", "quanta.http.request", {}),
            ("bad", "quanta.http.request", {}),
            ("badurl", "quanta.string.constant", {"value": "http://127.0.0.1:1/?api_key=SECRET"}),
            ("errs", "quanta.timing.event_counter", {}),
            ("show", "quanta.demo.display", {})],
           [("clock.tick", "http.@exec"), ("url.value", "http.url"), ("http.json", "show.value"),
            ("clock.tick", "bad.@exec"), ("badurl.value", "bad.url"), ("bad.@error", "errs.in")],
           )
    before = __import__("http_server").Handler.counter
    res = app.engine.run_sync(w, retain_all=True)
    assert res.nodes["http"].executions == 3
    assert res.outputs["http"]["json"]["count"] == before + 3
    assert res.nodes["bad"].failures == 3 and res.outputs["errs"]["count"] == 3
    assert "SECRET" not in caplog.text


def test_unconnected_exec_does_not_poll(app, server):
    w = wf([("url", "quanta.string.constant", {"value": server.url + "/counter"}),
            ("http", "quanta.http.request", {})], [("url.value", "http.url")])
    res = app.engine.run_sync(w, retain_all=True)
    assert res.nodes["http"].executions == 0  # explicit execution by default


# ---------------------------------------------------------------- dependency management
HTTP_EXT = DEMO_EXTENSIONS / "quanta-http"


def test_manifest_declares_httpx(app):
    rec = app.extensions.records["quanta.http"]
    assert rec.status == "loaded"
    assert rec.manifest.python_dependencies == ["httpx>=0.27,<1"]


def test_missing_httpx_is_reported_before_import(tmp_path):
    import shutil
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    shutil.copytree(HTTP_EXT, bundled / "quanta-http", ignore=shutil.ignore_patterns("__pycache__"))
    app = new_app(tmp_path, FakeBackend(index={"httpx": ["0.28.1"]}), bundled=bundled)
    rec = app.extensions.records["quanta.http"]
    assert rec.status != "loaded" and "httpx" in (rec.error or "")
    assert not rec.imported


def test_install_plans_and_installs_httpx(tmp_path):
    backend = FakeBackend(index={"httpx": ["0.26.0", "0.28.1", "1.0.0"]})
    app = new_app(tmp_path, backend)
    plan, job = install(app, HTTP_EXT)
    assert [c["name"] for c in plan["python"]["changes"]] == ["httpx"]
    assert plan["python"]["changes"][0]["to"] == "0.28.1"  # honours <1
    assert job.status == "succeeded", job.log
    assert app.extensions.records["quanta.http"].status == "loaded"
    assert app.nodes.get("quanta.http.request") is not None
