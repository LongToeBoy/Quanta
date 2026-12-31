"""Finite (tick-based) execution engine. Independent of any UI."""
from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
import traceback as tb
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable

from quanta.graph.model import Workflow
from quanta.graph.validate import ValidationReport, validate_workflow
from quanta.registry.nodes import NodeRegistry
from quanta.runtime.clock import Clock, WallClock
from quanta.runtime.context import ExecutionContext
from quanta.runtime.secrets import SecretStore
from quanta.sdk.node import Node, NodeError
from quanta.types.registry import TypeRegistry

log = logging.getLogger("quanta.engine")


class NodeState(str, Enum):
    IDLE = "idle"
    WAITING = "waiting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DISABLED = "disabled"


class WorkflowInvalid(Exception):
    def __init__(self, report: ValidationReport, message: str | None = None) -> None:
        self.report = report
        msg = message or "; ".join(f"[{i.code}] {i.message}" for i in report.errors())
        super().__init__(f"workflow is not executable: {msg}")


@dataclass
class NodeStats:
    state: str = NodeState.IDLE.value
    executions: int = 0
    total_duration: float = 0.0
    last_duration: float | None = None
    last_started: float | None = None
    last_finished: float | None = None
    error: str | None = None
    traceback: str | None = None
    reason: str | None = None
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RunOptions:
    ticks: int = 1
    targets: list[str] | None = None
    fail_fast: bool = False
    allow_side_effects: bool = True
    validate_values: bool = True
    inspect: bool = True
    retain_all: bool = False
    max_concurrency: int = 8
    clock: Clock | None = None


@dataclass
class RunResult:
    run_id: str
    status: str  # completed | failed | cancelled
    ticks_completed: int
    duration: float
    nodes: dict[str, NodeStats]
    outputs: dict[str, dict[str, Any]]

    def output(self, node: str, port: str) -> Any:
        return self.outputs[node][port]

    @property
    def failed_nodes(self) -> list[str]:
        return [k for k, s in self.nodes.items() if s.state == NodeState.FAILED.value]


Listener = Callable[[dict], None]


class Engine:
    def __init__(self, nodes: NodeRegistry, types: TypeRegistry, secrets: SecretStore | None = None,
                 listeners: list[Listener] | None = None) -> None:
        self.nodes, self.types = nodes, types
        self.secrets = secrets or SecretStore()
        self.listeners: list[Listener] = list(listeners or [])

    def prepare(self, workflow: Workflow, **options: Any) -> "Run":
        return Run(self, workflow, RunOptions(**options))

    async def run(self, workflow: Workflow, **options: Any) -> RunResult:
        run = self.prepare(workflow, **options)
        try:
            return await run.execute()
        finally:
            await run.close()

    def run_sync(self, workflow: Workflow, **options: Any) -> RunResult:
        return asyncio.run(self.run(workflow, **options))


_OK, _FAILED, _CANCELLED, _DISABLED = "ok", "failed", "cancelled", "disabled"


