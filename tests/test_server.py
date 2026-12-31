"""HTTP + WebSocket API."""
import json
import shutil

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from quanta.server import create_app  # noqa: E402

from conftest import ROOT  # noqa: E402


@pytest.fixture
def client(app, tmp_path):
    wdir = tmp_path / "workflows"
    shutil.copytree(ROOT / "workflows", wdir)
    with TestClient(create_app(app, wdir)) as c:
        yield c


def feedback():
    return json.loads((ROOT / "workflows" / "demo-feedback.json").read_text(encoding="utf-8"))


def test_catalog(client):
    nodes = {d["identifier"]: d for d in client.get("/api/nodes").json()}
    clock = nodes["quanta.timing.virtual_clock"]
    assert clock["flags"]["source"] and clock["event_outputs"][0]["name"] == "tick"
    assert {p["name"] for p in clock["control_inputs"]} == {"@exec", "@publish"}
    assert "core.float" in {t["id"] for t in client.get("/api/types").json()["types"]}
    assert {e["id"] for e in client.get("/api/extensions").json()["extensions"]} >= {"quanta.demo", "quanta.timing"}


def test_workflow_crud_and_validation(client):
    names = {w["name"] for w in client.get("/api/workflows").json()}
    assert {"demo-arithmetic", "demo-feedback"} <= names
    got = client.get("/api/workflows/demo-feedback").json()
    assert got["validation"]["ok"]
    r = client.put("/api/workflows/copy", json=got["workflow"])
    assert r.status_code == 200 and r.json()["saved"] == "copy.json"
    assert client.get("/api/workflows/copy").status_code == 200
    assert client.get("/api/workflows/..%2Fsecret").status_code in (400, 404)
    bad = got["workflow"] | {"connections": []}
    rep = client.post("/api/validate", json=bad).json()
    assert not rep["ok"] and any(i["code"] == "unconnected_input" for i in rep["issues"])


def test_check_connection(client):
    ok = client.post("/api/check-connection", json={"source_type": "quanta.timing.virtual_clock",
                     "source_port": "tick", "target_type": "quanta.demo.constant", "target_port": "@exec"}).json()
    assert ok == {"ok": True, "reason": None}
    bad = client.post("/api/check-connection", json={"source_type": "quanta.timing.virtual_clock",
                      "source_port": "tick", "target_type": "quanta.demo.add", "target_port": "a"}).json()
    assert not bad["ok"] and "event port to a data port" in bad["reason"]


def test_run_over_websocket(client):
    with client.websocket_connect("/api/ws") as ws:
        assert json.loads(ws.receive_text())["type"] == "hello"
        r = client.post("/api/runs", json={"workflow": feedback()})
        assert r.status_code == 200
        run_id = r.json()["run_id"]
        seen = []
        while True:
            e = json.loads(ws.receive_text())
            seen.append(e)
            if e["type"] == "run_finished" and e["run_id"] == run_id:
                break
    texts = [e["data"]["text"] for e in seen if e["type"] == "node_display"]
    assert texts == ["acc: 1.5", "acc: 3.0", "acc: 4.5", "acc: 6.0"]
    summary = client.get(f"/api/runs/{run_id}").json()
    assert summary["status"] == "completed" and summary["nodes"]["acc"]["executions"] == 4


def test_invalid_run_and_options(client):
    w = feedback() | {"connections": []}
    r = client.post("/api/runs", json={"workflow": w})
    assert r.status_code == 422 and not r.json()["validation"]["ok"]
    r = client.post("/api/runs", json={"workflow": feedback(), "options": {"rm_rf": True}})
    assert r.status_code == 400


def test_cross_origin_refused(client):
    r = client.post("/api/validate", json=feedback(), headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/validate", json=feedback(), headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 200
