"""HTTP Request node.

One ``httpx.AsyncClient`` per node instance and run: created in setup(), closed in teardown(), reused
(with connection pooling) by every activation in between. HTTP status codes are responses, not
errors; only transport problems (DNS, connect, TLS, timeouts, protocol errors, oversized bodies)
fail the activation. There are no retries and no polling: trigger it from a clock and route @error
for those.
"""
from __future__ import annotations

import json
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

import httpx

from quanta.sdk import Input, Node, NodeError, Output, Parameter, TypeDef

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
BODY_MODES = ("auto", "json", "text", "bytes", "form")
JSON_MODES = ("auto", "always", "never")
_SCALARS = (str, int, float, bool, type(None))


def is_json_value(value: Any, max_items: int = 1_000_000) -> bool:
    """True if ``value`` is made only of dict (str keys), list, str, int, float, bool and None.

    Iterative, so deeply nested documents cannot exhaust the recursion limit.
    """
    stack, seen = [value], 0
    while stack:
        v = stack.pop()
        seen += 1
        if seen > max_items:
            return False
        if isinstance(v, _SCALARS):
            continue
        if isinstance(v, (list, tuple)):
            stack.extend(v)
        elif isinstance(v, Mapping):
            if not all(isinstance(k, str) for k in v):
                return False
            stack.extend(v.values())
        else:
            return False
    return True


def _json_preview(value: Any) -> dict:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return {"kind": "text", "text": text if len(text) <= 400 else text[:400] + "..."}


JSON_TYPE = TypeDef("quanta.http.json", "JSON value", "#ce93d8",
                    "Any JSON document: object, array, string, number, boolean or null. Connect it to "
                    "inputs of type Any (for example a Python Code node).",
                    validator=is_json_value, preview=_json_preview)


def redact_url(url: str) -> str:
    """scheme://host[:port]/path, without credentials, query or fragment (they often carry secrets)."""
    try:
        p = urllib.parse.urlsplit(url)
        host = p.hostname or ""
        if p.port:
            host = f"{host}:{p.port}"
        return urllib.parse.urlunsplit((p.scheme, host, p.path, "", ""))
    except ValueError:
        return "<invalid url>"


def _is_json_type(content_type: str) -> bool:
    ct = content_type.split(";", 1)[0].strip().lower()
    return ct == "application/json" or ct.endswith("+json")


