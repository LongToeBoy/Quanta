"""Authoritative workflow validation."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from types import SimpleNamespace

from quanta.graph.issues import Issue
from quanta.graph.model import Connection, Workflow
from quanta.registry.nodes import NodeRegistry
from quanta.sdk.generics import ANY, var_name
from quanta.sdk.node import Node
from quanta.sdk.ports import AUTO_POLICIES, BUSY_POLICIES, CONTROL_INPUTS, CONTROL_OUTPUTS, ParameterError
from quanta.types.registry import TypeRegistry

MODES = ("auto", "deterministic", "realtime")


@dataclass
class ValidationReport:
    issues: list[Issue] = field(default_factory=list)
    # Generic nodes: flat node id -> {"in:<port>"/"out:<port>": resolved type}.
    port_types: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def codes(self) -> set[str]:
        return {i.code for i in self.issues}

    def to_dict(self) -> dict:
        return {"ok": self.ok, "issues": [asdict(i) for i in self.issues], "port_types": self.port_types}


def port_kind(cls: type[Node], name: str, direction: str) -> str | None:
    """'data', 'event' or None (unknown). direction: 'out' (source side) or 'in' (target side)."""
    if direction == "out":
        if name in CONTROL_OUTPUTS or name in cls.event_outputs:
            return "event"
        return "data" if name in cls.outputs else None
    if name in CONTROL_INPUTS or name in cls.event_inputs:
        return "event"
    return "data" if name in cls.inputs else None


def check_ports(src: type[Node], source_port: str, dst: type[Node], target_port: str,
                types: TypeRegistry) -> str | None:
    """Check a connection between two resolved node classes. None means OK."""
    sk, tk = port_kind(src, source_port, "out"), port_kind(dst, target_port, "in")
    if sk is None:
        return f"'{src.identifier}' has no output '{source_port}'"
    if tk is None:
        return f"'{dst.identifier}' has no input '{target_port}'"
    if sk != tk:
        return f"cannot connect a {sk} port to a {tk} port"
    if sk == "event":
        return None
    out, inp = src.outputs[source_port], dst.inputs[target_port]
    ov, iv = var_name(out.type), var_name(inp.type)
    if ov or iv:
        # Unbound type variable (checking without the rest of the workflow): accept anything the
        # variable's bound allows; validation of the whole workflow binds it and checks again.
        ob = src.type_vars[ov].bound if ov else out.type
        ib = dst.type_vars[iv].bound if iv else inp.type
        if ov and not iv:
            return None if (ib == ANY or ob == ANY or types.check(ib, ob) is None or types.check(ob, ib) is None) \
                else f"type variable bound '{ob}' is not compatible with '{ib}'"
        if iv and not ov:
            return types.check(out.type, ib)
        return None if (ob == ANY or ib == ANY or types.check(ob, ib) is None or types.check(ib, ob) is None) \
            else f"type variable bounds '{ob}' and '{ib}' are not compatible"
    return types.check(out.type, inp.type, out.constraints, inp.constraints)


def check_connection(source_type: str, source_port: str, target_type: str, target_port: str,
                     nodes: NodeRegistry, types: TypeRegistry, source_interface: list | None = None,
                     target_interface: list | None = None) -> str | None:
    """Check a single proposed connection. Pass the instances' interfaces for dynamic nodes. None means OK."""
    src, serr = nodes.resolve(SimpleNamespace(type=source_type, interface=source_interface))
    dst, derr = nodes.resolve(SimpleNamespace(type=target_type, interface=target_interface))
    if src is None or dst is None:
        return "unknown node definition"
    if (serr and source_interface is not None and src.dynamic_interface) or \
            (derr and target_interface is not None and dst.dynamic_interface):
        return "invalid interface: " + "; ".join(serr + derr)
    return check_ports(src, source_port, dst, target_port, types)


def compatible_nodes(fixed_type: str, fixed_port: str, fixed_side: str, nodes: NodeRegistry, types: TypeRegistry,
                     fixed_interface: list | None = None) -> list[dict]:
    """Node types that can be connected to one port, for context-sensitive node creation.

    fixed_side 'out': the fixed port is an output; candidates are listed with their compatible inputs.
    fixed_side 'in': the fixed port is an input; candidates are listed with their compatible outputs.
    Every pair is judged by check_ports, the same rule check_connection applies; nothing is decided here.
    Structural nodes (subgraph instances, group input/output) are never offered. Candidate ports come from the
    class defaults (a dynamic-interface node is offered with its default ports)."""
    fixed, _ = nodes.resolve(SimpleNamespace(type=fixed_type, interface=fixed_interface))
    if fixed is None:
        return []
    out: list[dict] = []
    for entry in nodes.all():
        cls = entry.cls
        if cls.identifier.startswith("core."):
            continue
        if fixed_side == "out":
            names = [(n, "in") for n in (*cls.inputs, *cls.event_inputs, *CONTROL_INPUTS)]
        else:
            names = [(n, "out") for n in (*cls.outputs, *cls.event_outputs, *CONTROL_OUTPUTS)]
        ports = []
        for name, side in names:
            if fixed_side == "out":
                err = check_ports(fixed, fixed_port, cls, name, types)
            else:
                err = check_ports(cls, name, fixed, fixed_port, types)
            if err is None:
                kind = port_kind(cls, name, side)
                spec = (cls.inputs if side == "in" else cls.outputs).get(name) if kind == "data" else None
                ports.append({"port": name, "kind": kind, "type": spec.type if spec is not None else None})
        if ports:
            out.append({"type": cls.identifier, "display_name": cls.display_name or cls.identifier.rsplit(".", 1)[-1],
                        "category": cls.category, "owner": entry.owner, "ports": ports})
    return out


