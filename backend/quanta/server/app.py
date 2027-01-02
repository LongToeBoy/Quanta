"""HTTP + WebSocket API for the web UI. The backend is authoritative: the UI asks it to validate
connections and workflows, and every run is driven here. Binds to localhost by default."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from quanta import __version__
from quanta.app import Quanta
from quanta.engine import Run, RunFinished, UntrustedCode, WorkflowInvalid
from quanta.extensions.service import ApprovalRequired, ExtensionServiceError
from quanta.extensions.sources import looks_like_git
from quanta.graph.io import WorkflowFormatError, load_workflow, save_workflow, workflow_from_dict
from quanta.graph.interface import apply_interface
from quanta.graph.subgraph import (SubgraphError, apply_subgraph_interface, convert_to_subgraph, expand_subgraph,
                                   flatten)
from quanta.graph.validate import check_connection, compatible_nodes
from quanta.sdk.interface import InterfaceError, parse_interface

log = logging.getLogger("quanta.server")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,99}$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
RUN_OPTIONS = {"targets", "until", "mode", "fail_fast", "allow_side_effects", "max_activations", "trace",
               "stats_interval", "validate_values", "inspect"}
MAX_RUNS_KEPT = 20


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=repr)


class CompatibleRequest(BaseModel):
    type: str  # node type of the port being dragged
    port: str
    side: Literal["out", "in"]  # 'out': the dragged port is an output (candidates get inputs); 'in': the reverse
    interface: list | None = None


class ConnectionCheck(BaseModel):
    source_type: str
    source_port: str
    target_type: str
    target_port: str
    source_interface: list | None = None  # instance interfaces of dynamic nodes
    target_interface: list | None = None


class InterfaceRequest(BaseModel):
    workflow: dict
    node: str
    interface: list
    on_conflict: str = "reject"
    container: str | None = None


class TemplateRequest(BaseModel):
    interface: list | None = None


class TrustRequest(BaseModel):
    workflow: dict
    nodes: list[str] | None = None


class RunRequest(BaseModel):
    workflow: dict
    options: dict = Field(default_factory=dict)


class EventRequest(BaseModel):
    node: str
    port: str = "@exec"
    payload: Any = None


class AutoRunRequest(BaseModel):
    node: str
    enabled: bool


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


class SourceRequest(BaseModel):
    kind: str = ""
    location: str
    ref: str = ""
    subdir: str = ""
    editable: bool = False


class InstallRequest(BaseModel):
    token: str
    approve: bool = False


class DepsRequest(BaseModel):
    approve: bool = False


class PackagesRequest(BaseModel):
    names: list[str]
    approve: bool = False


class ConvertRequest(BaseModel):
    workflow: dict
    nodes: list[str]
    name: str = "Subgraph"
    container: str | None = None


class ExpandRequest(BaseModel):
    workflow: dict
    node: str
    container: str | None = None


class SubgraphInterfaceRequest(BaseModel):
    workflow: dict
    subgraph: str
    interface: list[dict]
    on_conflict: str = "reject"


class SaveCompositeRequest(BaseModel):
    workflow: dict
    subgraph: str
    id: str | None = None
    version: str | None = None
    overwrite: bool = False


class InstantiateRequest(BaseModel):
    workflow: dict
    version: str | None = None
    container: str | None = None
    position: list[float] | None = None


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
            w = workflow_from_dict(data)
        except (WorkflowFormatError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from None
        quanta.nodes.normalize(w)
        return w

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.post("/api/restart")
    def restart():
        """Ask the hosting process (``quanta serve``) to shut down and start again, so updated code is picked up."""
        hook = getattr(app.state, "restart", None)
        if hook is None:
            raise HTTPException(409, "this server was not started with 'quanta serve', so it cannot restart itself")
        hook()
        return {"ok": True}

    @app.get("/api/nodes")
    def nodes():
        return quanta.nodes.describe_all()

    @app.get("/api/types")
    def types():
        return quanta.types.describe_all()

    # ----- extension management -----
    svc = quanta.manager
    loop_state: dict = {}

    def bind_loop() -> None:
        """Route installer-thread events and registry changes through the event loop thread."""
        if loop_state:
            return
        loop, ident = asyncio.get_running_loop(), threading.get_ident()
        loop_state.update(loop=loop, ident=ident)

        def emit(event: dict) -> None:
            if threading.get_ident() == ident:
                hub.publish(event)
            else:
                loop.call_soon_threadsafe(hub.publish, event)

        async def _call(fn):
            return fn()

        def call_in_main(fn):
            if threading.get_ident() == ident:
                return fn()
            return asyncio.run_coroutine_threadsafe(_call(fn), loop).result()

        svc.emit, svc.call_in_main = emit, call_in_main

    def svc_error(exc: ExtensionServiceError) -> HTTPException:
        code = 403 if isinstance(exc, ApprovalRequired) else 409 if exc.detail else 400
        return HTTPException(code, {"message": str(exc), "detail": exc.detail})

    @app.get("/api/extensions")
    async def extensions():
        bind_loop()
        return await asyncio.to_thread(svc.inventory)

    @app.post("/api/extensions/plan")
    async def plan_extension(body: SourceRequest):
        bind_loop()
        src = body.model_dump()
        if not src["kind"]:
            src["kind"] = "git" if looks_like_git(body.location) else "local"
        try:
            return await asyncio.to_thread(svc.plan, src)
        except ExtensionServiceError as exc:
            raise svc_error(exc) from None

    @app.delete("/api/extensions/plan/{token}")
    async def discard_plan(token: str):
        svc.discard_plan(token)
        return {"ok": True}

    @app.post("/api/extensions/install")
    async def install_extension(body: InstallRequest):
        bind_loop()
        try:
            job = svc.install(body.token, approve=body.approve)
        except ExtensionServiceError as exc:
            raise svc_error(exc) from None
        return job.to_dict()

    @app.get("/api/extensions/jobs/{job_id}")
    async def get_job(job_id: str):
        try:
            return svc.get_job(job_id).to_dict()
        except ExtensionServiceError as exc:
            raise HTTPException(404, str(exc)) from None

    @app.get("/api/extensions/lock")
    async def extension_lock():
        return await asyncio.to_thread(svc.freeze)

    @app.post("/api/extensions/retry")
    async def retry_extensions():
        bind_loop()
        try:
            return {"loaded": svc.retry()}
        except ExtensionServiceError as exc:
            raise svc_error(exc) from None

    @app.post("/api/extensions/{ext_id}/install-deps")
    async def install_extension_deps(ext_id: str, body: DepsRequest):
        """Install the missing Python packages the extension's manifest declares (background job)."""
        bind_loop()
        try:
            job = await asyncio.to_thread(svc.install_dependencies, ext_id, body.approve)
        except ExtensionServiceError as exc:
            raise svc_error(exc) from None
        return job.to_dict()

    @app.post("/api/extensions/{ext_id}/{action}")
    async def extension_action(ext_id: str, action: str, cascade: bool = False):
        bind_loop()
        try:
            if action == "enable":
                return svc.enable(ext_id)
            if action == "disable":
                return svc.disable(ext_id, cascade=cascade)
            if action == "uninstall":
                return svc.uninstall(ext_id)
        except ExtensionServiceError as exc:
            raise svc_error(exc) from None
        raise HTTPException(404, f"unknown action '{action}'")

    @app.get("/api/packages/removable")
    async def removable_packages():
        return await asyncio.to_thread(svc.removable_packages)

    @app.post("/api/packages/remove")
    async def remove_packages(body: PackagesRequest):
        try:
            return await asyncio.to_thread(svc.remove_packages, body.names, body.approve)
        except ExtensionServiceError as exc:
            raise svc_error(exc) from None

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
        quanta.nodes.normalize(w)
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
                                  quanta.nodes, quanta.types, body.source_interface, body.target_interface)
        return {"ok": reason is None, "reason": reason}

    @app.post("/api/compatible-nodes")
    def compatible(body: CompatibleRequest):
        return {"nodes": compatible_nodes(body.type, body.port, body.side, quanta.nodes, quanta.types, body.interface)}

    @app.post("/api/interface")
    def edit_interface(body: InterfaceRequest):
        w = parse(body.workflow)
        if any(r.result is None and r.run.workflow.id == w.id for r in runs.values()):
            raise HTTPException(409, "stop the running workflow before changing node interfaces")
        try:
            change = apply_interface(w, body.node, body.interface, quanta.nodes, quanta.types, body.on_conflict,
                                     container=body.container)
        except (InterfaceError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None
        return change.to_dict()

    @app.post("/api/nodes/{type_id}/template")
    def node_template(type_id: str, body: TemplateRequest):
        cls = quanta.nodes.get(type_id)
        if cls is None:
            raise HTTPException(404, f"unknown node type '{type_id}'")
        raw = body.interface
        if raw is None:
            from quanta.sdk.interface import default_interface
            raw = default_interface(cls)
        ports, errs = parse_interface(raw, cls.dynamic_interface or None, lambda t: t in quanta.types)
        if errs:
            raise HTTPException(400, "; ".join(errs))
        return {"parameters": cls.template(ports)}

    @app.post("/api/trust/check")
    def trust_check(body: dict):
        w = parse(body)
        ids = set(quanta.untrusted_code(w))
        return {"untrusted": [{"id": n.id, "type": n.type, "title": n.title, "parameters": n.parameters,
                               "interface": n.interface} for n in flatten(w).workflow.nodes if n.id in ids]}

    @app.post("/api/trust")
    def trust(body: TrustRequest):
        return {"trusted": quanta.trust(parse(body.workflow), body.nodes)}

    def running(w) -> bool:
        return any(r.result is None and r.run.workflow.id == w.id for r in runs.values())

    @app.post("/api/subgraphs/convert")
    def convert(body: ConvertRequest):
        w = parse(body.workflow)
        try:
            nw, def_id, inst_id = convert_to_subgraph(w, body.nodes, quanta.nodes, name=body.name,
                                                      container=body.container)
        except SubgraphError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"workflow": nw.to_dict(), "subgraph": def_id, "node": inst_id}

    @app.post("/api/subgraphs/expand")
    def expand(body: ExpandRequest):
        try:
            nw = expand_subgraph(parse(body.workflow), body.node, container=body.container)
        except SubgraphError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"workflow": nw.to_dict()}

    @app.post("/api/subgraphs/interface")
    def subgraph_interface(body: SubgraphInterfaceRequest):
        w = parse(body.workflow)
        if running(w):
            raise HTTPException(409, "stop the running workflow before changing subgraph interfaces")
        try:
            change = apply_subgraph_interface(w, body.subgraph, body.interface, quanta.nodes, quanta.types,
                                              body.on_conflict)
        except (SubgraphError, InterfaceError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None
        return change.to_dict()

    @app.get("/api/composites")
    def composites():
        return quanta.composites.list()

    @app.post("/api/composites")
    def save_composite(body: SaveCompositeRequest):
        w = parse(body.workflow)
        quanta.stamp_requirements(w)
        try:
            return quanta.composites.save(w, body.subgraph, composite_id=body.id, version=body.version,
                                          overwrite=body.overwrite)
        except FileExistsError as exc:
            raise HTTPException(409, str(exc)) from None
        except SubgraphError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.delete("/api/composites/{cid}/{version}")
    def delete_composite(cid: str, version: str):
        try:
            if not quanta.composites.delete(cid, version):
                raise HTTPException(404, "composite not found")
        except SubgraphError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"deleted": f"{cid}@{version}"}

    @app.post("/api/composites/{cid}/instantiate")
    def instantiate(cid: str, body: InstantiateRequest):
        w = parse(body.workflow)
        pos = tuple(body.position[:2]) if body.position and len(body.position) >= 2 else (0.0, 0.0)
        try:
            nw, key, nid = quanta.composites.instantiate(w, cid, body.version, container=body.container,
                                                         position=pos)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from None
        except SubgraphError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"workflow": nw.to_dict(), "subgraph": key, "node": nid}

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
        except UntrustedCode as exc:
            return JSONResponse({"detail": str(exc), "untrusted": exc.nodes}, status_code=403)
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

    @app.post("/api/runs/{run_id}/auto_run")
    def set_auto_run(run_id: str, body: AutoRunRequest):
        try:
            get_rec(run_id).run.set_auto_run(body.node, body.enabled)
        except KeyError as exc:
            raise HTTPException(400, str(exc)) from None
        except RunFinished as exc:
            raise HTTPException(409, str(exc)) from None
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
