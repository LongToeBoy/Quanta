"""File > Restart: the endpoint asks the hosting ``quanta serve`` process to restart itself."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from quanta.server import create_app  # noqa: E402


def _client(app, tmp_path):
    web = create_app(app, tmp_path)
    return web, TestClient(web)


def test_restart_unsupported_without_host(app, tmp_path):
    _, c = _client(app, tmp_path)
    r = c.post("/api/restart")
    assert r.status_code == 409


def test_restart_calls_hook(app, tmp_path):
    web, c = _client(app, tmp_path)
    called = []
    web.state.restart = lambda: called.append(1)
    assert c.post("/api/restart").json() == {"ok": True}
    assert called == [1]
