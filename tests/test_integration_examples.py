"""The integration examples A to G (workflows/example-*.json): each runs end to end against
simulated hardware, local servers and temporary files, with the shipped parameters changed only
where a test needs a free port, a temporary path or a faster rate."""
import asyncio
import json
import math
import socket
import time

import numpy as np
import pytest

from quanta.graph import load_workflow

from conftest import ROOT
from http_server import LocalServer

WORKFLOWS = ROOT / "workflows"
EXAMPLES = ["example-a-hardware-telemetry", "example-b-signal-processing", "example-c-monitoring",
            "example-d-web-service", "example-e-record", "example-e-analysis", "example-f-interactive",
            "example-g-historical-simulation"]


def load(name):
    return load_workflow(WORKFLOWS / f"{name}.json")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def until(predicate, timeout=8.0):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "condition not reached in time"
        await asyncio.sleep(0.01)


def ex(run, node):
    return run.rt[node].stats.executions


def out(run, node, port):
    slot = run.slots.get((node, port))
    return None if slot is None else slot.value


def live(app, w, scenario, **kw):
    """Run ``w`` until cancelled, run ``scenario(run)`` against it, then stop it."""
    async def main():
        run = app.prepare(w, until="cancelled", retain_all=True, **kw)
        task = asyncio.create_task(run.execute())
        try:
            got = await asyncio.wait_for(scenario(run), 15)
        finally:
            run.cancel()
            res = await asyncio.wait_for(task, 10)
            await run.close()
        return res, got
    return asyncio.run(main())


@pytest.fixture
def server():
    with LocalServer() as s:
        yield s


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_validates_with_shipped_extensions(app, name):
    w = load(name)
    report = app.validate(w)
    assert report.ok, report.to_dict()
    nodes = list(w.nodes) + [n for d in w.subgraphs.values() for n in d.nodes]
    owners = {app.nodes.owner(n.type) for n in nodes} - {"core"}  # subgraph and group nodes are built in
    assert set(w.requirements.extensions) == owners
    assert all(app.extensions.records[o].status == "loaded" for o in owners)
    raw = json.loads((WORKFLOWS / f"{name}.json").read_text(encoding="utf-8"))
    assert raw["id"] == name and raw["description"]


def test_a_hardware_telemetry_simulated_serial_to_http(app, server):
    w = load("example-a-hardware-telemetry")
    w.node("url").parameters["value"] = server.url + "/echo"
    w.node("clock").parameters["rate"] = 5.0

    async def scenario(run):
        await until(lambda: ex(run, "upload") >= 3 and ex(run, "unpack") >= 20)
    res, _ = live(app, w, scenario)
    assert res.nodes["unpack"].failures == 0 and res.nodes["upload"].failures == 0
    seq = res.output("unpack", "sequence")
    assert seq >= 19
    assert abs(res.output("unpack", "value")) <= 1.0 and res.output("unpack", "time") > 0
    sent = res.output("upload", "json")
    window = json.loads(sent["body"])
    assert res.output("upload", "status") == 200 and sent["method"] == "POST"
    assert 1 <= len(window) <= 20 and all(-1.0 <= v <= 1.0 for v in window)
    assert res.output("mean", "result") == pytest.approx(sum(res.output("buffer", "window")) / len(res.output("buffer", "window")))
    assert res.output("port", "connection").closed  # the run owns the port and closes it


def test_b_signal_processing_finds_the_tone(app):
    w = load("example-b-signal-processing")
    w.node("mic").parameters.update(max_blocks=3, device="sim://sine?frequency=1000&amplitude=0.5")  # the example uses the default microphone
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed", res.reason
    mag = res.output("mag", "result")
    assert mag.shape == (513,)
    peak_hz = int(np.argmax(mag)) * 8000 / 1024
    assert peak_hz == pytest.approx(1000.0, abs=8000 / 1024)
    view = res.displays["spectrum"]
    assert view["kind"] == "plot" and view["data"]["peak"]["x"] == pytest.approx(1000.0, abs=8000 / 1024)


def test_c_monitoring_notifies_only_above_threshold(app, server):
    w = load("example-c-monitoring")
    w.node("url").parameters["value"] = server.url + "/counter"
    w.node("notify_url").parameters["value"] = server.url + "/echo"
    w.node("clock").parameters.update({"rate": 20.0, "count": 6})
    res = app.run_sync(w, retain_all=True, trust_code=True)
    assert res.status == "completed", res.reason
    # /counter prices are 101 ... 106; the threshold is 103.5
    assert res.nodes["fetch"].executions == 6 and res.nodes["check"].executions == 6
    assert res.nodes["notify"].executions == 3
    body = json.loads(res.output("notify", "json")["body"])
    assert body["price"] == 106.0 and body["alerts"] == 3