def find_cycle(node_ids: list[str], edges: list[tuple[str, str]]) -> list[str] | None:
    adj: dict[str, list[str]] = {n: [] for n in node_ids}
    for a, b in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, [])
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in adj}
    for root in adj:  # iterative DFS: large graphs must not hit the recursion limit
        if color[root] != WHITE:
            continue
        path: list[str] = [root]
        iters = [iter(adj[root])]
        color[root] = GREY
        while iters:
            m = next(iters[-1], None)
            if m is None:
                color[path.pop()] = BLACK
                iters.pop()
            elif color[m] == GREY:
                return path[path.index(m):] + [m]
            elif color[m] == WHITE:
                color[m] = GREY
                path.append(m)
                iters.append(iter(adj[m]))
    return None


def _guess_extension(type_id: str, workflow: Workflow) -> str | None:
    best = None
    for ext in workflow.requirements.extensions:
        if type_id.startswith(ext + ".") and (best is None or len(ext) > len(best)):
            best = ext
    return best


def connection_kinds(workflow: Workflow, nodes: NodeRegistry) -> dict[str, str | None]:
    """connection key -> 'data' | 'event' | None (unresolvable)."""
    by_id = {n.id: n for n in workflow.nodes}
    out = {}
    for c in workflow.connections:
        s, d = by_id.get(c.source.node), by_id.get(c.target.node)
        cls = nodes.instance_class(s) if s else None
        if cls is None:
            dcls = nodes.instance_class(d) if d else None
            out[c.key] = port_kind(dcls, c.target.port, "in") if dcls else None
            continue
        out[c.key] = port_kind(cls, c.source.port, "out")
    return out


def resolve_mode(workflow: Workflow, nodes: NodeRegistry, node_ids: list[str] | None = None) -> str:
    mode = (workflow.settings.get("timing") or {}).get("mode", "auto")
    if mode != "auto":
        return mode
    ids = set(node_ids) if node_ids is not None else {n.id for n in workflow.nodes}
    for inst in workflow.nodes:
        cls = nodes.get(inst.type)
        if inst.id in ids and cls is not None and not inst.disabled and cls.needs_realtime():
            return "realtime"
    return "deterministic"


def validate_workflow(workflow: Workflow, nodes: NodeRegistry, types: TypeRegistry) -> ValidationReport:
    """Validate a workflow. Subgraphs are flattened first, exactly as the engine runs them.

    Issues inside subgraph instances name the top-level instance in ``node`` and the full
    flattened id in ``path``; problems of a definition itself carry ``subgraph``.
    """
    from quanta.graph.subgraph import SEP, definition_issues, flatten
    flat = flatten(workflow)
    rep = _validate_flat(flat.workflow, nodes, types)
    if flat.workflow is workflow:
        return rep
    for i in rep.issues:
        if i.node and SEP in i.node:
            top, inner = i.node.split(SEP, 1)
            i.path, i.node = i.node, top
            i.message = f"inside '{top}' at '{inner}': {i.message}"
    rep.issues[:0] = [*flat.issues, *definition_issues(workflow, nodes, types)]
    return rep


