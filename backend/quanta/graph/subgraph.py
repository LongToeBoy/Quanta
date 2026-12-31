"""Subgraphs (composite nodes): flattening, conversion, expansion and interface edits.

A ``core.subgraph`` instance refers to ``workflow.subgraphs[instance.subgraph]``. Inside the
definition, ``core.group_input`` nodes expose the interface inputs as outputs and
``core.group_output`` nodes take the interface outputs as inputs. Definitions live in one flat
dictionary, so a definition may contain instances of other definitions (nesting).

Execution never sees any of this: :func:`flatten` inlines every instance (recursively) into
ordinary nodes with ids ``<instance>/<inner>`` and wires each boundary connection straight from
the real producer to the real consumer. Group nodes and instances disappear, so a subgraph adds
no barrier, delay, cycle or implicit trigger, and each instance gets its own node ids and state.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from quanta.graph.issues import Issue
from quanta.graph.model import Connection, NodeInstance, Position, PortRef, SubgraphDef, Workflow
from quanta.sdk.interface import InterfaceError, PortSpec, parse_interface

SUBGRAPH = "core.subgraph"
GROUP_INPUT = "core.group_input"
GROUP_OUTPUT = "core.group_output"
SPECIAL = frozenset({SUBGRAPH, GROUP_INPUT, GROUP_OUTPUT})
SEP = "/"


class SubgraphError(ValueError):
    pass


def has_subgraphs(workflow: Workflow) -> bool:
    return any(n.type in SPECIAL for n in workflow.nodes)


def interface_of(defn: SubgraphDef) -> tuple[list[PortSpec], list[str]]:
    return parse_interface(defn.interface, None, None)


def _names(ports: list[PortSpec], direction: str) -> set[str]:
    return {p.name for p in ports if p.direction == direction}


def exposed_nodes(defn: SubgraphDef, inst: NodeInstance, issues: list[Issue] | None = None,
                  owner: str | None = None) -> list[NodeInstance]:
    """Copies of the definition's nodes with the instance's exposed parameter values applied."""
    specs = {p.get("name"): p for p in defn.parameters if isinstance(p, dict) and p.get("name")}
    nodes = [n.model_copy(deep=True) for n in defn.nodes]
    by_id = {n.id: n for n in nodes}
    for name in inst.parameters:
        if name not in specs and issues is not None:
            issues.append(Issue("warning", "unknown_parameter",
                                f"subgraph '{defn.name}' exposes no parameter '{name}'; the value is ignored",
                                node=owner or inst.id))
    for name, spec in specs.items():
        target = by_id.get(spec.get("node"))
        if target is None or not isinstance(spec.get("parameter"), str):
            if issues is not None:
                issues.append(Issue("error", "invalid_exposed_parameter",
                                    f"exposed parameter '{name}' points to a missing node '{spec.get('node')}'",
                                    node=owner or inst.id))
            continue
        if name in inst.parameters:
            target.parameters = {**target.parameters, spec["parameter"]: inst.parameters[name]}
    return nodes


def _resolve(edges: list[tuple[str, str, str, str, str | None]], links: dict, virtual: set[str]) -> list[Connection]:
    """Connections between real endpoints, following pass-throughs of virtual nodes.

    ``edges``: (src, src_port, dst, dst_port, id); ``links``: (virtual node, in port) ->
    [(node, out port)]: what a value arriving at a virtual input continues as.
    """
    out_edges: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for s, sp, d, dp, _ in edges:
        out_edges[(s, sp)].append((d, dp))

    def reach(d: str, dp: str, seen: frozenset) -> list[tuple[str, str]]:
        if d not in virtual:
            return [(d, dp)]
        if (d, dp) in seen:
            return []
        found = []
        for w, wp in links.get((d, dp), []):
            for t in out_edges.get((w, wp), []):
                found.extend(reach(t[0], t[1], seen | {(d, dp)}))
        return found

    result: list[Connection] = []
    done: set[tuple[str, str, str, str]] = set()
    for s, sp, d, dp, cid in edges:
        if s in virtual:
            continue
        direct = d not in virtual
        for t, tp in reach(d, dp, frozenset()):
            key = (s, sp, t, tp)
            if key in done:
                continue
            done.add(key)
            result.append(Connection(id=cid if direct else None, source=PortRef(node=s, port=sp),
                                     target=PortRef(node=t, port=tp)))
    return result


@dataclass
class Flattened:
    workflow: Workflow
    issues: list[Issue] = field(default_factory=list)
    composites: dict[str, list[str]] = field(default_factory=dict)  # instance path -> flat node ids inside


def flatten(workflow: Workflow) -> Flattened:
    """Inline every subgraph instance. Returns the workflow unchanged when it has none."""
    if not has_subgraphs(workflow):
        return Flattened(workflow)
    issues: list[Issue] = []
    real: list[NodeInstance] = []
    edges: list[tuple[str, str, str, str, str | None]] = []
    links: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    virtual: set[str] = set()
    composites: dict[str, list[str]] = {}

    def inline(nodes, connections, prefix: str, stack: list[str], disabled: bool, owner: str | None,
               iface_in: set[str] | None, iface_out: set[str] | None) -> list[str]:
        here: list[str] = []
        ports_of: dict[str, tuple[set[str], set[str]]] = {}
        for n in nodes:
            fid = prefix + n.id
            who = owner or fid
            if SEP in n.id:
                issues.append(Issue("error", "invalid_node_id", f"node id '{n.id}' must not contain '{SEP}'",
                                    node=who))
            if n.type == SUBGRAPH:
                virtual.add(fid)
                defn = workflow.subgraphs.get(n.subgraph or "")
                if defn is None:
                    issues.append(Issue("error", "missing_subgraph",
                                        f"subgraph definition '{n.subgraph}' is missing", node=who))
                    continue
                if n.subgraph in stack:
                    issues.append(Issue("error", "recursive_subgraph", "subgraph contains itself: " +
                                        " -> ".join([*stack, n.subgraph]), node=who))
                    continue
                ports, errs = interface_of(defn)
                for e in errs:
                    issues.append(Issue("error", "invalid_interface", f"subgraph '{defn.name}': {e}", node=who))
                ins, outs = _names(ports, "in"), _names(ports, "out")
                ports_of[n.id] = (ins, outs)
                if n.timing:
                    issues.append(Issue("warning", "ignored_timing",
                                        "timing settings of a subgraph instance are ignored; set them on inner nodes",
                                        node=who))
                for m in defn.nodes:
                    if m.type == GROUP_INPUT:
                        for p in ins:
                            links[(fid, p)].append((fid + SEP + m.id, p))
                    elif m.type == GROUP_OUTPUT:
                        for q in outs:
                            links[(fid + SEP + m.id, q)].append((fid, q))
                inner = inline(exposed_nodes(defn, n, issues, who), defn.connections, fid + SEP,
                               [*stack, n.subgraph], disabled or n.disabled, who, ins, outs)
                composites[fid] = inner
                here.extend(inner)
            elif n.type in (GROUP_INPUT, GROUP_OUTPUT):
                virtual.add(fid)
                if iface_in is None:
                    issues.append(Issue("error", "group_outside_subgraph",
                                        "Group Input/Output nodes only belong inside a subgraph", node=who))
                ports_of[n.id] = (set(), iface_in or set()) if n.type == GROUP_INPUT else (iface_out or set(), set())
            else:
                real.append(n.model_copy(update={"id": fid, "disabled": n.disabled or disabled}, deep=True))
                here.append(fid)
        for c in connections:
            s, d = c.source, c.target
            bad = None
            if s.node in ports_of and s.port not in ports_of[s.node][1]:
                bad = s.port
            elif d.node in ports_of and d.port not in ports_of[d.node][0]:
                bad = d.port
            if bad is not None:
                kind = "control ports" if bad.startswith("@") else f"no port '{bad}'"
                issues.append(Issue("error", "incompatible_connection",
                                    f"subgraph boundary has {kind}" + (
                                        "; use an event port of the interface" if bad.startswith("@") else ""),
                                    node=owner or prefix + (s.node if s.node in ports_of else d.node),
                                    connection=(prefix + c.key) if prefix else c.key, port=bad))
                continue
            edges.append((prefix + s.node, s.port, prefix + d.node, d.port, (prefix + c.id) if c.id else None))
        return here

    inline(workflow.nodes, workflow.connections, "", [], False, None, None, None)
    known = {n.id for n in real} | virtual
    dangling = [e for e in edges if e[0] not in known or e[2] not in known]
    conns = _resolve([e for e in edges if e not in dangling], links, virtual)
    conns += [Connection(id=e[4], source=PortRef(node=e[0], port=e[1]), target=PortRef(node=e[2], port=e[3]))
              for e in dangling]
    flat = workflow.model_copy(update={"nodes": real, "connections": conns, "subgraphs": {}})
    return Flattened(flat, issues, composites)


# ----- editing helpers -----

def _graph(w: Workflow, container: str | None):
    if container is None:
        return w
    g = w.subgraphs.get(container)
    if g is None:
        raise SubgraphError(f"unknown subgraph definition '{container}'")
    return g


def _unique(base: str, taken: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_\-]", "_", base).strip("_") or "node"
    if base not in taken:
        return base
    i = 2
    while f"{base}{i}" in taken:
        i += 1
    return f"{base}{i}"


def _port_name(raw: str, taken: set[str]) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "_", raw.lstrip("@")) or "port"
    if not re.match(r"[A-Za-z_]", name):
        name = "p_" + name
    return _unique(name, taken) if name in taken else name


def port_info(w: Workflow, container: str | None, inst: NodeInstance | None, port: str, side: str,
              nodes) -> tuple[str | None, str | None]:
    """(kind, type) of a port of a node in ``container`` (None, None when unknown)."""
    if inst is None:
        return None, None
    if port.startswith("@"):
        return "event", None
    ports: list[PortSpec] | None = None
    if inst.type == SUBGRAPH:
        d = w.subgraphs.get(inst.subgraph or "")
        ports = [p for p in interface_of(d)[0] if p.direction == side] if d else None
    elif inst.type in (GROUP_INPUT, GROUP_OUTPUT):
        d = w.subgraphs.get(container or "")
        want = "in" if inst.type == GROUP_INPUT else "out"  # group input outputs = interface inputs
        ports = [p for p in interface_of(d)[0] if p.direction == want] if d else None
    if ports is not None:
        p = next((p for p in ports if p.name == port), None)
        return (p.kind, p.type) if p else (None, None)
    cls = nodes.instance_class(inst) if nodes is not None else None
    if cls is None:
        return None, None
    def concrete(t: str) -> str:
        return cls.type_vars[t[1:]].bound if t.startswith("$") and t[1:] in cls.type_vars else t
    if side == "out":
        if port in cls.outputs:
            return "data", concrete(cls.outputs[port].type)
        return ("event", None) if port in cls.event_outputs else (None, None)
    if port in cls.inputs:
        return "data", concrete(cls.inputs[port].type)
    return ("event", None) if port in cls.event_inputs else (None, None)


def _generic_bound(inst: NodeInstance | None, port: str, side: str, nodes) -> str | None:
    """The bound of a node port declared with a type variable (``$T``), else None."""
    if inst is None or nodes is None or inst.type in (SUBGRAPH, GROUP_INPUT, GROUP_OUTPUT):
        return None
    cls = nodes.instance_class(inst)
    if cls is None or not cls.type_vars:
        return None
    decl = (cls.outputs if side == "out" else cls.inputs).get(port)
    t = decl.type if decl is not None else ""
    return cls.type_vars[t[1:]].bound if t.startswith("$") and t[1:] in cls.type_vars else None


def _all_graphs(w: Workflow):
    yield None, w
    for k, d in w.subgraphs.items():
        yield k, d


def instances_of(w: Workflow, def_id: str) -> list[tuple[str | None, NodeInstance]]:
    return [(k, n) for k, g in _all_graphs(w) for n in g.nodes if n.type == SUBGRAPH and n.subgraph == def_id]


def convert_to_subgraph(workflow: Workflow, node_ids: list[str], nodes=None, *, name: str = "Subgraph",
                        container: str | None = None) -> tuple[Workflow, str, str]:
    """Move ``node_ids`` of ``container`` (None = top level) into a new subgraph definition.

    Boundary connections become interface ports (one per outside producer port for inputs, one
    per inside producer port for outputs). Returns (new workflow, definition id, instance id).
    """
    w = workflow.model_copy(deep=True)
    g = _graph(w, container)
    sel = list(dict.fromkeys(node_ids))
    by_id = {n.id: n for n in g.nodes}
    missing = [i for i in sel if i not in by_id]
    if missing:
        raise SubgraphError(f"unknown nodes {missing}")
    if not sel:
        raise SubgraphError("select at least one node")
    if any(by_id[i].type in (GROUP_INPUT, GROUP_OUTPUT) for i in sel):
        raise SubgraphError("Group Input/Output nodes cannot be moved into a subgraph")
    inside = set(sel)
    inner_nodes = [n for n in g.nodes if n.id in inside]
    incoming: dict[tuple[str, str], list[Connection]] = {}
    outgoing: dict[tuple[str, str], list[Connection]] = {}
    internal: list[Connection] = []
    for c in g.connections:
        si, di = c.source.node in inside, c.target.node in inside
        if si and di:
            internal.append(c)
        elif di:
            incoming.setdefault((c.source.node, c.source.port), []).append(c)
        elif si:
            outgoing.setdefault((c.source.node, c.source.port), []).append(c)

    iface: list[dict] = []
    in_names: set[str] = set()
    out_names: set[str] = set()
    in_map: dict[tuple[str, str], str] = {}
    out_map: dict[tuple[str, str], str] = {}
    for (s, sp), cs in incoming.items():
        targets = {c.target.port for c in cs}
        nm = _port_name(next(iter(targets)) if len(targets) == 1 else sp, in_names)
        in_names.add(nm)
        in_map[(s, sp)] = nm
        kind, typ = port_info(w, container, by_id.get(s), sp, "out", nodes)
        if kind is None:
            kind, typ = port_info(w, container, by_id.get(cs[0].target.node), cs[0].target.port, "in", nodes)
        elif kind == "data" and typ in (None, "core.any"):
            # an untyped (e.g. still-generic) producer: the inner consumers say more
            for c in cs:
                k2, t2 = port_info(w, container, by_id.get(c.target.node), c.target.port, "in", nodes)
                if k2 == "data" and t2 not in (None, "core.any"):
                    typ = t2
                    break
        rec = {"id": f"in_{nm}", "name": nm, "kind": kind or "data", "direction": "in"}
        if rec["kind"] == "data":
            rec["type"] = typ or "core.any"
            rec["optional"] = False
        iface.append(rec)
    for (s, sp), cs in outgoing.items():
        nm = _port_name(sp, out_names)
        out_names.add(nm)
        out_map[(s, sp)] = nm
        kind, typ = port_info(w, container, by_id.get(s), sp, "out", nodes)
        rec = {"id": f"out_{nm}", "name": nm, "kind": kind or "data", "direction": "out"}
        if rec["kind"] == "data":
            rec["type"] = typ or "core.any"
        iface.append(rec)

    xs = [n.position.x for n in inner_nodes]
    ys = [n.position.y for n in inner_nodes]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    taken_inner = set(inside)
    gi_id, go_id = _unique("group_input", taken_inner), _unique("group_output", taken_inner | {"group_input"})
    def_id = _unique("sg_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"), set(w.subgraphs))
    inst_id = _unique(re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "subgraph",
                      {n.id for n in g.nodes if n.id not in inside})
    def_conns = list(internal)
    for (s, sp), cs in incoming.items():
        for c in cs:
            def_conns.append(Connection(id=c.id, source=PortRef(node=gi_id, port=in_map[(s, sp)]), target=c.target))
    for (s, sp), cs in outgoing.items():
        def_conns.append(Connection(id=f"{s}_{sp}_out".replace("@", ""), source=PortRef(node=s, port=sp),
                                    target=PortRef(node=go_id, port=out_map[(s, sp)])))
    group_nodes = [
        NodeInstance(id=gi_id, type=GROUP_INPUT, title="Group Input",
                     position=Position(x=min(xs) - 240, y=cy)),
        NodeInstance(id=go_id, type=GROUP_OUTPUT, title="Group Output",
                     position=Position(x=max(xs) + 260, y=cy)),
    ]
    w.subgraphs[def_id] = SubgraphDef(id=def_id, name=name, interface=iface, nodes=[*group_nodes, *inner_nodes],
                                      connections=def_conns)
    first = next(i for i, n in enumerate(g.nodes) if n.id in inside)
    inst = NodeInstance(id=inst_id, type=SUBGRAPH, subgraph=def_id, title=name, position=Position(x=cx, y=cy))
    kept = [n for n in g.nodes if n.id not in inside]
    kept.insert(min(first, len(kept)), inst)
    g.nodes = kept
    conns = [c for c in g.connections if c.source.node not in inside and c.target.node not in inside]
    for (s, sp), cs in incoming.items():
        conns.append(Connection(id=cs[0].id, source=PortRef(node=s, port=sp),
                                target=PortRef(node=inst_id, port=in_map[(s, sp)])))
    for (s, sp), cs in outgoing.items():
        for c in cs:
            conns.append(Connection(id=c.id, source=PortRef(node=inst_id, port=out_map[(s, sp)]), target=c.target))
    g.connections = conns
    groups = g.ui.get("groups") if isinstance(g.ui, dict) else None
    if isinstance(groups, list):
        for grp in groups:
            if isinstance(grp, dict) and isinstance(grp.get("nodes"), list):
                grp["nodes"] = [i for i in grp["nodes"] if i not in inside]
    return w, def_id, inst_id


def expand_subgraph(workflow: Workflow, instance_id: str, *, container: str | None = None) -> Workflow:
    """Replace a subgraph instance by its nodes (exposed parameter values are written into them)."""
    w = workflow.model_copy(deep=True)
    g = _graph(w, container)
    inst = next((n for n in g.nodes if n.id == instance_id), None)
    if inst is None or inst.type != SUBGRAPH:
        raise SubgraphError(f"'{instance_id}' is not a subgraph instance")
    defn = w.subgraphs.get(inst.subgraph or "")
    if defn is None:
        raise SubgraphError(f"subgraph definition '{inst.subgraph}' is missing")
    inner = exposed_nodes(defn, inst)
    taken = {n.id for n in g.nodes if n.id != instance_id}
    ids: dict[str, str] = {}
    for n in inner:
        if n.type in (GROUP_INPUT, GROUP_OUTPUT):
            ids[n.id] = f"\0{n.id}"  # virtual, never a real id
            continue
        ids[n.id] = _unique(n.id, taken)
        taken.add(ids[n.id])
    real_inner = [n for n in inner if n.type not in (GROUP_INPUT, GROUP_OUTPUT)]
    if real_inner:
        cx = sum(n.position.x for n in real_inner) / len(real_inner)
        cy = sum(n.position.y for n in real_inner) / len(real_inner)
    else:
        cx = cy = 0.0
    for n in real_inner:
        n.position = Position(x=n.position.x - cx + inst.position.x, y=n.position.y - cy + inst.position.y)
        n.id = ids[n.id] if n.id in ids else n.id
        if inst.disabled:
            n.disabled = True
    ports, _ = interface_of(defn)
    virtual = {instance_id} | {v for v in ids.values() if v.startswith("\0")}
    links: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for m in defn.nodes:
        if m.type == GROUP_INPUT:
            for p in _names(ports, "in"):
                links[(instance_id, p)].append((ids[m.id], p))
        elif m.type == GROUP_OUTPUT:
            for q in _names(ports, "out"):
                links[(ids[m.id], q)].append((instance_id, q))
    edges = [(c.source.node, c.source.port, c.target.node, c.target.port, c.id) for c in g.connections]
    edges += [(ids.get(c.source.node, c.source.node), c.source.port, ids.get(c.target.node, c.target.node),
               c.target.port, c.id) for c in defn.connections]
    pos = next(i for i, n in enumerate(g.nodes) if n.id == instance_id)
    g.nodes = g.nodes[:pos] + real_inner + g.nodes[pos + 1:]
    used_ids: set[str] = set()
    conns = []
    for c in _resolve(edges, links, virtual):
        if c.id and c.id in used_ids:
            c.id = None
        if c.id:
            used_ids.add(c.id)
        conns.append(c)
    g.connections = conns
    if not instances_of(w, inst.subgraph or ""):
        w.subgraphs.pop(inst.subgraph, None)
    return w


@dataclass
class SubgraphInterfaceChange:
    workflow: Workflow
    applied: bool
    renamed: dict[str, str] = field(default_factory=dict)
    conflicts: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"workflow": self.workflow.to_dict(), "applied": self.applied, "renamed": self.renamed,
                "conflicts": self.conflicts, "disconnected": [c["connection"] for c in self.conflicts]
                if self.applied else []}


def apply_subgraph_interface(workflow: Workflow, def_id: str, interface: list[dict], nodes, types,
                             on_conflict: str = "reject") -> SubgraphInterfaceChange:
    """Change a definition's interface, updating every instance and the group nodes inside.

    Renames rewrite connections; removed ports, kind changes and incompatible retypes are
    conflicts (``on_conflict="disconnect"`` drops those connections, ``"reject"`` changes nothing).
    """
    if on_conflict not in ("reject", "disconnect"):
        raise ValueError("on_conflict must be 'reject' or 'disconnect'")
    w = workflow.model_copy(deep=True)
    defn = w.subgraphs.get(def_id)
    if defn is None:
        raise SubgraphError(f"unknown subgraph definition '{def_id}'")
    old, _ = interface_of(defn)
    new, errs = parse_interface(interface, None, lambda t: t in types)
    if errs:
        raise InterfaceError("; ".join(errs))
    new_by_id = {p.id: p for p in new}
    new_by_name = {(p.direction, p.name): p for p in new}
    renamed: dict[tuple[str, str], str] = {}
    gone: dict[tuple[str, str], str] = {}
    for p in old:
        q = new_by_id.get(p.id)
        if q is None:
            gone[(p.direction, p.name)] = "removed"
        elif (q.kind, q.direction) != (p.kind, p.direction):
            gone[(p.direction, p.name)] = "kind_changed"
        elif q.name != p.name:
            renamed[(p.direction, p.name)] = q.name
    defn.interface = [p.to_dict() for p in new]
    conflicts: list[dict] = []

    def check(conn: Connection, container: str | None, direction: str, port_ref: PortRef, outer: bool) -> bool:
        """Rename in place; return False when the connection is a conflict."""
        key = (direction, port_ref.port)
        if key in gone:
            conflicts.append({"connection": conn.key, "port": port_ref.port, "reason": gone[key],
                              "message": f"port '{port_ref.port}' was {gone[key].replace('_', ' ')}"})
            return False
        if key in renamed:
            port_ref.port = renamed[key]
        spec = new_by_name.get((direction, port_ref.port))
        if spec is None or spec.kind != "data":
            return True
        g = _graph(w, container)
        by = {n.id: n for n in g.nodes}
        # the other end of the connection and the direction of the value
        if port_ref is conn.target:
            okind, otype = port_info(w, container, by.get(conn.source.node), conn.source.port, "out", nodes)
            src_t, dst_t = otype, spec.type
        else:
            okind, otype = port_info(w, container, by.get(conn.target.node), conn.target.port, "in", nodes)
            src_t, dst_t = spec.type, otype
        if okind == "data" and src_t and dst_t:
            other = conn.source if port_ref is conn.target else conn.target
            bound = _generic_bound(by.get(other.node), other.port, "out" if port_ref is conn.target else "in", nodes)
            # a generic port can bind to the new type when that type fits under its bound
            reason = types.check(src_t, dst_t, {}, {})
            if reason and bound is not None and types.check(spec.type, bound, {}, {}) is None:
                reason = None
            if reason:
                conflicts.append({"connection": conn.key, "port": port_ref.port, "reason": "retyped",
                                  "message": reason})
                return False
        return True

    for container, g in _all_graphs(w):
        inst_ids = {n.id for n in g.nodes if n.type == SUBGRAPH and n.subgraph == def_id}
        gi = {n.id for n in g.nodes if n.type == GROUP_INPUT} if container == def_id else set()
        go = {n.id for n in g.nodes if n.type == GROUP_OUTPUT} if container == def_id else set()
        keep = []
        for c in g.connections:
            ok = True
            if c.target.node in inst_ids:
                ok = check(c, container, "in", c.target, True) and ok
            if c.source.node in inst_ids:
                ok = check(c, container, "out", c.source, True) and ok
            if c.source.node in gi:
                ok = check(c, container, "in", c.source, False) and ok
            if c.target.node in go:
                ok = check(c, container, "out", c.target, False) and ok
            if ok:
                keep.append(c)
        g.connections = keep
    names = {f"{d}:{o}": n for (d, o), n in renamed.items()}
    if conflicts and on_conflict == "reject":
        return SubgraphInterfaceChange(workflow, False, names, conflicts)
    return SubgraphInterfaceChange(w, True, names, conflicts)


def definition_issues(workflow: Workflow, nodes, types) -> list[Issue]:
    """Problems of the definitions themselves: interface types and boundary connections.

    Flattening checks values end to end (outer producer to inner consumer); this also enforces
    the declared interface types on both sides of every Group Input/Output connection.
    """
    issues: list[Issue] = []
    used = {n.subgraph for _, g in _all_graphs(workflow) for n in g.nodes if n.type == SUBGRAPH}
    for def_id, defn in workflow.subgraphs.items():
        sev = "error" if def_id in used else "warning"
        ports, errs = parse_interface(defn.interface, None, lambda t: t in types)
        for e in errs:
            issues.append(Issue(sev, "invalid_interface", f"subgraph '{defn.name}': {e}", subgraph=def_id))
        by = {n.id: n for n in defn.nodes}
        for c in defn.connections:
            s, d = by.get(c.source.node), by.get(c.target.node)
            if s is None or d is None or not ({s.type, d.type} & {GROUP_INPUT, GROUP_OUTPUT, SUBGRAPH}):
                continue  # ordinary connections are checked on the flattened graph
            sk, st = port_info(workflow, def_id, s, c.source.port, "out", nodes)
            dk, dt = port_info(workflow, def_id, d, c.target.port, "in", nodes)
            if sk is None or dk is None:
                continue  # unknown ports are reported by flatten / flat validation
            reason = None
            if sk != dk:
                reason = f"cannot connect a {sk} port to a {dk} port"
            elif sk == "data" and st and dt:
                reason = types.check(st, dt, {}, {})
            if reason:
                issues.append(Issue(sev, "incompatible_connection", f"subgraph '{defn.name}': {reason}",
                                    connection=c.key, port=c.target.port, subgraph=def_id))
    return issues