class HttpRequest(Node):
    """Sends one HTTP request per activation."""
    identifier = "quanta.http.request"
    display_name = "HTTP Request"
    description = ("Sends one HTTP/HTTPS request per activation (explicit: connect @exec, or set the node's "
                   "timing.auto). Any received response, including 4xx/5xx, publishes its outputs; 'success' "
                   "tells 2xx apart. DNS, connection, TLS, timeout and protocol failures fail the activation "
                   "and fire @error. TLS certificates are always verified. No retries.")
    category = "Network/HTTP"
    version = "1.0.0"
    inputs = {
        "url": Input("core.string", "Absolute http:// or https:// URL"),
        "headers": Input("core.dict", "Request headers (name -> string)", optional=True),
        "query": Input("core.dict", "Query parameters, merged into the URL (name -> value or list)", optional=True),
        "body": Input("core.any", "Request body, interpreted by 'body_mode'", optional=True),
    }
    outputs = {
        "status": Output("core.int", "HTTP status code"),
        "headers": Output("core.dict", "Response headers, lowercase names; repeated headers joined with ', '"),
        "text": Output("core.string", "Body decoded with the response charset (UTF-8 if none; invalid bytes replaced)"),
        "json": Output("quanta.http.json", "Parsed JSON body. Not published when the body is not JSON"),
        "raw": Output("core.bytes", "Body bytes"),
        "elapsed": Output("core.float", "Seconds from sending the request to reading the whole body"),
        "success": Output("core.bool", "True for a 2xx status"),
    }
    parameters = {
        "method": Parameter("choice", default="GET", choices=METHODS, runtime_mutable=True),
        "timeout": Parameter("float", default=30.0, minimum=0.001, unit="s", runtime_mutable=True,
                             description="Connect, read, write and pool timeout, each"),
        "follow_redirects": Parameter("bool", default=True, runtime_mutable=True),
        "body_mode": Parameter("choice", default="auto", choices=BODY_MODES, runtime_mutable=True,
                               description="auto: dict/list as JSON, str as text, bytes as-is"),
        "json_mode": Parameter("choice", default="auto", choices=JSON_MODES, runtime_mutable=True,
                               description="auto: parse when Content-Type is JSON; always: try any body"),
        "max_response_bytes": Parameter("int", default=10_000_000, minimum=1, runtime_mutable=True,
                                        description="Larger bodies fail the activation"),
        "max_connections": Parameter("int", default=10, minimum=1, description="Connection pool size"),
    }
    auto = "never"
    deterministic = False
    side_effects = True
    concurrent_safe = True
    run_in_thread = False
    resources = {"network": True}

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.client: httpx.AsyncClient | None = None

    async def setup(self, context) -> None:
        n = self.parameters["max_connections"]
        self.client = httpx.AsyncClient(verify=True, limits=httpx.Limits(max_connections=n,
                                                                          max_keepalive_connections=n))

    async def teardown(self, context) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            await client.aclose()

    def _body(self, body: Any) -> dict:
        if body is None:
            return {}
        mode = self.parameters["body_mode"]
        if mode == "auto":
            mode = "bytes" if isinstance(body, (bytes, bytearray, memoryview)) else \
                "text" if isinstance(body, str) else "json"
        if mode == "json":
            if not is_json_value(body):
                raise NodeError(f"body of type {type(body).__name__} cannot be sent as JSON")
            return {"content": json.dumps(body).encode(), "headers": {"content-type": "application/json"}}
        if mode == "text":
            if not isinstance(body, str):
                raise NodeError(f"body_mode 'text' needs a string body, got {type(body).__name__}")
            return {"content": body.encode("utf-8"), "headers": {"content-type": "text/plain; charset=utf-8"}}
        if mode == "bytes":
            if not isinstance(body, (bytes, bytearray, memoryview)):
                raise NodeError(f"body_mode 'bytes' needs a bytes body, got {type(body).__name__}")
            return {"content": bytes(body)}
        if not isinstance(body, Mapping):
            raise NodeError(f"body_mode 'form' needs a dictionary body, got {type(body).__name__}")
        return {"data": {str(k): v if isinstance(v, (list, tuple)) else str(v) for k, v in body.items()}}

    async def process(self, inputs, context):
        if self.client is None:
            raise NodeError("HTTP client is not initialised")
        p = self.parameters
        url = inputs["url"]
        if not isinstance(url, str) or urllib.parse.urlsplit(url).scheme.lower() not in ("http", "https"):
            raise NodeError(f"url must be an absolute http:// or https:// URL, got {redact_url(str(url))!r}")
        headers = inputs.get("headers") or {}
        bad = [k for k, v in headers.items() if not isinstance(k, str) or not isinstance(v, str)]
        if bad:
            raise NodeError(f"header names and values must be strings (bad: {sorted(map(str, bad))})")
        method, safe = p["method"], redact_url(url)
        body = self._body(inputs.get("body"))
        extra_headers = body.pop("headers", {})
        user = {k.lower() for k in headers}
        merged = {**{k: v for k, v in extra_headers.items() if k.lower() not in user}, **headers}  # user wins
        limit = p["max_response_bytes"]
        t0 = time.perf_counter()
        try:
            request = self.client.build_request(method, url, params=inputs.get("query") or None, headers=merged,
                                                timeout=p["timeout"], **body)
            response = await self.client.send(request, stream=True, follow_redirects=p["follow_redirects"])
            try:
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise NodeError(f"{method} {safe}: response body exceeds max_response_bytes ({limit})")
                    chunks.append(chunk)
            finally:
                await response.aclose()
        except httpx.TimeoutException as exc:
            raise NodeError(f"{method} {safe}: timed out after {p['timeout']} s ({type(exc).__name__})") from None
        except httpx.ConnectError as exc:
            raise NodeError(f"{method} {safe}: connection failed: {exc}") from None
        except httpx.TooManyRedirects:
            raise NodeError(f"{method} {safe}: too many redirects") from None
        except httpx.HTTPError as exc:
            raise NodeError(f"{method} {safe}: {type(exc).__name__}: {exc}") from None
        except (TypeError, ValueError) as exc:  # invalid query/header/body values rejected by httpx
            raise NodeError(f"{method} {safe}: invalid request: {exc}") from None
        elapsed = time.perf_counter() - t0
        raw = b"".join(chunks)
        encoding = response.charset_encoding or "utf-8"
        try:
            text = raw.decode(encoding, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        hdrs: dict[str, str] = {}
        for k, v in response.headers.multi_items():
            k = k.lower()
            hdrs[k] = f"{hdrs[k]}, {v}" if k in hdrs else v
        out = {"status": response.status_code, "headers": hdrs, "text": text, "raw": raw, "elapsed": elapsed,
               "success": 200 <= response.status_code < 300}
        jm = p["json_mode"]
        if raw and (jm == "always" or (jm == "auto" and _is_json_type(hdrs.get("content-type", "")))):
            try:
                out["json"] = json.loads(text)
            except (ValueError, RecursionError):
                context.count("json_unavailable")
        context.count(f"status_{response.status_code // 100}xx")
        return out


HTTP_NODES = [HttpRequest]