class Run:
    def __init__(self, engine: Engine, workflow: Workflow, options: RunOptions) -> None:
        self.engine, self.workflow, self.options = engine, workflow, options
        self.id = uuid.uuid4().hex[:12]
        self.clock = options.clock or WallClock()
        report = validate_workflow(workflow, engine.nodes, engine.types)
        if not report.ok:
            raise WorkflowInvalid(report)
        self.report = report

        by_id = {n.id: n for n in workflow.nodes}
        if options.targets:
            unknown = [t for t in options.targets if t not in by_id]
            if unknown:
                raise ValueError(f"unknown target nodes: {unknown}")
            active, frontier = set(options.targets), list(options.targets)
            while frontier:
                nid = frontier.pop()
                for c in workflow.connections:
                    if c.target.node == nid and c.source.node not in active:
                        active.add(c.source.node)
                        frontier.append(c.source.node)
        else:
            active = set(by_id)
        self.active = [n.id for n in workflow.nodes if n.id in active]
        self.classes: dict[str, type[Node]] = {nid: engine.nodes.get(by_id[nid].type) for nid in self.active}  # type: ignore[misc]
        self.config = {nid: by_id[nid] for nid in self.active}

        if not options.allow_side_effects:
            se = [nid for nid in self.active if self.classes[nid].side_effects and not self.config[nid].disabled]
            if se:
                raise WorkflowInvalid(report, f"side effects are not allowed in this run; nodes with side effects: {se}")

        self.incoming = {nid: [] for nid in self.active}
        self.consumers: dict[tuple[str, str], int] = {}
        has_out: set[str] = set()
        for c in workflow.connections:
            if c.source.node in active and c.target.node in active:
                self.incoming[c.target.node].append(c)
                key = (c.source.node, c.source.port)
                self.consumers[key] = self.consumers.get(key, 0) + 1
                has_out.add(c.source.node)
        if options.retain_all:
            self.retain = set(self.active)
        elif options.targets:
            self.retain = set(options.targets)
        else:
            self.retain = {nid for nid in self.active if nid not in has_out}

        self.instances: dict[str, Node] = {}
        for nid in self.active:
            self.instances[nid] = self.classes[nid](self.config[nid].parameters, instance_id=nid)
        self.contexts = {nid: ExecutionContext(run_id=self.id, node_id=nid, clock=self.clock,
                                               secrets=engine.secrets, emit=self._emit,
                                               is_cancelled=lambda: self._cancelled,
                                               settings=workflow.settings) for nid in self.active}
        self.stats = {nid: NodeStats() for nid in self.active}
        for nid in self.active:
            if self.config[nid].disabled:
                self.stats[nid].state = NodeState.DISABLED.value
        self._setup_done: set[str] = set()
        self._setup_started: set[str] = set()
        self._setup_locks: dict[str, asyncio.Lock] = {}
        self._had_failure = False
        self._cancelled = False
        self._cancel_reason: str | None = None
        self._tasks: list[asyncio.Task] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._ticks_done = 0
        self._last_outputs: dict[str, dict[str, Any]] = {}
        self._closed = False

    # ----- events -----
    def _emit(self, event: dict) -> None:
        event = {"run_id": self.id, "time": time.time(), **event}
        if self._loop is not None and threading.get_ident() != self._loop_thread:
            self._loop.call_soon_threadsafe(self._dispatch, event)
        else:
            self._dispatch(event)

    def _dispatch(self, event: dict) -> None:
        for listener in self.engine.listeners:
            try:
                listener(event)
            except Exception:
                log.exception("event listener failed")

    def _set_state(self, nid: str, state: NodeState, **extra: Any) -> None:
        self.stats[nid].state = state.value
        self._emit({"type": "node_state", "node": nid, "state": state.value, **extra})

    # ----- control -----
    def cancel(self, reason: str = "cancelled by user") -> None:
        if self._cancelled:
            return
        self._cancelled, self._cancel_reason = True, reason
        for nid, st in self.stats.items():
            if st.state == NodeState.RUNNING.value:
                try:
                    self.instances[nid].cancel()
                except Exception:
                    log.exception("cancel hook of %s failed", nid)
        for t in self._tasks:
            t.cancel()

    def set_parameter(self, node_id: str, name: str, value: Any) -> None:
        self.instances[node_id].set_parameter(name, value)

    def reset(self) -> None:
        for inst in self.instances.values():
            inst.reset()
        self._ticks_done = 0

    async def _call(self, inst: Node, method: str, *args: Any) -> Any:
        fn = getattr(inst, method)
        if inspect.iscoroutinefunction(fn):
            return await fn(*args)
        if method in ("process", "emit") and type(inst).run_in_thread:
            res = await asyncio.to_thread(fn, *args)
        else:
            res = fn(*args)
        if inspect.isawaitable(res):
            res = await res
        return res

    async def _ensure_setup(self, nid: str) -> None:
        if nid in self._setup_done:
            return
        lock = self._setup_locks.setdefault(nid, asyncio.Lock())
        async with lock:  # emit and process phases of one node must not both run setup
            if nid in self._setup_done:
                return
            inst, ctx = self.instances[nid], self.contexts[nid]
            self._setup_started.add(nid)
            await self._call(inst, "setup", ctx)
            self._setup_done.add(nid)
            if type(inst).stateful:
                inst.reset()

    def _check_outputs(self, nid: str, result: Any) -> dict[str, Any]:
        if result is None:
            return {}
        if not isinstance(result, Mapping):
            raise NodeError(f"process() must return a dict of outputs, got {type(result).__name__}")
        declared = self.classes[nid].outputs
        out = {}
        for k, v in result.items():
            if k not in declared:
                raise NodeError(f"returned undeclared output '{k}'")
            if self.options.validate_values and not self.engine.types.validate_value(declared[k].type, v):
                raise NodeError(f"output '{k}' produced {type(v).__name__}, which is not a valid '{declared[k].type}'")
            out[k] = v
        return out

    def _record(self, nid: str, kind: str, port_types: dict, values: dict) -> None:
        types = self.engine.types
        rec = {}
        for port, value in values.items():
            t = port_types[port].type
            info = types.inspect(t, value)
            if self.options.inspect:
                info["preview"] = types.preview(t, value)
            rec[port] = info
        setattr(self.stats[nid], kind, rec)

    # ----- execution -----
    async def execute(self, ticks: int | None = None) -> RunResult:
        if self._closed:
            raise RuntimeError("run is closed")
        self._loop, self._loop_thread = asyncio.get_running_loop(), threading.get_ident()
        n_ticks = self.options.ticks if ticks is None else ticks
        start = time.perf_counter()
        self._emit({"type": "run_started", "workflow": self.workflow.id, "ticks": n_ticks, "nodes": self.active})
        failed = False
        for _ in range(n_ticks):
            if self._cancelled:
                break
            tick = self._ticks_done
            failed = await self._tick(tick)
            if self._cancelled:
                break
            self._ticks_done += 1
            self._emit({"type": "tick_finished", "tick": tick, "failed": failed})
            if failed:
                break
        status = "failed" if self._had_failure else "cancelled" if self._cancelled else "completed"
        duration = time.perf_counter() - start
        self._emit({"type": "run_finished", "status": status, "duration": duration, "ticks": self._ticks_done})
        return RunResult(self.id, status, self._ticks_done, duration, self.stats, self._last_outputs)

    async def _tick(self, tick: int) -> bool:
        self.clock.on_tick(tick)
        self._last_outputs.clear()  # results always describe the most recent tick only
        values: dict[tuple[str, str], Any] = {}
        refs = dict(self.consumers)
        done: dict[str, asyncio.Event] = {}
        status: dict[str, str] = {}
        sem = asyncio.Semaphore(max(1, self.options.max_concurrency))
        any_failed = False

        def src_key(nid: str) -> str:
            return f"{nid}#emit" if self.classes[nid].state_boundary else nid

        for nid in self.active:
            done[nid] = asyncio.Event()
            if self.classes[nid].state_boundary:
                done[f"{nid}#emit"] = asyncio.Event()
        for ctx in self.contexts.values():
            ctx.tick = tick

        def fail(nid: str, exc: BaseException) -> None:
            nonlocal any_failed
            any_failed = True
            self._had_failure = True
            self._last_outputs.pop(nid, None)
            st = self.stats[nid]
            st.error = str(exc) or type(exc).__name__
            st.traceback = "".join(tb.format_exception(exc))
            status[nid] = _FAILED
            self._set_state(nid, NodeState.FAILED, error=st.error)
            if self.options.fail_fast:
                self.cancel(f"fail_fast: node '{nid}' failed")

        def store(nid: str, outputs: dict) -> None:
            for port, v in outputs.items():
                key = (nid, port)
                if refs.get(key, 0) > 0 or nid in self.retain:
                    values[key] = v
            if nid in self.retain:
                self._last_outputs[nid] = dict(outputs)

        async def emit_phase(nid: str) -> None:
            key = f"{nid}#emit"
            try:
                if self.config[nid].disabled:
                    status[key] = _DISABLED
                    return
                await self._ensure_setup(nid)
                async with sem:
                    outputs = self._check_outputs(nid, await self._call(self.instances[nid], "emit", self.contexts[nid]))
                self._record(nid, "outputs", self.classes[nid].outputs, outputs)
                store(nid, outputs)
                status[key] = _OK
            except asyncio.CancelledError:
                status[key] = _CANCELLED
            except Exception as exc:
                status[key] = _FAILED
                fail(nid, exc)
            finally:
                done[key].set()

        async def process_phase(nid: str) -> None:
            cls, st = self.classes[nid], self.stats[nid]
            started = False
            try:
                if self.config[nid].disabled:
                    status[nid] = _DISABLED
                    return
                st.reason = None
                if cls.state_boundary:
                    # two-phase contract: absorb only after this node's own emit has finished
                    await done[f"{nid}#emit"].wait()
                    emit_status = status.get(f"{nid}#emit")
                    if emit_status == _FAILED:
                        status[nid] = _FAILED  # fail() already set state and error
                        return
                    if emit_status != _OK:
                        raise asyncio.CancelledError
                self._set_state(nid, NodeState.WAITING)
                for c in self.incoming[nid]:
                    await done[src_key(c.source.node)].wait()
                inputs: dict[str, Any] = {}
                for c in self.incoming[nid]:
                    port = cls.inputs[c.target.port]
                    s = status.get(src_key(c.source.node))
                    key = (c.source.node, c.source.port)
                    if s == _OK and key in values:
                        inputs[c.target.port] = values[key]
                    elif port.optional:
                        continue
                    elif s == _OK:
                        raise NodeError(f"input '{c.target.port}': upstream '{c.source.node}' produced no "
                                        f"value on '{c.source.port}'")
                    else:
                        what = {"failed": "failed", "disabled": "is disabled"}.get(s or "", "was cancelled")
                        status[nid] = _CANCELLED
                        st.reason = f"upstream '{c.source.node}' {what}"
                        self._set_state(nid, NodeState.CANCELLED, reason=st.reason)
                        return
                if self.options.validate_values:
                    for name, v in inputs.items():
                        t = cls.inputs[name].type
                        if not self.engine.types.validate_value(t, v):
                            raise NodeError(f"input '{name}' received {type(v).__name__}, not a valid '{t}'")
                self._record(nid, "inputs", cls.inputs, inputs)
                await self._ensure_setup(nid)
                async with sem:
                    started = True
                    st.error = st.traceback = None
                    self._set_state(nid, NodeState.RUNNING)
                    st.last_started = time.time()
                    t0 = time.perf_counter()
                    result = await self._call(self.instances[nid], "process", inputs, self.contexts[nid])
                    dt = time.perf_counter() - t0
                st.executions += 1
                st.last_duration, st.total_duration = dt, st.total_duration + dt
                st.last_finished = time.time()
                outputs = self._check_outputs(nid, result)
                if not cls.state_boundary:
                    self._record(nid, "outputs", cls.outputs, outputs)
                    store(nid, outputs)
                status[nid] = _OK
                self._set_state(nid, NodeState.COMPLETED, duration=dt)
            except asyncio.CancelledError:
                if started and not self._cancelled:  # Run.cancel() already notified running nodes
                    try:
                        self.instances[nid].cancel()
                    except Exception:
                        log.exception("cancel hook of %s failed", nid)
                status[nid] = _CANCELLED
                st.reason = self._cancel_reason or "cancelled"
                self._set_state(nid, NodeState.CANCELLED, reason=st.reason)
            except Exception as exc:
                fail(nid, exc)
            finally:
                for c in self.incoming[nid]:
                    key = (c.source.node, c.source.port)
                    refs[key] = refs.get(key, 1) - 1
                    if refs[key] <= 0 and c.source.node not in self.retain:
                        values.pop(key, None)
                done[nid].set()

        self._tasks = []
        for nid in self.active:
            if self.classes[nid].state_boundary:
                self._tasks.append(asyncio.ensure_future(emit_phase(nid)))
        for nid in self.active:
            self._tasks.append(asyncio.ensure_future(process_phase(nid)))
        if self._cancelled:
            for t in self._tasks:
                t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        for nid in self.active:  # tasks cancelled before they ever started
            if nid not in status:
                self.stats[nid].reason = self._cancel_reason or "cancelled"
                self._set_state(nid, NodeState.CANCELLED, reason=self.stats[nid].reason)
        return any_failed

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for nid in [n for n in self.active if n in self._setup_started]:
            try:
                await self._call(self.instances[nid], "teardown", self.contexts[nid])
            except Exception:
                log.exception("teardown of %s failed", nid)
        self._setup_done.clear()
