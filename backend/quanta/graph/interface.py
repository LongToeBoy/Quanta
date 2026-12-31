"""Editing a node instance's dynamic interface without silently breaking connections.

* rename (same port id, new name): connections are rewritten to the new name;
* remove, or change kind/direction: connections on that port are conflicts;
* retype: connections that no longer type-check are conflicts.

With ``on_conflict="reject"`` (default) nothing changes when there are conflicts; with
``"disconnect"`` the conflicting connections are removed and reported.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from quanta.graph.model import Workflow
from quanta.graph.validate import check_ports
from quanta.registry.nodes import NodeRegistry
from quanta.sdk.interface import InterfaceError, default_interface, parse_interface
from quanta.types.registry import TypeRegistry


@dataclass
class Conflict:
    connection: str
    port: str
    reason: str  # removed | kind_changed | retyped
    message: str


@dataclass
class InterfaceChange:
    workflow: Workflow
    applied: bool
    renamed: dict[str, str] = field(default_factory=dict)  # old name -> new name
    conflicts: list[Conflict] = field(default_factory=list)
    disconnected: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"workflow": self.workflow.to_dict(), "applied": self.applied, "renamed": self.renamed,
                "conflicts": [asdict(c) for c in self.conflicts], "disconnected": self.disconnected}


def apply_interface(workflow: Workflow, node_id: str, interface: list[dict], nodes: NodeRegistry,
                    types: TypeRegistry, on_conflict: str = "reject", container: str | None = None) -> InterfaceChange:
    """Change a dynamic node's ports. ``container`` names the subgraph definition holding the node."""
    from quanta.graph.subgraph import SPECIAL, SubgraphError, _graph

    if on_conflict not in ("reject", "disconnect"):
        raise ValueError("on_conflict must be 'reject' or 'disconnect'")
    try:
        g0 = _graph(workflow, container)
    except SubgraphError as exc:
        raise InterfaceError(str(exc)) from None
    inst = next((n for n in g0.nodes if n.id == node_id), None)
    if inst is None:
        raise InterfaceError(f"unknown node '{node_id}'")
    base = nodes.get(inst.type)
    if base is None:
        raise InterfaceError(f"node type '{inst.type}' is not installed")
    if not base.dynamic_interface:
        raise InterfaceError(f"'{inst.type}' has a fixed interface")
    known = lambda t: t in types  # noqa: E731
    old, _ = parse_interface(inst.interface if inst.interface is not None else default_interface(base),
                             base.dynamic_interface, known)
    new, errs = parse_interface(interface, base.dynamic_interface, known)
    if errs:
        raise InterfaceError("; ".join(errs))
    new_cls = base.specialize(new)
    new_by_id = {p.id: p for p in new}
    w = workflow.model_copy(deep=True)
    g = _graph(w, container)
    renamed: dict[tuple[str, str], str] = {}  # (direction, old name) -> new name
    gone: dict[tuple[str, str], str] = {}  # (direction, old name) -> reason
    for p in old:
        q = new_by_id.get(p.id)
        if q is None:
            gone[(p.direction, p.name)] = "removed"
        elif (q.kind, q.direction) != (p.kind, p.direction):
            gone[(p.direction, p.name)] = "kind_changed"
        elif q.name != p.name:
            renamed[(p.direction, p.name)] = q.name
    classes = {n.id: nodes.instance_class(n) for n in g.nodes if n.id != node_id and n.type not in SPECIAL}
    classes[node_id] = new_cls
    conflicts: list[Conflict] = []
    keep = []
    for c in g.connections:
        ends = []
        if c.source.node == node_id:
            ends.append(("out", c.source))
        if c.target.node == node_id:
            ends.append(("in", c.target))
        bad = None
        for direction, ref in ends:
            if ref.port.startswith("@"):
                continue
            key = (direction, ref.port)
            if key in gone:
                bad = Conflict(c.key, ref.port, gone[key], f"port '{ref.port}' was {gone[key].replace('_', ' ')}")
                break
            if key in renamed:
                ref.port = renamed[key]
        if bad is None and ends:
            s, d = classes.get(c.source.node), classes.get(c.target.node)
            if s is not None and d is not None:
                reason = check_ports(s, c.source.port, d, c.target.port, types)
                if reason:
                    port = c.target.port if c.target.node == node_id else c.source.port
                    bad = Conflict(c.key, port, "retyped", reason)
        if bad is None:
            keep.append(c)
        else:
            conflicts.append(bad)
    names = {f"{d}:{o}": n for (d, o), n in renamed.items()}
    if conflicts and on_conflict == "reject":
        return InterfaceChange(workflow, False, names, conflicts)
    g.connections = keep
    next(n for n in g.nodes if n.id == node_id).interface = [p.to_dict() for p in new]
    return InterfaceChange(w, True, names, conflicts, [c.connection for c in conflicts])
