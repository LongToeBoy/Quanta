"""Event-driven execution engine (see docs/TIMING.md). Independent of any UI.

Two modes share one set of contracts:
* deterministic: discrete-event merge of virtual sources + delta cycles (reproducible order);
* realtime: activations commit as they complete.
"""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import contextvars
import functools
import threading
import time
import traceback as tb
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from quanta.graph.model import Workflow
from quanta.graph.subgraph import flatten
from quanta.graph.validate import ValidationReport, port_kind, resolve_mode, validate_workflow
from quanta.registry.nodes import NodeRegistry
from quanta.runtime.context import ActivationContext, SourceContext, Stream, StreamContext
from quanta.runtime.secrets import SecretStore
from quanta.runtime.trust import TrustStore
from quanta.sdk.node import Node, NodeError
from quanta.sdk.resources import ResourceScope
from quanta.types.registry import TypeRegistry
from quanta.types.codec import ValueCodec
from quanta.types.values import Event, Meta

log = logging.getLogger("quanta.engine")
THREAD_GRACE = 3.0  # seconds a cancelled run waits for node threads before force-closing resources


class DependencyError(NodeError):
    """A request to run a node (automatic or explicit) found required inputs missing with nothing upstream scheduled
    to produce them."""


class NodeState(str, Enum):
    IDLE = "idle"
    WAITING = "waiting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DISABLED = "disabled"


class RunFinished(RuntimeError):
    """Raised by Run.send_event() after the run has ended."""


class WorkflowInvalid(Exception):
    def __init__(self, report: ValidationReport, message: str | None = None) -> None:
        self.report = report
        msg = message or "; ".join(f"[{i.code}] {i.message}" for i in report.errors())
        super().__init__(f"workflow is not executable: {msg}")


class UntrustedCode(PermissionError):
    """The workflow contains code-executing nodes whose content has not been trusted."""

    def __init__(self, nodes: list[str]) -> None:
        self.nodes = nodes
        super().__init__(f"workflow contains untrusted code in nodes {nodes}; review the code and trust it "
                         "before running (QUANTA does not sandbox code)")


@dataclass
class NodeStats:
    state: str = NodeState.IDLE.value
    executions: int = 0
    failures: int = 0
    total_duration: float = 0.0
    last_duration: float | None = None
    last_started: float | None = None
    last_finished: float | None = None
    latency: float | None = None
    rate: float | None = None
    queue_depth: int = 0
    queue_max: int = 0
    dropped: int = 0
    not_ready: int = 0
    superseded: int = 0
    domain_crossings: int = 0
    counters: dict = field(default_factory=dict)
    error: str | None = None
    traceback: str | None = None
    reason: str | None = None
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    _finishes: deque = field(default_factory=lambda: deque(maxlen=20), repr=False)

    def to_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in dataclasses.fields(self) if not f.name.startswith("_")}
        d["counters"] = dict(self.counters)
        return d

    def finished(self) -> None:
        self.last_finished = time.time()
        self._finishes.append(self.last_finished)
        if len(self._finishes) > 1:
            span = self._finishes[-1] - self._finishes[0]
            self.rate = (len(self._finishes) - 1) / span if span > 0 else None


@dataclass
class RunOptions:
    targets: list[str] | None = None
    until: str = "quiescent"  # or "cancelled"
    mode: str | None = None  # override settings.timing.mode
    fail_fast: bool = False
    allow_side_effects: bool = True
    validate_values: bool = True
    inspect: bool = True
    retain_all: bool = False
    max_concurrency: int = 8
    max_activations: int | None = None
    trace: bool = False
    stats_interval: float = 0.25
    # Upper bound for rate-limited displays (ctx.show(..., rate=hz)); see docs/VISUALIZATION.md.
    display_max_rate: float = 60.0
    trust_code: bool = False  # run code-executing nodes even if their content is not trusted


@dataclass
class RunResult:
    run_id: str
    status: str  # completed | failed | cancelled
    mode: str
    duration: float
    activations: int
    nodes: dict[str, NodeStats]
    outputs: dict[str, dict[str, Any]]
    trace: list[tuple] = field(default_factory=list)
    reason: str | None = None
    # Latest ctx.show() per node ({"kind", "data"}), also when no observer was connected.
    displays: dict[str, dict] = field(default_factory=dict)

    def output(self, node: str, port: str) -> Any:
        return self.outputs[node][port]

    @property
    def failed_nodes(self) -> list[str]:
        return [k for k, s in self.nodes.items() if s.state == NodeState.FAILED.value]


Listener = Callable[[dict], None]


class Engine:
    def __init__(self, nodes: NodeRegistry, types: TypeRegistry, secrets: SecretStore | None = None,
                 listeners: list[Listener] | None = None, trust: TrustStore | None = None) -> None:
        self.nodes, self.types = nodes, types
        self.secrets = secrets or SecretStore()
        self.trust = trust or TrustStore()
        self.listeners: list[Listener] = list(listeners or [])

    def prepare(self, workflow: Workflow, **options: Any) -> "Run":
        self.nodes.normalize(workflow)  # aliased (renamed) node types -> current ids
        return Run(self, workflow, RunOptions(**options))

    async def run(self, workflow: Workflow, **options: Any) -> RunResult:
        run = self.prepare(workflow, **options)
        try:
            return await run.execute()
        finally:
            await run.close()

    def run_sync(self, workflow: Workflow, **options: Any) -> RunResult:
        return asyncio.run(self.run(workflow, **options))


@dataclass
class Activation:
    node: str
    cause: str  # exec | event | data | start
    event: Event | None
    inputs: dict
    metas: dict
    time: float | None
    domain: str | None
    tick: int | None
    cause_seq: int | None
    order: int
    created: float = field(default_factory=time.time)
    # Streams opened by this activation start once its results are committed and delivered
    # (realtime only). gate_state: None while it runs, then True (start) or False (never start).
    gates: list = field(default_factory=list)
    gate_state: bool | None = None
    lineage: dict = field(default_factory=dict)  # producer node -> activation id its inputs derive from


class _Slot:
    __slots__ = ("value", "meta", "waiting", "lineage")

    def __init__(self, value: Any, meta: Meta, waiting: set[str] | None, lineage: dict | None = None) -> None:
        self.value, self.meta, self.waiting = value, meta, waiting
        self.lineage = lineage or {}


class _NodeRT:
    def __init__(self, nid: str, cls: type[Node], inst: Node, cfg, order: int) -> None:
        self.id, self.cls, self.inst, self.cfg, self.order = nid, cls, inst, cfg, order
        self.disabled = cfg.disabled
        # Autonomous-execution switch (None in old files = on). It decides whether the node starts on its own (a start
        # with no inputs, and the request to run that Run arms). Off does not stop reactive execution: new upstream
        # data, @exec and other events still run the node.
        self.auto_on = cfg.auto_run is not False
        self.once_done = False
        self.inflight = 0  # activations created and not yet finished: the node is scheduled
        self.streams = 0  # live stream tasks, which keep publishing after their activation ended
        self.armed = False  # an autonomous request is open and waits for its inputs
        self.deferred: deque = deque()  # an explicit request (cause, event) waiting for its inputs
        t = cfg.timing or {}
        self.data_in: dict[str, tuple[str, str]] = {}
        self.exec_connected = False
        self.publish_connected = False
        self.auto_override = t.get("auto")
        self.auto = "never"
        self.waiting = False  # a source inside SourceContext.wait_for(): no proposal expected
        self.busy = t.get("busy", "queue")
        self.queue_size = int(t.get("queue_size", 16))
        self.max_parallel = int(t.get("max_parallel", 1)) if self.busy == "parallel" else 1
        self.consumed: dict[str, int] = {}
        self.pending: deque[Activation] = deque()
        self.running = 0
        self.held: tuple | None = None
        self.cycle_items: list[tuple] = []
        self.space = asyncio.Event()
        self.stats = NodeStats()
        self.emit_count = 0


