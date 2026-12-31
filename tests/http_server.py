"""Deterministic local HTTP server for tests and the integration example. No network access needed."""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    counter = 0
    lock = threading.Lock()

    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        path = url.path
        if path == "/json":
            return self._send(200, json.dumps({"name": "quanta", "values": [1, 2, 3], "nested": {"ok": True}}).encode())
        if path == "/counter":
            with Handler.lock:
                Handler.counter += 1
                n = Handler.counter
            return self._send(200, json.dumps({"count": n, "price": 100.0 + n}).encode())
        if path == "/text":
            return self._send(200, "héllo".encode("latin-1"), "text/plain; charset=latin-1")
        if path.startswith("/status/"):
            code = int(path.rsplit("/", 1)[1])
            return self._send(code, json.dumps({"error": code}).encode())
        if path == "/badjson":
            return self._send(200, b"{not json", "application/json")
        if path == "/redirect":
            return self._send(302, b"", "text/plain", {"Location": "/json"})
        if path == "/slow":
            time.sleep(float(q.get("s", "2")))
            return self._send(200, b"{}")
        if path == "/big":
            return self._send(200, b"x" * int(q.get("n", "1000")), "application/octet-stream")
        if path == "/echo":
            return self._send(200, json.dumps({
                "method": self.command, "query": q, "body": body.decode("utf-8", "replace"),
                "content_type": self.headers.get("Content-Type"), "x_test": self.headers.get("X-Test"),
            }).encode(), extra={"X-Multi": "a"})
        return self._send(404, b"not found", "text/plain")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _route


class LocalServer:
    def __init__(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self) -> "LocalServer":
        Handler.counter = 0
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":  # python tests/http_server.py: serve on a fixed port for manual testing
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"serving on http://127.0.0.1:{port} (/json, /counter, /text, /status/<code>, /echo, ...)")
    srv.serve_forever()
