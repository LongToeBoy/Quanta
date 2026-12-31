"""HTTP + WebSocket API for the web UI. The backend is authoritative: the UI asks it to validate
connections and workflows, and every run is driven here. Binds to localhost by default."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from quanta import __version__
from quanta.app import Quanta
from quanta.engine import Run, RunFinished, WorkflowInvalid
from quanta.graph.io import WorkflowFormatError, load_workflow, save_workflow, workflow_from_dict
from quanta.graph.validate import check_connection

log = logging.getLogger("quanta.server")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,99}$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
RUN_OPTIONS = {"targets", "until", "mode", "fail_fast", "allow_side_effects", "max_activations", "trace",
               "stats_interval", "validate_values", "inspect"}
MAX_RUNS_KEPT = 20


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=repr)


class ConnectionCheck(BaseModel):
    source_type: str
    source_port: str
    target_type: str
    target_port: str


class RunRequest(BaseModel):
    workflow: dict
    options: dict = Field(default_factory=dict)


class EventRequest(BaseModel):
    node: str
    port: str = "@exec"
    payload: Any = None


class ParameterRequest(BaseModel):
    node: str
    name: str
    value: Any


class _Hub:
    """Fans engine events out to WebSocket clients through bounded per-client queues."""

    def __init__(self, maxsize: int = 2000) -> None:
        self.clients: set[asyncio.Queue] = set()
        self.maxsize = maxsize
        self.dropped = 0

    def publish(self, event: dict) -> None:
        msg = _dumps(event)
        for q in list(self.clients):
            if q.full():  # a slow client loses its oldest messages, never blocks the engine
                try:
                    q.get_nowait()
                    self.dropped += 1
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(msg)


class _RunRecord:
    def __init__(self, run: Run, task: asyncio.Task | None = None) -> None:
        self.run, self.task = run, task
        self.result: dict | None = None

    def summary(self) -> dict:
        base = {"run_id": self.run.id, "workflow": self.run.workflow.id, "mode": self.run.mode,
                "status": self.result["status"] if self.result else "running"}
        if self.result:
            base.update(self.result)
        else:
            base["nodes"] = self.run.snapshot()["nodes"]
        return base


def _origin_ok(origin: str | None) -> bool:
    if not origin:
        return True  # non-browser clients
    host = urlparse(origin).hostname or ""
    return host in LOCAL_HOSTS


def create_app(quanta: Quanta, workflows_dir: Path, static_dir: Path | None = None) -> FastAPI:
    workflows_dir = Path(workflows_dir)
    app = FastAPI(title="QUANTA", version=__version__)
    hub = _Hub()
    quanta.engine.listeners.append(hub.publish)
    runs: OrderedDict[str, _RunRecord] = OrderedDict()

    @app.middleware("http")
    async def local_origin_only(request: Request, call_next):
        # Blocks cross-site requests from other web pages (the API has no authentication).
        if request.method not in ("GET", "HEAD", "OPTIONS") and not _origin_ok(request.headers.get("origin")):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        return await call_next(request)

    def wf_path(name: str) -> Path:
        if not NAME_RE.match(name):
            raise HTTPException(400, "invalid workflow name")
        return workflows_dir / f"{name}.json"

    def parse(data: dict):
        try:
            return workflow_from_dict(data)
        except (WorkflowFormatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/nodes")
    def nodes():
        return quanta.nodes.describe_all()

    @app.get("/api/types")
    def types():
        return quanta.types.describe_all()

    @app.get("/api/extensions")
    def extensions():
        return [r.to_dict() for r in quanta.extensions.records.values()]

    @app.get("/api/workflows")
    def list_workflows():
        out = []
        for p in sorted(workflows_dir.glob("*.json")):
            try:
                w = load_workflow(p)
                out.append({"name": p.stem, "id": w.id, "title": w.name, "description": w.description})
            except Exception as exc:  # list broken files too, so the user can see them
                out.append({"name": p.stem, "error": str(exc)})
        return out

    @app.get("/api/workflows/{name}")
    def get_workflow(name: str):
        p = wf_path(name)
        if not p.exists():
            raise HTTPException(404, "workflow not found")
        try:
            w = load_workflow(p)
        except WorkflowFormatError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"workflow": w.model_dump(mode="json"), "validation": quanta.validate(w).to_dict()}

    @app.put("/api/workflows/{name}")
    def put_workflow(name: str, body: dict):
        p = wf_path(name)
        w = parse(body)
        quanta.stamp_requirements(w)
        workflows_dir.mkdir(parents=True, exist_ok=True)
        save_workflow(w, p)
        return {"saved": p.name, "validation": quanta.validate(w).to_dict()}

    @app.post("/api/validate")
    def validate(body: dict):
        return quanta.validate(parse(body)).to_dict()

    @app.post("/api/check-connection")
    def check(body: ConnectionCheck):
        reason = check_connection(body.source_type, body.source_port, body.target_type, body.target_port,
                                  quanta.nodes, quanta.types)
        return {"ok": reason is None, "reason": reason}

    async def drive(rec: _RunRecord) -> None:
        try:
            res = await rec.run.execute()
            rec.result = {"status": res.status, "reason": res.reason, "duration": res.duration,
                          "activations": res.activations,
                          "nodes": {k: v.to_dict() for k, v in res.nodes.items()}}
        except Exception as exc:
            log.exception("run %s crashed", rec.run.id)
            rec.result = {"status": "failed", "reason": f"engine error: {exc!r}"}
        finally:
            await rec.run.close()

    @app.post("/api/runs")
    async def start_run(body: RunRequest):
        w = parse(body.workflow)
        unknown = set(body.options) - RUN_OPTIONS
        if unknown:
            raise HTTPException(400, f"unknown run options: {sorted(unknown)}")
        try:
            run = quanta.prepare(w, **body.options)
        except WorkflowInvalid as exc:
            return JSONResponse({"detail": str(exc), "validation": exc.report.to_dict()}, status_code=422)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from None
        rec = _RunRecord(run)
        runs[run.id] = rec
        while len(runs) > MAX_RUNS_KEPT:
            old_id, old = next(iter(runs.items()))
            if old.result is None:
                break
            runs.pop(old_id)
        rec.task = asyncio.create_task(drive(rec))
        return {"run_id": run.id, "mode": run.mode}

    def get_rec(run_id: str) -> _RunRecord:
        rec = runs.get(run_id)
        if rec is None:
            raise HTTPException(404, "run not found")
        return rec

    @app.get("/api/runs")
    def list_runs():
        return [{"run_id": r.run.id, "workflow": r.run.workflow.id,
                 "status": r.result["status"] if r.result else "running"} for r in runs.values()]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        return get_rec(run_id).summary()

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str):
        get_rec(run_id).run.cancel()
        return {"ok": True}

    @app.post("/api/runs/{run_id}/event")
    def send_event(run_id: str, body: EventRequest):
        try:
            get_rec(run_id).run.send_event(body.node, body.port, body.payload)
        except KeyError as exc:
            raise HTTPException(400, str(exc)) from None
        except RunFinished as exc:
            raise HTTPException(409, str(exc)) from None
        return {"ok": True}

    @app.post("/api/runs/{run_id}/parameter")
    def set_parameter(run_id: str, body: ParameterRequest):
        try:
            get_rec(run_id).run.set_parameter(body.node, body.name, body.value)
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None
        return {"ok": True}

    @app.websocket("/api/ws")
    async def ws(socket: WebSocket):
        if not _origin_ok(socket.headers.get("origin")):
            await socket.close(code=1008)
            return
        await socket.accept()
        q: asyncio.Queue = asyncio.Queue(maxsize=hub.maxsize)
        hub.clients.add(q)
        try:
            await socket.send_text(_dumps({"type": "hello", "version": __version__}))
            while True:
                await socket.send_text(await q.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.clients.discard(q)

    if static_dir is not None and (Path(static_dir) / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=Path(static_dir) / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str):
            return FileResponse(Path(static_dir) / "index.html")

    return app