class Run:
    """One execution of a workflow. Single use: ``await run.execute()`` then ``await run.close()``."""

    def __init__(self, engine: Engine, workflow: Workflow, options: RunOptions) -> None:
        self.engine, self.workflow, self.options = engine, workflow, options
        self.id = uuid.uuid4().hex[:12]
        report = validate_workflow(workflow, engine.nodes, engine.types)
        if not report.ok:
            raise WorkflowInvalid(report)
        self.report = report
        # Subgraphs are inlined: the run only ever sees ordinary nodes (ids '<instance>/<inner>').
        flat = flatten(workflow)
        self.source_workflow, self.composites = workflow, flat.composites
        self.workflow = workflow = flat.workflow
        by_id = {n.id: n for n in workflow.nodes}
        if options.targets:
            targets: list[str] = []
            unknown = []
            for t in options.targets:
                if t in by_id:
                    targets.append(t)
                elif t in self.composites:
                    targets.extend(self.composites[t])
                else:
                    unknown.append(t)
            if unknown:
                raise ValueError(f"unknown target nodes: {unknown}")
            options = dataclasses.replace(options, targets=targets)
            self.options = options
            active, frontier = set(targets), list(targets)
            while frontier:
                nid = frontier.pop()
                for c in workflow.connections:
                    if c.target.node == nid and c.source.node not in active:
                        active.add(c.source.node)
                        frontier.append(c.source.node)
        else:
            active = set(by_id)
        self.active = [n.id for n in workflow.nodes if n.id in active]
        if not options.trust_code:
            untrusted = [i.id for i in engine.trust.untrusted(workflow, engine.nodes) if i.id in active]
            if untrusted:
                raise UntrustedCode(untrusted)
        if options.mode in (None, "auto"):
            wf = workflow if options.mode is None else workflow.model_copy(
                update={"settings": {**workflow.settings, "timing": {"mode": "auto"}}})
            self.mode = resolve_mode(wf, engine.nodes, self.active)
        else:
            self.mode = options.mode
        if self.mode not in ("deterministic", "realtime"):
            raise ValueError(f"unknown mode '{self.mode}'")
        self.rt: dict[str, _NodeRT] = {}
        from quanta.graph.generics import resolve_classes
        resolved_classes = resolve_classes(workflow, engine.nodes, engine.types).classes
        for order, nid in enumerate(self.active):
            cfg = by_id[nid]
            cls = resolved_classes.get(nid)
            assert cls is not None
            if self.mode == "deterministic" and cls.needs_realtime() and not cfg.disabled:
                raise WorkflowInvalid(report, f"'{nid}' needs realtime mode and cannot run in deterministic mode")
            self.rt[nid] = _NodeRT(nid, cls, cls(cfg.parameters, instance_id=nid), cfg, order)
        if not options.allow_side_effects:
            se = [nid for nid, r in self.rt.items() if r.cls.side_effects and not r.disabled]
            if se:
                raise WorkflowInvalid(report, f"side effects are not allowed in this run; nodes with side effects: {se}")

        self.data_out: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.event_out: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.upstream: dict[str, set[str]] = {nid: set() for nid in self.rt}
        has_out: set[str] = set()
        for c in workflow.connections:
            s, t = c.source.node, c.target.node
            if s not in self.rt or t not in self.rt:
                continue
            tr = self.rt[t]
            self.upstream[t].add(s)
            has_out.add(s)
            if port_kind(tr.cls, c.target.port, "in") == "data":
                tr.data_in[c.target.port] = (s, c.source.port)
                self.data_out.setdefault((s, c.source.port), []).append((t, c.target.port))
            else:
                self.event_out.setdefault((s, c.source.port), []).append((t, c.target.port))
                if c.target.port == "@exec":
                    tr.exec_connected = True
                elif c.target.port == "@publish":
                    tr.publish_connected = True
        for r in self.rt.values():
            r.auto = self._resolve_auto(r)
        if options.retain_all:
            self.retain = set(self.rt)
        elif options.targets:
            self.retain = set(options.targets)
        else:
            self.retain = {nid for nid in self.rt if nid not in has_out}
        # A slot may be released early only when no consumer can ever re-read it: every consumer is
        # all_new, the port is one of its trigger ports, and it has no event inputs.
        self.releasable: set[tuple[str, str]] = set()
        for key, consumers in self.data_out.items():
            if (key[0] not in self.retain and not self._is_constant_root(key[0])
                    and all(self._never_rereads(self.rt[n], p) for n, p in consumers)):
                self.releasable.add(key)

        self.slots: dict[tuple[str, str], _Slot] = {}
        self._open_req: set[str] = set()  # nodes with an armed or deferred request
        self._dep_errors: list[tuple] = []
        self._src_done: set[str] = set()
        self._cyclic = self._data_cycle_nodes()
        self.outputs: dict[str, dict[str, Any]] = {}
        self.trace: list[tuple] = []
        self._seq = 0
        self._act_order = 0
        self._activations = 0
        self._now: float | None = None
        self._cancelled = False
        self._cancel_reason: str | None = None
        self._failfast = False
        self._internal_error: BaseException | None = None
        self._tasks: set[asyncio.Task] = set()
        self._threads: set[asyncio.Future] = set()
        self._finished = False
        self._src_tasks: dict[str, asyncio.Task] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._wake: asyncio.Event | None = None
        self._sem: asyncio.Semaphore | None = None
        self._main_task: asyncio.Task | None = None
        self._setup_ctx: dict[str, ActivationContext] = {}
        # Live resources owned by nodes of this run; closed in close() after teardown.
        self.resources = ResourceScope()
        self.codec = ValueCodec(engine.types)  # ctx.codec: registered serializers, no pickle
        self._stats_dirty: set[str] = set()
        # ctx.show(..., rate=hz): node -> [last emit (monotonic), pending (kind, data) | None, timer]
        self._display_slots: dict[str, list] = {}
        self.displays: dict[str, dict] = {}
        self._executed = False
        self._closed = False
        # deterministic mode
        self._det_events: list[tuple] = []
        self._det_dirty: set[str] = set()
        self._det_start: list[Activation] = []  # start activations of nodes switched on mid-run (deterministic mode)
        self._carry: dict[str, list[Activation]] = {}
        self._proposals: dict[str, tuple] = {}
        self._src_finished: dict[str, BaseException | None] = {}
        self._external: list[tuple] = []
        for r in self.rt.values():
            if r.disabled:
                r.stats.state = NodeState.DISABLED.value

    def _is_constant_root(self, nid: str) -> bool:
        """A node nothing feeds and that is not a source publishes once; its value stays available to later runs of
        its consumers."""
        return not self.upstream.get(nid) and not self.rt[nid].cls.is_source()

    def _data_cycle_nodes(self) -> set[str]:
        adj: dict[str, set[str]] = {}
        for (src, _), targets in self.data_out.items():
            adj.setdefault(src, set()).update(t for t, _ in targets)
        cyc = set()
        for start in adj:
            seen, stack = set(), list(adj.get(start, ()))
            while stack:
                n = stack.pop()
                if n == start:
                    cyc.add(start)
                    break
                if n not in seen:
                    seen.add(n)
                    stack.extend(adj.get(n, ()))
        return cyc

    def _never_rereads(self, r: _NodeRT, port: str) -> bool:
        return (r.auto == "all_new" and not r.cls.event_inputs and not r.publish_connected
                and port in self._trigger_ports(r))

    def _resolve_auto(self, r: _NodeRT) -> str:
        if r.cls.is_source() or r.exec_connected:
            return "never"
        if r.auto_override:
            return r.auto_override
        if r.cls.auto:
            return r.cls.auto
        if r.cls.event_inputs:
            return "never"
        return "all_new" if r.data_in else "once"

    # ----- observer events -----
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

    # ----- displays -----
    @property
    def observed(self) -> bool:
        """Whether any observer (a UI, the CLI) receives events of this run."""
        return bool(self.engine.listeners)

    def _show(self, node_id: str, kind: str, data: Any, rate: float | None) -> None:
        """ctx.show(): emit now, or with ``rate`` coalesce to the latest display per node and emit
        at most ``rate`` times per second. ``data`` may be a callable, evaluated only when emitted."""
        if self._loop is not None and threading.get_ident() != self._loop_thread:
            if not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._show, node_id, kind, data, rate)
            return
        if not rate or rate <= 0 or self._loop is None or self._finished:
            self._emit_display(node_id, kind, data)
            return
        slot = self._display_slots.setdefault(node_id, [float("-inf"), None, None])
        if slot[1] is not None:
            r = self.rt.get(node_id)
            if r is not None:
                r.stats.counters["display_coalesced"] = r.stats.counters.get("display_coalesced", 0) + 1
        slot[1] = (kind, data)
        if slot[2] is not None:
            return  # a flush is already scheduled; it takes the newest display
        if not self.observed:
            return  # headless: keep only the latest; evaluated once at the end of the run
        wait = slot[0] + 1.0 / min(rate, self.options.display_max_rate) - time.monotonic()
        if wait <= 0:
            self._flush_display(node_id)
        else:
            slot[2] = self._loop.call_later(wait, self._flush_display, node_id)

    def _flush_display(self, node_id: str) -> None:
        slot = self._display_slots.get(node_id)
        if slot is None:
            return
        slot[2] = None
        pending, slot[1] = slot[1], None
        if pending is not None:
            slot[0] = time.monotonic()
            self._emit_display(node_id, *pending)

    def _flush_displays(self) -> None:
        for nid, slot in self._display_slots.items():
            if slot[2] is not None:
                slot[2].cancel()
            self._flush_display(nid)

    def _emit_display(self, node_id: str, kind: str, data: Any) -> None:
        if callable(data):
            try:
                data = data()
            except Exception as exc:
                log.exception("display of node %s failed", node_id)
                kind, data = "error", {"text": f"display failed: {exc!r}"}
        self.displays[node_id] = {"kind": kind, "data": data}
        self._emit({"type": "node_display", "node": node_id, "kind": kind, "data": data})

    def _set_state(self, r: _NodeRT, state: NodeState, **extra: Any) -> None:
        if r.stats.state != state.value or extra:
            r.stats.state = state.value
            self._emit({"type": "node_state", "node": r.id, "state": state.value, **extra})
        self._stats_dirty.add(r.id)

    def _on_loop(self, fn: Callable, *args: Any) -> bool:
        if self._finished or (self._loop is not None and self._loop.is_closed()):
            return False
        if self._loop is not None and threading.get_ident() != self._loop_thread:
            try:
                self._loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:  # the loop closed between the check and the call
                return False
        else:
            fn(*args)
        return True

    # ----- control (thread-safe) -----
    def cancel(self, reason: str = "cancelled by user") -> None:
        self._on_loop(self._cancel, reason)

    def _cancel(self, reason: str) -> None:
        if self._cancelled:
            return
        self._cancelled, self._cancel_reason = True, reason
        for r in self.rt.values():
            # Streaming nodes may have background work even when their state is COMPLETED.
            if r.running or r.stats.state == NodeState.RUNNING.value or r.cls.streaming:
                try:
                    r.inst.cancel()
                except Exception:
                    log.exception("cancel hook of %s failed", r.id)
            r.space.set()
        for res in self.resources.items:  # unblock node threads waiting on a handle
            try:
                res.interrupt()
            except Exception:
                log.exception("interrupting %r failed", res)
        for t in list(self._tasks):
            t.cancel()
        if self._main_task is not None:
            self._main_task.cancel()
        if self._wake is not None:
            self._wake.set()

    def set_parameter(self, node_id: str, name: str, value: Any) -> None:
        self.rt[node_id].inst.set_parameter(name, value)

    def set_auto_run(self, node_id: str, enabled: bool) -> None:
        """Switch a node's automatic scheduling on or off during the run. Thread-safe. Turning it on makes the node's autonomous request (a
        start it has not had, or a run on data it has not consumed); nothing runs twice, because readiness is judged on
        the data already consumed. Off never blocks reaction to fresh upstream data or explicit events."""
        if node_id not in self.rt:
            raise KeyError(f"unknown node '{node_id}'")
        if not self._on_loop(self._set_auto_run, node_id, bool(enabled)):
            raise RunFinished(f"run {self.id} has finished")

    def _set_auto_run(self, node_id: str, enabled: bool) -> None:
        r = self.rt[node_id]
        if r.auto_on == enabled or self._cancelled:
            return
        r.auto_on = enabled
        self._emit({"type": "node_auto", "node": node_id, "auto_run": enabled})
        if not enabled:
            r.armed = False  # an autonomous request no longer stands; an explicit one (deferred) does
            return
        if r.disabled:
            return
        self._arm(r)
        if self.mode == "deterministic" or self._loop is None:
            if r.auto == "once" and not r.once_done:
                r.once_done = True
                a = self._make_activation(r, "start", None)
                if a:
                    self._det_start.append(a)
            else:
                self._det_dirty.add(node_id)
            if self._wake is not None:
                self._wake.set()
            return
        if r.auto == "once" and not r.once_done:
            r.once_done = True
            a = self._make_activation(r, "start", None)
            acts = [a] if a else []
        else:
            acts = self._react_rt([node_id], [])
        for a in acts:
            self._spawn(self._admit_rt(a))
        self._spawn(self._sweep_rt())

    def send_event(self, node_id: str, port: str = "@exec", payload: Any = None) -> None:
        """Deliver an event from outside the run (UI button, API call). Thread-safe."""
        r = self.rt.get(node_id)
        if r is None:
            raise KeyError(f"unknown node '{node_id}'")
        if port not in ("@exec", "@publish") and port not in r.cls.event_inputs:
            raise KeyError(f"'{node_id}' has no event input '{port}'")
        if not self._on_loop(self._send_event, node_id, port, payload):
            raise RunFinished(f"run {self.id} has finished")

    def _send_event(self, node_id: str, port: str, payload: Any) -> None:
        if self._cancelled:
            return
        if self.mode == "deterministic" or self._loop is None:
            self._external.append((node_id, port, payload))
            if self._wake is not None:
                self._wake.set()
        else:
            self._spawn(self._deliver_external_rt(node_id, port, payload))

    def _external_event(self, node_id: str, port: str, payload: Any) -> Event:
        seq = self._next_seq()
        t = time.time() if self.mode == "realtime" else self._virtual_now()
        if self.options.trace:
            self.trace.append(("event", seq, "external", port, t, None))
        return Event(name="external", payload=payload, time=t, seq=seq, domain="external", source="external",
                     port=port)

    def snapshot(self) -> dict:
        return {"run_id": self.id, "mode": self.mode, "activations": self._activations,
                "nodes": {nid: r.stats.to_dict() for nid, r in self.rt.items()}}

    # ----- helpers -----
    def _virtual_now(self) -> float:
        return 0.0 if self._now is None else self._now

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None and self._internal_error is None:
            self._internal_error = task.exception()
            log.error("internal engine error", exc_info=task.exception())
            self._cancel(f"internal engine error: {task.exception()!r}")
        if self._wake is not None:
            self._wake.set()

    def _ctx_kw(self, r: _NodeRT) -> dict:
        return {"run_id": self.id, "node_id": r.id, "secrets": self.engine.secrets, "emit_event": self._emit,
                "is_cancelled": lambda: self._cancelled, "counters": r.stats.counters,
                "settings": self.workflow.settings, "resources": self.resources, "codec": self.codec,
                "show": self._show, "observed": lambda: self.observed}

    async def _call(self, inst: Node, method: str, *args: Any) -> Any:
        fn = getattr(inst, method)
        if inspect.iscoroutinefunction(fn):
            return await fn(*args)
        if method == "process" and type(inst).run_in_thread:
            # Cancelling a task cannot stop a thread. Keep the future so execute() waits for it
            # before finalizing and before teardown runs.
            fut = asyncio.get_running_loop().run_in_executor(None, functools.partial(
                contextvars.copy_context().run, fn, *args))
            self._threads.add(fut)
            fut.add_done_callback(self._threads.discard)
            res = await asyncio.shield(fut)
        else:
            res = fn(*args)
        if inspect.isawaitable(res):
            res = await res
        return res

    def _trigger_ports(self, r: _NodeRT) -> list[str]:
        req = [p for p in r.data_in if not r.cls.inputs[p].optional]
        return req or list(r.data_in)

    def _ready(self, r: _NodeRT) -> bool:
        """Reactive readiness under the node's data policy. It does not depend on the autonomous-execution switch:
        a node runs when new upstream data completes its inputs, whether or not it is switched on."""
        if r.disabled or r.auto not in ("all_new", "any_new"):
            return False
        def new(p: str) -> bool:
            s = self.slots.get(r.data_in[p])
            return s is not None and r.consumed.get(p) != s.meta.seq
        if r.auto == "all_new":
            ports = self._trigger_ports(r)
            if not any(new(p) for p in ports):
                return False  # nothing fresh: never re-run on values that are merely still present
            got: list[tuple[str, dict]] = []
            for p in ports:
                slot = self.slots.get(r.data_in[p])
                if slot is None:
                    return False
                # A stale input is acceptable only when its producer cannot deliver another value (a constant).
                if not new(p) and r.id not in self._cyclic and not self._pure_constant(r.data_in[p][0]):
                    return False
                got.append((r.data_in[p][0], slot.lineage))
            # Inputs of a diamond must derive from the same upstream run: an ancestor of one input (not its direct
            # producer) may not appear in another input at a different version.
            for i, (pi, li) in enumerate(got if r.id not in self._cyclic else ()):
                for j, (_, lj) in enumerate(got):
                    if i != j and any(k != pi and k in lj and lj[k] != v for k, v in li.items()):
                        return False
            return True
        required_ok = all(r.data_in[p] in self.slots for p in r.data_in if not r.cls.inputs[p].optional)
        return required_ok and any(new(p) for p in r.data_in)

    def _make_activation(self, r: _NodeRT, cause: str, ev: Event | None) -> Activation | None:
        """Create an activation, latching (references to) the current input values."""
        inputs, metas = {}, {}
        for port, key in r.data_in.items():
            s = self.slots.get(key)
            if s is not None:
                inputs[port], metas[port] = s.value, s.meta
        missing = [p for p, spec in r.cls.inputs.items() if not spec.optional and p not in inputs]
        if missing:
            r.stats.not_ready += 1
            self._stats_dirty.add(r.id)
            if cause != "data":
                self._blocked(r, cause, ev, missing)
            return None
        lineage: dict = {}
        for key in r.data_in.values():
            s = self.slots.get(key)
            if s is not None:
                lineage.update(s.lineage)
        for port, key in r.data_in.items():
            s = self.slots.get(key)
            if s is None:
                continue
            r.consumed[port] = s.meta.seq
            if s.waiting is not None:
                s.waiting.discard(r.id)
                if not s.waiting:
                    del self.slots[key]  # every consumer has latched it; the activation keeps its reference
        if ev is not None:
            t, domain, tick, cseq = ev.time, ev.domain, ev.tick, ev.seq
        elif metas:
            keys = {(m.domain, m.tick) for m in metas.values()}
            times = [m.time for m in metas.values() if m.time is not None]
            t = max(times) if times else None
            cseq = max(m.seq for m in metas.values())
            if len(keys) == 1:
                domain, tick = next(iter(keys))
            else:
                domain = tick = None
                if any(d is not None for d, _ in keys):
                    r.stats.domain_crossings += 1
        else:
            t, domain, tick, cseq = self._now, None, None, None
        self._activations += 1
        self._act_order += 1
        if self.options.max_activations is not None and self._activations > self.options.max_activations:
            self._cancel(f"max_activations ({self.options.max_activations}) reached")
            return None
        if self.options.trace:
            self.trace.append(("activate", r.id, cause, cseq))
        r.inflight += 1
        r.armed = False  # the request it made is now being served
        if not r.deferred:
            self._open_req.discard(r.id)
        return Activation(r.id, cause, ev, inputs, metas, t, domain, tick, cseq, self._act_order, lineage=lineage)

    # ----- requests that cannot run yet -----
    def _missing_inputs(self, r: _NodeRT) -> list[str]:
        return [p for p, spec in r.cls.inputs.items()
                if not spec.optional and (p not in r.data_in or r.data_in[p] not in self.slots)]

    def _may_produce(self, nid: str, seen: set[str] | None = None) -> bool:
        """Can this node still publish data: is it running or scheduled, a source still alive, a start it has not had, or
        does something upstream of it still have a chance to drive it? Idle nodes that nothing will trigger cannot."""
        seen = set() if seen is None else seen
        if nid in seen:
            return False
        seen.add(nid)
        r = self.rt[nid]
        if r.disabled:
            return False
        if r.inflight or r.running or r.pending or r.streams:
            return True
        if r.cls.is_source():
            return nid not in self._src_done
        if r.auto == "once" and r.auto_on and not r.once_done:
            return True
        return any(self._may_produce(u, seen) for u in self.upstream.get(nid, ()))

    def _blocked(self, r: _NodeRT, cause: str, ev: Event | None, missing: list[str]) -> None:
        """A request to run (start or explicit event) found required inputs missing. Wait for them when an upstream
        producer is scheduled; otherwise it is a dependency error."""
        if any(self._may_produce(r.data_in[p][0]) for p in missing if p in r.data_in):
            if r.deferred:
                r.stats.dropped += 1  # one request waits at most; a newer one replaces it
            r.deferred.clear()
            r.deferred.append((cause, ev))
            self._open_req.add(r.id)
        else:
            self._dep_errors.append((r, missing, cause))

    def _pure_constant(self, nid: str) -> bool:
        """A value that never changes by itself: nothing upstream, not a source, no state. It may be reused as a stale input."""
        c = self.rt[nid].cls
        return self._is_constant_root(nid) and not c.stateful and c.deterministic

    def _settled_empty(self, r: _NodeRT, missing: list[str]) -> bool:
        """Every missing input's producer has already run (or, for a source, finished) and simply did not publish that
        port, for example the branch a Switch did not take. That is data that is not coming, not a broken dependency."""
        for p in missing:
            key = r.data_in.get(p)
            if key is None:
                return False
            u = self.rt[key[0]]
            if u.stats.state == NodeState.FAILED.value:
                return False
            if not (u.stats.executions or (u.cls.is_source() and u.id in self._src_done)):
                return False
        return True

    def _upstream_broken(self, nid: str, seen: set[str] | None = None) -> bool:
        """Is something upstream disabled or failed? That is already reported; it is not a fresh dependency error."""
        seen = set() if seen is None else seen
        for u in self.upstream.get(nid, ()):
            if u in seen:
                continue
            seen.add(u)
            ur = self.rt[u]
            if ur.disabled or ur.stats.state == NodeState.FAILED.value or self._upstream_broken(u, seen):
                return True
        return False

    def _dependency_failure(self, r: _NodeRT, missing: list[str], cause: str) -> list:
        if self._upstream_broken(r.id) or self._settled_empty(r, missing):
            r.armed = False
            r.deferred.clear()
            self._open_req.discard(r.id)
            return []
        what = {"exec": "an @exec request", "event": "an event", "start": "its start"}.get(cause, "automatic execution")
        parts = []
        for p in missing:
            src = r.data_in.get(p)
            parts.append(f"'{p}' (from {src[0]}.{src[1]})" if src else f"'{p}' (not connected)")
        srcs = sorted({r.data_in[p][0] for p in missing if p in r.data_in})
        msg = (f"cannot run '{r.id}' on {what}: missing required input{'s' if len(parts) > 1 else ''} "
               f"{', '.join(parts)}; nothing is scheduled or running upstream to produce "
               f"{'it' if len(parts) == 1 else 'them'}" + (f" (check {', '.join(srcs)})" if srcs else ""))
        r.armed = False
        r.deferred.clear()
        self._open_req.discard(r.id)
        return self._fail(r, None, DependencyError(msg))

    def _sweep(self) -> tuple[list[Activation], list]:
        """Settle requests that were waiting for inputs: run those whose inputs arrived, fail those whose producers
        are gone. Returns new activations and @error deliveries."""
        acts: list[Activation] = []
        deliveries: list = []
        errs, self._dep_errors = self._dep_errors, []
        for r, missing, cause in errs:
            if not r.disabled and not self._cancelled:
                deliveries += self._dependency_failure(r, missing, cause)
        for nid in sorted(self._open_req, key=lambda n: self.rt[n].order):
            r = self.rt[nid]
            if r.disabled or self._cancelled or (not r.armed and not r.deferred):
                r.armed = False
                r.deferred.clear()
                self._open_req.discard(nid)
                continue
            missing = self._missing_inputs(r)
            if not missing:
                r.armed = False
                while r.deferred:
                    cause, ev = r.deferred.popleft()
                    a = self._make_activation(r, cause, ev)
                    if a:
                        acts.append(a)
                self._open_req.discard(nid)
            elif not any(self._may_produce(r.data_in[p][0]) for p in missing if p in r.data_in):
                cause = r.deferred[0][0] if r.deferred else "auto"
                deliveries += self._dependency_failure(r, missing, cause)
        return acts, deliveries

    def _arm(self, r: _NodeRT) -> None:
        """Global Run (or switching a node on) makes an autonomous request for a node that runs on upstream data: it
        needs its inputs, and it must not wait for producers nothing will run."""
        if r.auto_on and not r.disabled and r.auto in ("all_new", "any_new") and r.data_in and not r.stats.executions \
                and not r.inflight and not r.consumed:
            r.armed = True
            self._open_req.add(r.id)

    def _check_outputs(self, r: _NodeRT, result: Any) -> dict[str, Any]:
        if result is None:
            return {}
        if not isinstance(result, Mapping):
            raise NodeError(f"must return a dict of outputs, got {type(result).__name__}")
        declared = r.cls.outputs
        for k, v in result.items():
            if k not in declared:
                raise NodeError(f"returned undeclared output '{k}'")
            if self.options.validate_values and not self.engine.types.validate_value(declared[k].type, v):
                raise NodeError(f"output '{k}' produced {type(v).__name__}, which is not a valid '{declared[k].type}'")
        return dict(result)

    def _check_fired(self, r: _NodeRT, fired: list) -> None:
        for port, _, _ in fired:
            if port not in r.cls.event_outputs:
                raise NodeError(f"fired undeclared event output '{port}'")

    def _record(self, r: _NodeRT, kind: str, port_types: dict, values: dict, metas: dict | None = None) -> None:
        if not self.options.inspect:
            return
        types = self.engine.types
        rec = {}
        for port, value in values.items():
            t = port_types[port].type
            info = types.inspect(t, value)
            info["preview"] = types.preview(t, value)
            if metas and port in metas:
                info["meta"] = metas[port].to_dict()
            rec[port] = info
        setattr(r.stats, kind, rec)

    async def _invoke(self, r: _NodeRT, act: Activation) -> tuple[dict, list]:
        ctx = ActivationContext(cause=act.cause, event=act.event, metas=act.metas, time=act.time,
                                domain=act.domain, tick=act.tick, cause_seq=act.cause_seq,
                                open_stream=(lambda fn, _r=r, _a=act: self._open_stream(_r, fn, _a))
                                if r.cls.streaming else None,
                                **self._ctx_kw(r))
        st = r.stats
        if r.waiting:  # an event for a waiting source: expect its next proposal (or another wait)
            r.waiting = False
        self._set_state(r, NodeState.RUNNING)
        st.last_started = time.time()
        self._record(r, "inputs", r.cls.inputs, act.inputs, act.metas)
        t0 = time.perf_counter()
        assert self._sem is not None
        async with self._sem:
            res = await self._call(r.inst, "process", act.inputs, ctx)
        st.last_duration = time.perf_counter() - t0
        st.total_duration += st.last_duration
        st.executions += 1
        outputs = self._check_outputs(r, res)
        self._check_fired(r, ctx.fired)
        self._record(r, "outputs", r.cls.outputs, outputs)
        return outputs, ctx.fired

    def _fail(self, r: _NodeRT, act: Activation | None, exc: BaseException) -> list:
        st = r.stats
        st.failures += 1
        st.error = str(exc) or type(exc).__name__
        st.traceback = "".join(tb.format_exception(type(exc), exc, exc.__traceback__))
        st.finished()
        self._set_state(r, NodeState.FAILED, error=st.error)
        base = (act.time, act.domain, act.tick) if act else (self._now, None, None)
        deliveries = self._make_events(r, "@error", st.error, *base)
        if self.options.fail_fast and not self._cancelled:
            self._failfast = True
            self._cancel(f"fail_fast: '{r.id}' failed")
        return deliveries

    def _make_events(self, r: _NodeRT, port: str, payload: Any, t: float | None, domain: str | None,
                     tick: int | None) -> list:
        seq = self._next_seq()
        if self.options.trace:
            self.trace.append(("event", seq, r.id, port, t, tick))
        ev = Event(name=port, payload=payload, time=(time.time() if self.mode == "realtime" else self._virtual_now()) if t is None else t, seq=seq, domain=domain,
                   tick=tick, source=r.id)
        return [(tn, tp, dataclasses.replace(ev, port=tp)) for tn, tp in self.event_out.get((r.id, port), [])]

    def _commit(self, r: _NodeRT, act: Activation | None, outputs: dict, fired: list, base: tuple,
                done: bool = True) -> tuple[list[str], list]:
        """Publish outputs (one step), then create the events. Data always precedes events."""
        t, domain, tick, cause = base
        dirty: list[str] = []
        lineage = dict(act.lineage) if act is not None else {}
        if r.id not in self._cyclic:
            lineage[r.id] = act.order if act is not None else r.emit_count
        for port in r.cls.outputs:
            if port not in outputs:
                continue
            value = outputs[port]
            seq = self._next_seq()
            key = (r.id, port)
            consumers = self.data_out.get(key, [])
            waiting = {n for n, _ in consumers if not self.rt[n].disabled} if key in self.releasable else None
            self.slots[key] = _Slot(value, Meta(seq, t, domain, tick, f"{r.id}.{port}", cause), waiting, lineage)
            if waiting is not None and not waiting:
                del self.slots[key]
            if r.id in self.retain:
                self.outputs.setdefault(r.id, {})[port] = value
            if self.options.trace:
                self.trace.append(("publish", seq, r.id, port, t, tick, repr(value)[:200]))
            for n, _ in consumers:
                if n not in dirty:
                    dirty.append(n)
        if outputs:
            self._emit({"type": "node_publish", "node": r.id, "ports": [p for p in r.cls.outputs if p in outputs],
                        "seq": self._seq, "time": t, "tick": tick, "domain": domain})
        deliveries: list = []
        for port, payload, ov in fired:
            deliveries += self._make_events(r, port, payload, t if ov.get("time") is None else ov["time"],
                                            ov.get("domain") or domain, tick if ov.get("tick") is None else ov["tick"])
        if done:
            deliveries += self._make_events(r, "@done", None, t, domain, tick)
        if act is not None:
            r.stats.latency = time.time() - act.created
        r.stats.finished()
        self._stats_dirty.add(r.id)
        return dirty, deliveries

    def _hold_or_commit(self, r: _NodeRT, act: Activation, outputs: dict, fired: list) -> tuple[list[str], list]:
        if r.publish_connected:
            if r.held is not None:
                r.stats.superseded += 1
            r.held = (act, outputs, fired)
            r.stats.finished()
            return [], []
        return self._commit(r, act, outputs, fired, (act.time, act.domain, act.tick, act.cause_seq))

    def _publish_held(self, r: _NodeRT, ev: Event) -> tuple[list[str], list]:
        if r.held is None:
            return [], []
        act, outputs, fired = r.held
        r.held = None
        return self._commit(r, act, outputs, fired, (act.time, act.domain, act.tick, act.cause_seq))

    # ===== realtime mode =====
    def _react_rt(self, dirty: list[str], deliveries: list) -> list[Activation]:
        """Create (and latch) the activations caused by one commit, synchronously."""
        acts: list[Activation] = []
        for nid in dirty:
            r = self.rt[nid]
            if self._ready(r):
                a = self._make_activation(r, "data", None)
                if a:
                    acts.append(a)
        for tn, tp, ev in deliveries:
            r = self.rt[tn]
            if r.disabled or self._cancelled:
                continue
            if tp == "@publish":
                acts += self._react_rt(*self._publish_held(r, ev))
                continue
            a = self._make_activation(r, "exec" if tp == "@exec" else "event", ev)
            if a:
                acts.append(a)
        return acts

    def _cap(self, r: _NodeRT) -> int:
        return r.max_parallel if r.busy == "parallel" else 1

    async def _admit_rt(self, act: Activation) -> None:
        r = self.rt[act.node]
        if self._cancelled:
            return
        if r.running < self._cap(r) and not r.pending:
            self._start_rt(r, act)
            return
        st = r.stats
        if r.busy == "drop":
            st.dropped += 1
            r.inflight -= 1
        elif r.busy == "latest":
            if r.pending:
                r.inflight -= len(r.pending)
                r.pending.clear()
                st.dropped += 1
            r.pending.append(act)
        else:  # queue / parallel: bounded FIFO with backpressure
            while len(r.pending) >= r.queue_size and not self._cancelled:
                r.space.clear()
                await r.space.wait()
            if self._cancelled:
                return
            if r.running < self._cap(r) and not r.pending:
                self._start_rt(r, act)
                return
            r.pending.append(act)
        st.queue_depth = len(r.pending)
        st.queue_max = max(st.queue_max, st.queue_depth)
        self._stats_dirty.add(r.id)

    def _start_rt(self, r: _NodeRT, act: Activation) -> None:
        r.running += 1
        self._spawn(self._run_act_rt(r, act))

    @staticmethod
    def _open_gates(act: Activation, start: bool) -> None:
        if act.gate_state is None:
            act.gate_state = start
        for g in act.gates:
            if not g.done():
                g.set_result(act.gate_state)

    async def _run_act_rt(self, r: _NodeRT, act: Activation) -> None:
        acts: list[Activation] = []
        ok = False
        try:
            try:
                outputs, fired = await self._invoke(r, act)
            except asyncio.CancelledError:
                self._set_state(r, NodeState.CANCELLED, reason=self._cancel_reason or "cancelled")
                raise
            except Exception as exc:
                acts = self._react_rt([], self._fail(r, act, exc))
            else:
                acts = self._react_rt(*self._hold_or_commit(r, act, outputs, fired))
                self._set_state(r, NodeState.RUNNING if r.pending or r.running > 1 else NodeState.COMPLETED)
                ok = True
        finally:
            if not ok:  # failed or cancelled: the streams it opened never start
                self._open_gates(act, False)
            r.running -= 1
            r.inflight -= 1
            while r.pending and r.running < self._cap(r) and not self._cancelled:
                self._start_rt(r, r.pending.popleft())
            r.stats.queue_depth = len(r.pending)
            r.space.set()
        try:
            for a in acts:
                await self._admit_rt(a)
        finally:
            # Only now: stream emissions must not overtake this activation's own results.
            self._open_gates(act, ok and not self._cancelled)
        await self._sweep_rt()

    async def _sweep_rt(self) -> None:
        """Settle waiting requests after a state change (realtime): run the ones whose inputs arrived, fail the ones
        whose producers are gone, and start whatever that triggers."""
        while not self._cancelled:
            acts, deliveries = self._sweep()
            acts += self._react_rt([], deliveries)
            if not acts and not deliveries:
                return
            for a in acts:
                await self._admit_rt(a)

    async def _deliver_external_rt(self, node_id: str, port: str, payload: Any) -> None:
        ev = self._external_event(node_id, port, payload)
        for a in self._react_rt([], [(node_id, port, ev)]):
            await self._admit_rt(a)
        await self._sweep_rt()

    async def _source_emit_rt(self, r: _NodeRT, outputs: dict, events: dict, t, tick, domain) -> None:
        if self._cancelled:
            raise asyncio.CancelledError()
        outputs = self._check_outputs(r, outputs)
        fired = [(p, v, {}) for p, v in events.items()]
        self._check_fired(r, fired)
        r.emit_count += 1
        r.stats.executions += 1
        self._record(r, "outputs", r.cls.outputs, outputs)
        dirty, deliveries = self._commit(r, None, outputs, fired, (t, domain or r.id, tick, None), done=False)
        for a in self._react_rt(dirty, deliveries):
            await self._admit_rt(a)
        await self._sweep_rt()

    async def _main_rt(self) -> None:
        self._start_sources()
        ext, self._external = self._external, []  # events sent before execute()
        for nid, port, payload in ext:
            self._spawn(self._deliver_external_rt(nid, port, payload))
        for r in self.rt.values():
            if r.auto == "once" and not r.disabled and r.auto_on and not r.once_done:
                r.once_done = True
                a = self._make_activation(r, "start", None)
                if a:
                    await self._admit_rt(a)
            else:
                self._arm(r)
        await self._sweep_rt()
        while not self._cancelled:
            if not self._tasks and self.options.until != "cancelled":
                return
            self._wake.clear()
            await self._wake.wait()

    # ===== sources (both modes) =====
    def _start_sources(self) -> None:
        for r in self.rt.values():
            if r.cls.is_source() and not r.disabled:
                self._src_tasks[r.id] = self._spawn(self._source_task(r))

    async def _source_task(self, r: _NodeRT) -> None:
        emit = (lambda *a: self._source_emit_det(r, *a)) if self.mode == "deterministic" else \
            (lambda *a: self._source_emit_rt(r, *a))
        waiting = (lambda w, _r=r: self._set_waiting(_r, w)) if self.mode == "deterministic" else None
        ctx = SourceContext(emit=emit, set_waiting=waiting, **self._ctx_kw(r))
        self._set_state(r, NodeState.RUNNING)
        r.stats.last_started = time.time()
        error: BaseException | None = None
        try:
            await r.inst.generate(ctx)
        except asyncio.CancelledError:
            self._set_state(r, NodeState.CANCELLED, reason=self._cancel_reason or "cancelled")
            raise
        except Exception as exc:
            error = exc
        if self.mode == "deterministic":
            self._src_finished[r.id] = error
            self._wake.set()
            return
        self._src_done.add(r.id)
        if error is not None:
            deliveries = self._fail(r, None, error)
        else:
            self._set_state(r, NodeState.COMPLETED)
            deliveries = self._make_events(r, "@done", None, self._now, r.id, None)
        for a in self._react_rt([], deliveries):
            await self._admit_rt(a)
        await self._sweep_rt()

    # ===== streams (streaming nodes, realtime mode) =====
    def _open_stream(self, r: _NodeRT, fn: Callable, act: Activation) -> Stream:
        handle = Stream()
        if self.mode != "realtime":
            raise NodeError("streams need realtime mode")

        def start() -> None:
            if self._cancelled or self._closed:
                return
            gate = self._loop.create_future()
            if act.gate_state is not None:  # opened after the activation finished (a callback)
                gate.set_result(act.gate_state)
            else:
                act.gates.append(gate)
            r.streams += 1
            handle._attach(self._spawn(self._stream_task(r, fn, gate)), self._loop)
        if not self._on_loop(start):
            raise NodeError(f"run {self.id} has finished")
        return handle

    async def _run_blocking(self, fn: Callable, *args: Any) -> Any:
        fut = asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args))
        self._threads.add(fut)
        fut.add_done_callback(self._threads.discard)
        return await fut

    async def _stream_task(self, r: _NodeRT, fn: Callable, gate: asyncio.Future) -> None:
        try:
            await self._stream_body(r, fn, gate)
        finally:
            r.streams -= 1
        await self._sweep_rt()

    async def _stream_body(self, r: _NodeRT, fn: Callable, gate: asyncio.Future) -> None:
        if not await gate:
            return
        ctx = StreamContext(emit=lambda *a: self._source_emit_rt(r, *a), run_blocking=self._run_blocking,
                            **self._ctx_kw(r))
        try:
            await fn(ctx)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._cancelled:
                return
            for a in self._react_rt([], self._fail(r, None, exc)):
                await self._admit_rt(a)

    # ===== deterministic mode =====
    def _set_waiting(self, r: _NodeRT, waiting: bool) -> None:
        """A source waits for an event (or stops waiting): while it waits, the merge does not
        hold the other sources back for its next proposal."""
        r.waiting = waiting
        self._wake.set()

    async def _source_emit_det(self, r: _NodeRT, outputs: dict, events: dict, t, tick, domain) -> None:
        if self._cancelled:
            raise asyncio.CancelledError()
        outputs = self._check_outputs(r, outputs)
        fired = [(p, v, {}) for p, v in events.items()]
        self._check_fired(r, fired)
        fut = asyncio.get_running_loop().create_future()
        r.emit_count += 1
        self._proposals[r.id] = (t, r.order, r.emit_count, outputs, fired, tick, domain, fut)
        self._wake.set()
        await fut

    def _det_absorb(self, dirty: list[str], deliveries: list) -> None:
        self._det_dirty.update(dirty)
        self._det_events.extend(deliveries)

    def _admit_det(self, r: _NodeRT, acts: list[Activation]) -> list[Activation]:
        """Apply the busy policy to one node's activations of a delta cycle (all arrive together)."""
        if not acts:
            return []
        st = r.stats
        rest: list[Activation] = []
        if r.busy == "drop":
            st.dropped += len(acts) - 1
            run = acts[:1]
        elif r.busy == "latest":
            st.dropped += max(0, len(acts) - 2)
            run = acts if len(acts) <= 2 else [acts[0], acts[-1]]
        elif r.busy == "parallel":
            run = acts
        else:
            limit = 1 + r.queue_size
            run, rest = acts[:limit], acts[limit:]
            if rest:
                self._carry[r.id] = rest  # backpressure: deferred to the next delta cycle, snapshot kept
        r.inflight -= len(acts) - len(run) - len(rest)  # dropped by the busy policy
        st.queue_depth = max(0, len(run) - 1)
        st.queue_max = max(st.queue_max, st.queue_depth)
        return run

    async def _run_node_det(self, r: _NodeRT, acts: list[Activation]) -> list[tuple]:
        out = []
        if r.busy == "parallel":
            sem = asyncio.Semaphore(r.max_parallel)
            async def one(a: Activation):
                async with sem:
                    try:
                        return (a, await self._invoke(r, a), None)
                    except Exception as exc:
                        if self.options.fail_fast:
                            self._fail(r, a, exc)
                            raise asyncio.CancelledError() from None
                        return (a, None, exc)
            return list(await asyncio.gather(*(one(a) for a in acts)))
        for a in acts:
            try:
                out.append((a, await self._invoke(r, a), None))
            except Exception as exc:
                if self.options.fail_fast:
                    self._fail(r, a, exc)  # stop now instead of at the end of the delta cycle
                    raise asyncio.CancelledError() from None
                out.append((a, None, exc))
        return out

    async def _settle(self, start: list[Activation] | None = None) -> None:
        """Run delta cycles until nothing new is created."""
        new: dict[str, list[Activation]] = {}
        for a in start or []:
            new.setdefault(a.node, []).append(a)
        while not self._cancelled:
            publish: list[tuple[_NodeRT, Event]] = []
            events, self._det_events = sorted(self._det_events, key=lambda d: d[2].seq), []
            for tn, tp, ev in events:
                r = self.rt[tn]
                if r.disabled:
                    continue
                if tp == "@publish":
                    publish.append((r, ev))
                    continue
                a = self._make_activation(r, "exec" if tp == "@exec" else "event", ev)
                if a:
                    new.setdefault(tn, []).append(a)
            dirty, self._det_dirty = sorted(self._det_dirty, key=lambda n: self.rt[n].order), set()
            for nid in dirty:
                if self._ready(self.rt[nid]):
                    a = self._make_activation(self.rt[nid], "data", None)
                    if a:
                        new.setdefault(nid, []).append(a)
            swept, failures = self._sweep()  # requests waiting for inputs: run, or fail with a dependency error
            for a in swept:
                new.setdefault(a.node, []).append(a)
            self._det_events.extend(failures)
            batches = []
            for nid in sorted(set(new) | set(self._carry), key=lambda n: self.rt[n].order):
                acts = self._carry.pop(nid, []) + new.get(nid, [])
                run = self._admit_det(self.rt[nid], acts)
                if run:
                    batches.append((self.rt[nid], run))
            new = {}
            if not batches and not publish:
                if self._det_events or self._det_dirty:
                    continue
                return
            results = await asyncio.gather(*(self._run_node_det(r, acts) for r, acts in batches))
            if self._cancelled:
                return
            items = []
            for r, ev in publish:
                items.append((r.order, -1, ev.seq, "publish", r, ev))
            for (r, _), res in zip(batches, results):
                for a, ok, exc in res:
                    items.append((r.order, a.order, 0, "result", r, (a, ok, exc)))
            items.sort(key=lambda i: i[:3])
            for _, _, _, kind, r, payload in items:
                if kind == "publish":
                    self._det_absorb(*self._publish_held(r, payload))
                    continue
                a, ok, exc = payload
                r.inflight -= 1
                if exc is not None:
                    self._det_absorb([], self._fail(r, a, exc))
                else:
                    self._det_absorb(*self._hold_or_commit(r, a, *ok))
            for r, _ in batches:
                if r.stats.state == NodeState.RUNNING.value:
                    self._set_state(r, NodeState.COMPLETED)

    async def _main_det(self) -> None:
        start = []
        for r in self.rt.values():
            if r.auto == "once" and not r.disabled and r.auto_on and not r.once_done:
                r.once_done = True
                a = self._make_activation(r, "start", None)
                if a:
                    start.append(a)
            else:
                self._arm(r)
        await self._settle(start)
        self._start_sources()
        while not self._cancelled:
            if self._det_start or self._det_dirty:  # a node switched on during the run (set_auto_run)
                begin, self._det_start = self._det_start, []
                await self._settle(begin)
                continue
            live = [n for n, t in self._src_tasks.items()
                    if n not in self._src_finished and not t.done() and not self.rt[n].waiting]
            if not self._external and any(n not in self._proposals for n in live):
                self._wake.clear()
                await self._wake.wait()
                continue
            if self._src_finished:
                for nid in sorted(self._src_finished, key=lambda n: self.rt[n].order):
                    r, error = self.rt[nid], self._src_finished[nid]
                    if error is not None:
                        self._det_absorb([], self._fail(r, None, error))
                    else:
                        self._set_state(r, NodeState.COMPLETED)
                        self._det_absorb([], self._make_events(r, "@done", None, self._now, r.id, None))
                    self._src_done.add(nid)
                    self._src_tasks.pop(nid, None)
                self._src_finished.clear()
                await self._settle()
                continue
            if self._external:
                ext, self._external = self._external, []
                for nid, port, payload in ext:
                    ev = self._external_event(nid, port, payload)
                    if port == "@publish":
                        self._det_absorb(*self._publish_held(self.rt[nid], ev))
                    else:
                        self._det_events.append((nid, port, ev))
                await self._settle()
                continue
            if not self._proposals:
                if self.options.until != "cancelled":
                    return
                self._wake.clear()
                await self._wake.wait()
                continue
            now = self._now
            nid = min(self._proposals, key=lambda n: (
                self._proposals[n][0] if self._proposals[n][0] is not None else (now or 0.0), self._proposals[n][1],
                self._proposals[n][2]))
            t, _, _, outputs, fired, tick, domain, fut = self._proposals.pop(nid)
            r = self.rt[nid]
            if t is not None:
                self._now = t
            r.stats.executions += 1
            self._record(r, "outputs", r.cls.outputs, outputs)
            self._det_absorb(*self._commit(r, None, outputs, fired, (self._now, domain or r.id, tick, None),
                                           done=False))
            await self._settle()
            if not fut.done():
                fut.set_result(None)

    # ===== lifecycle =====
    async def _setup_all(self) -> bool:
        ok = True
        for r in self.rt.values():
            if r.disabled:
                continue
            ctx = ActivationContext(cause="setup", event=None, metas={}, time=None, domain=None, tick=None,
                                    cause_seq=None, **self._ctx_kw(r))
            self._setup_ctx[r.id] = ctx
            try:
                await self._call(r.inst, "setup", ctx)
                if r.cls.stateful:
                    r.inst.reset()
            except Exception as exc:
                self._fail(r, None, exc)
                r.stats.reason = "setup failed"
                ok = False
        return ok

    async def _stats_pump(self) -> None:
        while True:
            await asyncio.sleep(self.options.stats_interval)
            self._flush_stats()

    def _flush_stats(self) -> None:
        if self._stats_dirty:
            dirty, self._stats_dirty = self._stats_dirty, set()
            self._emit({"type": "node_stats", "stats": {n: self.rt[n].stats.to_dict() for n in dirty}})

    async def execute(self) -> RunResult:
        if self._executed:
            raise RuntimeError("a Run can only be executed once; prepare a new one")
        self._executed = True
        self._loop, self._loop_thread = asyncio.get_running_loop(), threading.get_ident()
        self._wake = asyncio.Event()
        self._sem = asyncio.Semaphore(max(1, self.options.max_concurrency))
        start = time.perf_counter()
        self._emit({"type": "run_started", "workflow": self.workflow.id, "mode": self.mode, "nodes": self.active,
                    "until": self.options.until, "composites": self.composites})
        pump = asyncio.ensure_future(self._stats_pump())
        try:
            if await self._setup_all() and not self._cancelled:
                main = self._main_det() if self.mode == "deterministic" else self._main_rt()
                self._main_task = asyncio.ensure_future(main)
                try:
                    await self._main_task
                except asyncio.CancelledError:
                    if not self._cancelled:
                        raise
        finally:
            pump.cancel()
            for t in list(self._tasks):
                t.cancel()
            if self._tasks:
                await asyncio.gather(*self._tasks, return_exceptions=True)
            if self._threads:
                log.info("waiting for %d node thread(s) to return", len(self._threads))
                _, pending = await asyncio.wait(set(self._threads), timeout=THREAD_GRACE if self._cancelled else None)
                if pending:
                    # A thread blocked on I/O that only closing its handle can end (a full pipe, a
                    # read without timeout): close the run's resources now instead of hanging.
                    log.warning("run %s: %d node thread(s) still blocked after %.0f s; closing resources",
                                self.id, len(pending), THREAD_GRACE)
                    await asyncio.to_thread(self.resources.close_all, "run cancelled (forced)")
                    await asyncio.gather(*pending, return_exceptions=True)
            for p in self._proposals.values():
                if not p[-1].done():
                    p[-1].cancel()
        self._flush_displays()
        self._finalize_states()
        self._flush_stats()
        failed = any(r.stats.failures for r in self.rt.values())
        if self._internal_error is not None or self._failfast or (failed and not self._cancelled):
            status = "failed"
        elif self._cancelled:
            status = "cancelled"
        else:
            status = "failed" if failed else "completed"
        res = RunResult(self.id, status, self.mode, time.perf_counter() - start, self._activations,
                        {nid: r.stats for nid, r in self.rt.items()}, self.outputs, self.trace,
                        self._cancel_reason, dict(self.displays))
        self._finished = True
        self._emit({"type": "run_finished", "status": status, "duration": res.duration, "reason": res.reason,
                    "activations": res.activations})
        return res

    def _finalize_states(self) -> None:
        failed = {nid for nid, r in self.rt.items() if r.stats.failures}
        off_ids = {nid for nid, r in self.rt.items() if r.disabled}
        # Blocked = never ran and has a failed/disabled/blocked upstream, propagated to a fixed point.
        blocked: dict[str, str] = {}
        changed = True
        while changed:
            changed = False
            for nid, r in self.rt.items():
                if nid in blocked or r.disabled or r.stats.executions or r.stats.failures:
                    continue
                up = self.upstream[nid]
                bad, off, blk = sorted(up & failed), sorted(up & off_ids), sorted(up & set(blocked))
                if bad:
                    blocked[nid] = f"upstream node '{bad[0]}' failed"
                elif off:
                    blocked[nid] = f"upstream node '{off[0]}' is disabled"
                elif blk:
                    blocked[nid] = f"upstream node '{blk[0]}' did not run ({blocked[blk[0]]})"
                else:
                    continue
                changed = True
        for r in self.rt.values():
            st = r.stats
            if r.disabled:
                continue
            if r.held is not None:  # completed but never published
                st.superseded += 1
                r.held = None
            if st.state == NodeState.RUNNING.value:
                self._set_state(r, NodeState.CANCELLED, reason=self._cancel_reason or "cancelled")
            elif st.executions == 0 and not st.failures and st.state != NodeState.CANCELLED.value:
                if r.id in blocked:
                    st.reason = blocked[r.id]
                    self._set_state(r, NodeState.CANCELLED, reason=st.reason)
                elif self._cancelled:
                    st.reason = self._cancel_reason or "cancelled"
                    self._set_state(r, NodeState.CANCELLED, reason=st.reason)
                elif r.cls.is_source():
                    pass
                else:
                    st.reason = "never activated"
            st.queue_depth = len(r.pending)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._threads:
            await asyncio.gather(*self._threads, return_exceptions=True)
        for nid, ctx in self._setup_ctx.items():
            try:
                await self._call(self.rt[nid].inst, "teardown", ctx)
            except Exception:
                log.exception("teardown of %s failed", nid)
        n = await asyncio.to_thread(self.resources.close_all, "run ended")
        if n:
            log.info("run %s: closed %d resource(s) left open by their owners", self.id, n)