def _validate_flat(workflow: Workflow, nodes: NodeRegistry, types: TypeRegistry) -> ValidationReport:
    from quanta.graph.generics import resolve_classes
    rep = ValidationReport()
    add = rep.issues.append
    resolution = resolve_classes(workflow, nodes, types)
    rep.port_types = resolution.port_types()

    seen: set[str] = set()
    classes: dict[str, type[Node]] = {}
    resolved: list[tuple] = []  # (instance, class) in order, duplicates included
    for inst in workflow.nodes:
        if inst.id in seen:
            add(Issue("error", "duplicate_node_id", f"duplicate node id '{inst.id}'", node=inst.id))
        seen.add(inst.id)
        cls, ierrs = nodes.resolve(inst)
        if cls is not None and cls.type_vars:  # generic: use the workflow-wide binding
            rc = resolution.classes.get(inst.id)
            if rc is not None and rc.identifier == cls.identifier:  # not a duplicate id's other node
                cls = rc
        if cls is not None:
            classes[inst.id] = cls
            resolved.append((inst, cls))
            fixed = not cls.dynamic_interface
            for msg in ierrs:
                add(Issue("warning" if fixed else "error", "invalid_interface", msg, node=inst.id))
        if cls is None:
            ext = _guess_extension(inst.type, workflow)
            hint = f" (provided by extension '{ext}')" if ext else ""
            add(Issue("error", "missing_definition", f"node type '{inst.type}' is not installed{hint}", node=inst.id))
            continue
        if nodes.canonical(inst.type) != inst.type:  # an alias that normalize() could not migrate
            try:
                cls.migrate(inst.type, dict(inst.parameters))
            except ParameterError as exc:
                add(Issue("error", "migration_failed",
                          f"'{inst.type}' is now '{cls.identifier}' but cannot be migrated: {exc}", node=inst.id))
        elif inst.version and inst.version != cls.version:
            add(Issue("warning", "version_mismatch",
                      f"saved with '{inst.type}' {inst.version}, installed {cls.version}", node=inst.id))
        for name in inst.parameters:
            if name not in cls.parameters:
                add(Issue("warning", "unknown_parameter", f"unknown parameter '{name}' is preserved but ignored",
                          node=inst.id))
        for name, spec in cls.parameters.items():
            try:
                spec.validate(inst.parameters.get(name, spec.default))
            except ParameterError as exc:
                add(Issue("error", "invalid_parameter", f"parameter '{name}': {exc}", node=inst.id))
        t = inst.timing or {}
        if "auto" in t and t["auto"] not in AUTO_POLICIES:
            add(Issue("error", "invalid_timing", f"timing.auto must be one of {list(AUTO_POLICIES)}", node=inst.id))
        if "busy" in t and t["busy"] not in BUSY_POLICIES:
            add(Issue("error", "invalid_timing", f"timing.busy must be one of {list(BUSY_POLICIES)}", node=inst.id))
        for key in ("queue_size", "max_parallel"):
            if key in t and (not isinstance(t[key], int) or isinstance(t[key], bool) or t[key] < 1):
                add(Issue("error", "invalid_timing", f"timing.{key} must be an integer >= 1", node=inst.id))
        if t.get("busy") == "parallel" and not cls.concurrent_safe:
            add(Issue("error", "invalid_timing",
                      f"'{inst.type}' is not concurrent_safe, so busy='parallel' is not allowed", node=inst.id))

    rep.issues.extend(resolution.issues)
    mode = (workflow.settings.get("timing") or {}).get("mode", "auto")
    if mode not in MODES:
        add(Issue("error", "invalid_timing", f"settings.timing.mode must be one of {list(MODES)}"))
    elif mode == "deterministic":
        for inst in workflow.nodes:
            cls = nodes.get(inst.type)
            if cls is not None and cls.needs_realtime() and not inst.disabled:
                what = "a realtime source" if cls.is_source() else "a streaming node"
                add(Issue("error", "nondeterministic_source",
                          f"'{inst.type}' is {what} and cannot run in deterministic mode", node=inst.id))

    by_id = {n.id: n for n in workflow.nodes}
    connected_inputs: dict[tuple[str, str], Connection] = {}
    data_edges, all_edges = [], []
    for c in workflow.connections:
        src, dst = by_id.get(c.source.node), by_id.get(c.target.node)
        if src is None or dst is None:
            missing = c.source.node if src is None else c.target.node
            add(Issue("error", "dangling_connection", f"connection references unknown node '{missing}'",
                      connection=c.key))
            continue
        scls, dcls = classes.get(src.id), classes.get(dst.id)
        if scls is None or dcls is None:
            continue  # placeholder endpoints: keep the connection, cannot check it
        reason = check_ports(scls, c.source.port, dcls, c.target.port, types)
        if reason:
            add(Issue("error", "incompatible_connection", reason, connection=c.key, node=c.target.node,
                      port=c.target.port))
            continue
        is_data = port_kind(dcls, c.target.port, "in") == "data"
        # A state boundary only holds while its data inputs cannot trigger it (effective auto 'never').
        boundary = dcls.state_boundary and (dst.timing or {}).get("auto", "never") == "never"
        if is_data:
            tkey = (c.target.node, c.target.port)
            if tkey in connected_inputs:
                add(Issue("error", "multiple_connections",
                          f"input '{c.target.port}' of '{c.target.node}' has more than one connection",
                          node=c.target.node, connection=c.key, port=c.target.port))
            connected_inputs[tkey] = c
            if not boundary:
                data_edges.append((c.source.node, c.target.node))
        if not boundary:
            all_edges.append((c.source.node, c.target.node))

    for inst, cls in resolved:
        if inst.disabled:
            continue
        for name, port in cls.inputs.items():
            if not port.optional and (inst.id, name) not in connected_inputs:
                add(Issue("error", "unconnected_input", f"required input '{name}' is not connected",
                          node=inst.id, port=name))

    ids = [n.id for n in workflow.nodes]
    cycle = find_cycle(ids, data_edges)
    if cycle:
        add(Issue("error", "instantaneous_cycle",
                  "data cycle without a state boundary (add a delay or memory node): " + " -> ".join(cycle),
                  node=cycle[0]))
    else:
        cycle = find_cycle(ids, all_edges)
        if cycle:
            add(Issue("warning", "event_cycle",
                      "event cycle: may run until cancelled unless gated: " + " -> ".join(cycle), node=cycle[0]))
    return rep
