"""Authoritative workflow validation."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from quanta.graph.model import Connection, Workflow
from quanta.registry.nodes import NodeRegistry
from quanta.sdk.ports import ParameterError
from quanta.types.registry import TypeRegistry


@dataclass
class Issue:
    severity: str  # "error" | "warning"
    code: str
    message: str
    node: str | None = None
    connection: str | None = None
    port: str | None = None


@dataclass
class ValidationReport:
    issues: list[Issue] = field(default_factory=list)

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
        return {"ok": self.ok, "issues": [asdict(i) for i in self.issues]}


def check_connection(source_type: str, source_port: str, target_type: str, target_port: str,
                     nodes: NodeRegistry, types: TypeRegistry) -> str | None:
    """Check a single proposed connection between two node definitions. None means OK."""
    src, dst = nodes.get(source_type), nodes.get(target_type)
    if src is None or dst is None:
        return "unknown node definition"
    out = src.outputs.get(source_port)
    if out is None:
        return f"'{source_type}' has no output '{source_port}'"
    inp = dst.inputs.get(target_port)
    if inp is None:
        return f"'{target_type}' has no input '{target_port}'"
    return types.check(out.type, inp.type, out.constraints, inp.constraints)


def instantaneous_edges(workflow: Workflow, nodes: NodeRegistry) -> list[tuple[str, str]]:
    """Edges that must be acyclic: all except those entering a state-boundary node."""
    edges = []
    for c in workflow.connections:
        dst = workflow.node(c.target.node)
        cls = nodes.get(dst.type) if dst else None
        if cls is not None and cls.state_boundary:
            continue
        edges.append((c.source.node, c.target.node))
    return edges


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


def validate_workflow(workflow: Workflow, nodes: NodeRegistry, types: TypeRegistry) -> ValidationReport:
    rep = ValidationReport()
    add = rep.issues.append

    seen: set[str] = set()
    for inst in workflow.nodes:
        if inst.id in seen:
            add(Issue("error", "duplicate_node_id", f"duplicate node id '{inst.id}'", node=inst.id))
        seen.add(inst.id)
        cls = nodes.get(inst.type)
        if cls is None:
            ext = _guess_extension(inst.type, workflow)
            hint = f" (provided by extension '{ext}')" if ext else ""
            add(Issue("error", "missing_definition", f"node type '{inst.type}' is not installed{hint}", node=inst.id))
            continue
        if inst.version and inst.version != cls.version:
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

    by_id = {n.id: n for n in workflow.nodes}
    connected_inputs: dict[tuple[str, str], Connection] = {}
    for c in workflow.connections:
        src, dst = by_id.get(c.source.node), by_id.get(c.target.node)
        if src is None or dst is None:
            missing = c.source.node if src is None else c.target.node
            add(Issue("error", "dangling_connection", f"connection references unknown node '{missing}'",
                      connection=c.key))
            continue
        tkey = (c.target.node, c.target.port)
        if tkey in connected_inputs:
            add(Issue("error", "multiple_connections",
                      f"input '{c.target.port}' of '{c.target.node}' has more than one connection",
                      node=c.target.node, connection=c.key, port=c.target.port))
        connected_inputs[tkey] = c
        if nodes.get(src.type) is None or nodes.get(dst.type) is None:
            continue  # placeholder endpoints: keep the connection, cannot type-check it
        reason = check_connection(src.type, c.source.port, dst.type, c.target.port, nodes, types)
        if reason:
            add(Issue("error", "incompatible_connection", reason, connection=c.key, node=c.target.node,
                      port=c.target.port))

    for inst in workflow.nodes:
        cls = nodes.get(inst.type)
        if cls is None or inst.disabled:
            continue
        for name, port in cls.inputs.items():
            if not port.optional and (inst.id, name) not in connected_inputs:
                add(Issue("error", "unconnected_input", f"required input '{name}' is not connected",
                          node=inst.id, port=name))

    cycle = find_cycle([n.id for n in workflow.nodes], instantaneous_edges(workflow, nodes))
    if cycle:
        add(Issue("error", "instantaneous_cycle",
                  "cycle without a state boundary (add a delay or memory node): " + " -> ".join(cycle),
                  node=cycle[0]))
    return rep
