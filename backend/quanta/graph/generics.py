"""Binding of generic (``$T``) port types per node instance. See ``quanta.sdk.generics``."""
from __future__ import annotations

from dataclasses import dataclass, field

from quanta.graph.issues import Issue
from quanta.graph.model import Workflow
from quanta.sdk.generics import ANY, var_name
from quanta.sdk.node import Node
from quanta.sdk.ports import CONTROL_INPUTS, CONTROL_OUTPUTS
from quanta.types.registry import TypeRegistry


@dataclass
class Resolution:
    classes: dict[str, type[Node]] = field(default_factory=dict)  # node id -> class with concrete ports
    interface_errors: dict[str, list[str]] = field(default_factory=dict)
    bindings: dict[str, dict[str, str]] = field(default_factory=dict)  # generic nodes only
    issues: list[Issue] = field(default_factory=list)

    def port_types(self) -> dict[str, dict[str, str]]:
        """node id -> {"in:<port>"/"out:<port>": type} for ports whose type was a variable."""
        out: dict[str, dict[str, str]] = {}
        for nid in self.bindings:
            cls = self.classes[nid]
            generic = getattr(cls, "_generic", None)
            if generic is None:
                continue
            m = {}
            for side, decl, now in (("in", generic.inputs, cls.inputs), ("out", generic.outputs, cls.outputs)):
                for name, p in decl.items():
                    if var_name(p.type) is not None:
                        m[f"{side}:{name}"] = now[name].type
            out[nid] = m
        return out


def join(types: TypeRegistry, a: str, b: str) -> str:
    """Nearest common ancestor (core.any when there is none)."""
    if a == b:
        return a
    la = [a, *types.ancestors(a)]
    lb = {b, *types.ancestors(b)}
    return next((t for t in la if t in lb), ANY)


def _most_specific(types: TypeRegistry, cands: list[str]) -> str:
    for c in cands:
        if all(types.check(c, o) is None for o in cands):
            return c
    return cands[0]


def resolve_classes(workflow: Workflow, nodes, types: TypeRegistry) -> Resolution:
    """Resolve every node's class (dynamic interface, then generic binding). ``workflow`` must
    already be flat (no subgraph instances)."""
    res = Resolution()
    base: dict[str, type[Node]] = {}
    for inst in workflow.nodes:
        cls, errs = nodes.resolve(inst)
        if errs:
            res.interface_errors[inst.id] = errs
        if cls is not None:
            base[inst.id] = cls
    generic = {nid: c for nid, c in base.items() if c.type_vars}
    if not generic:
        res.classes = base
        return res
    by_id = {n.id: n for n in workflow.nodes}

    fixed: dict[str, dict[str, str]] = {}
    for nid, cls in generic.items():
        fixed[nid] = {}
        for v, tv in cls.type_vars.items():
            if tv.parameter is None:
                continue
            spec = cls.parameters[tv.parameter]
            val = by_id[nid].parameters.get(tv.parameter, spec.default)
            if not val or val == "auto":
                continue
            if val not in types:
                res.issues.append(Issue("error", "invalid_parameter",
                                        f"parameter '{tv.parameter}': unknown type '{val}'", node=nid))
            elif tv.bound != ANY and types.check(val, tv.bound) is not None:
                res.issues.append(Issue("error", "invalid_parameter",
                                        f"parameter '{tv.parameter}': '{val}' is not a '{tv.bound}'", node=nid))
            else:
                fixed[nid][v] = val

    edges = []
    for c in workflow.connections:
        s, d = base.get(c.source.node), base.get(c.target.node)
        if s is None or d is None or c.source.port in CONTROL_OUTPUTS or c.target.port in CONTROL_INPUTS:
            continue
        if c.source.port in s.outputs and c.target.port in d.inputs:
            edges.append((c.source.node, c.source.port, c.target.node, c.target.port))

    def solve(pinned: dict[str, dict[str, str]], use_bounds: bool) -> dict[str, dict[str, str]]:
        bindings = {nid: dict(pinned[nid]) for nid in generic}

        def ptype(nid: str, side: str, port: str) -> str | None:
            """The port's type so far: concrete, bound, or (second pass only, for a still-unbound
            variable) its bound when that says more than core.any."""
            cls = base[nid]
            t = (cls.outputs if side == "out" else cls.inputs)[port].type
            v = var_name(t)
            if v is None:
                return t
            got = bindings.get(nid, {}).get(v)
            if got is None and use_bounds and cls.type_vars[v].bound != ANY:
                return cls.type_vars[v].bound
            return got

        for _ in range(len(generic) * 2 + 4):
            fwd: dict[tuple[str, str], list[str]] = {}
            back: dict[tuple[str, str], list[str]] = {}
            for sn, sp, dn, dp in edges:
                st, dt = ptype(sn, "out", sp), ptype(dn, "in", dp)
                dv = var_name(base[dn].inputs[dp].type) if dn in generic else None
                sv = var_name(base[sn].outputs[sp].type) if sn in generic else None
                if dv and st is not None and dv not in pinned[dn]:
                    fwd.setdefault((dn, dv), []).append(st)
                if sv and dt is not None and dt != ANY and sv not in pinned[sn]:
                    back.setdefault((sn, sv), []).append(dt)
            new = {nid: dict(pinned[nid]) for nid in generic}
            for (nid, v), ts in fwd.items():
                t = ts[0]
                for o in ts[1:]:
                    t = join(types, t, o)
                new[nid][v] = t
            for (nid, v), ts in back.items():
                if v not in new[nid]:
                    new[nid][v] = _most_specific(types, ts)
            if new == bindings:
                break
            bindings = new
        return bindings

    # Pass 1 uses only concrete evidence, so a cycle is not widened by a bound guessed too early.
    # Pass 2 pins those results and lets still-unbound variables learn from neighbours' bounds.
    bindings = solve(fixed, use_bounds=False)
    bindings = solve(bindings, use_bounds=True)

    res.classes = dict(base)
    for nid, cls in generic.items():
        b = dict(bindings.get(nid, {}))
        for v, tv in cls.type_vars.items():
            t = b.get(v)
            if t is None:
                b[v] = tv.bound
            elif tv.bound != ANY and types.check(t, tv.bound) is not None:
                res.issues.append(Issue("error", "type_variable",
                                        f"type variable ${v} resolved to '{t}', which is not a '{tv.bound}'", node=nid))
                b[v] = tv.bound
        res.bindings[nid] = b
        res.classes[nid] = cls.bind(b)
    return res