def test_d_web_service_answers_concurrent_requests(app):
    import httpx
    w = load("example-d-web-service")
    port = free_port()
    w.node("http").parameters["port"] = port
    base = f"http://127.0.0.1:{port}"

    async def scenario(run):
        await until(lambda: out(run, "http", "port"))
        async with httpx.AsyncClient(timeout=5) as c:
            hello = [c.get(f"{base}/hello", params={"name": f"n{i}"}) for i in range(12)]
            adds = [c.post(f"{base}/add", json={"a": i, "b": 0.5}) for i in range(12)]
            rs = await asyncio.gather(*hello, *adds, c.post(f"{base}/add", json={"a": "x"}), c.get(f"{base}/nope"))
            stats = await c.get(f"{base}/stats")
        return rs, stats
    res, (rs, stats) = live(app, w, scenario, trust_code=True)
    for i in range(12):
        assert rs[i].status_code == 200 and rs[i].json() == {"message": f"hello n{i}"}
        assert rs[12 + i].json() == {"sum": i + 0.5}
    assert rs[24].status_code == 400 and rs[25].status_code == 404
    assert stats.json() == {"served": 27}
    assert res.nodes["respond"].failures == 0 and res.output("http", "server").closed


def record_example(app, tmp_path):
    w = load("example-e-record")
    w.settings.setdefault("files", {})["base_directory"] = str(tmp_path)
    res = app.run_sync(w, retain_all=True)
    assert res.status == "completed" and res.mode == "deterministic", res.reason
    return res


def expected_signal():
    return [math.sin(math.pi * t) + 0.3 * math.sin(5 * math.pi * t) for t in (i * 0.25 for i in range(41))]


def test_e_record_then_reproducible_analysis(app, tmp_path):
    rec = record_example(app, tmp_path)
    info = rec.output("recorder", "info")
    assert info["records"] == 82 and info["channels"]["signal"]["records"] == 41
    assert (tmp_path / "recordings" / "example-sensor").is_dir()
    runs = []
    for _ in range(2):
        w = load("example-e-analysis")
        w.settings.setdefault("files", {})["base_directory"] = str(tmp_path)
        res = app.run_sync(w, retain_all=True)
        assert res.status == "completed" and res.mode == "deterministic", res.reason
        runs.append(res)
    a, b = runs
    sig = expected_signal()
    assert a.output("average", "result") == pytest.approx(sum(sig[-8:]) / 8)
    assert a.output("average", "result") == b.output("average", "result")
    assert a.output("crossings", "count") == b.output("crossings", "count") == 5
    assert a.displays["hist"] == b.displays["hist"]


def test_f_interactive_controls_reach_the_running_workflow(app):
    w = load("example-f-interactive")
    w.node("clock").parameters["rate"] = 100.0
    assert [i["node"] for i in w.ui["dashboard"]["items"]] == ["frequency", "amplitude", "enabled", "plot",
                                                               "gauge", "lamp", "clock"]

    async def scenario(run):
        await until(lambda: ex(run, "output") >= 5)
        y = out(run, "output", "value")
        assert -1.0 <= y <= 1.0
        run.send_event("enabled", "set", False)
        await until(lambda: out(run, "enabled", "value") is False)
        n = ex(run, "output")
        await until(lambda: ex(run, "output") >= n + 3)
        off = out(run, "output", "value")
        run.send_event("enabled", "set", True)
        run.send_event("amplitude", "set", 2.0)
        run.send_event("frequency", "set", 0.1)
        await until(lambda: out(run, "scaled", "result") is not None and out(run, "amplitude", "value") == 2.0)
        n = ex(run, "output")
        await until(lambda: ex(run, "output") >= n + 3)
        return off, out(run, "output", "value"), out(run, "sine", "result")
    res, (off, y, s) = live(app, w, scenario)
    assert off == 0.0
    assert y == pytest.approx(2.0 * s, abs=0.2)
    assert res.nodes["output"].failures == 0


def test_g_completion_driven_simulation_is_deterministic(app, tmp_path):
    record_example(app, tmp_path)
    results = []
    for _ in range(2):
        w = load("example-g-historical-simulation")
        w.settings.setdefault("files", {})["base_directory"] = str(tmp_path)
        res = app.run_sync(w, retain_all=True)
        assert res.status == "completed" and res.mode == "deterministic", res.reason
        results.append(res)
    a, b = results
    sig = expected_signal()
    assert a.nodes["integral"].executions == 41
    assert a.output("integral", "total") == pytest.approx(sum(v * 0.25 for v in sig))
    assert a.output("integral", "total") == b.output("integral", "total")
    info = a.output("recorder", "info")
    assert info["records"] == 82 and info["status"] == "complete"
    assert (tmp_path / "recordings" / "example-simulation").is_dir()
