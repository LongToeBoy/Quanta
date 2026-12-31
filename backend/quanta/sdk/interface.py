"""Per-instance (dynamic) node interfaces.

A node class opts in with ``dynamic_interface`` (which port categories an instance may define).
An instance then carries ``interface``: a list of port records saved with the workflow::

    {"id": "p1", "name": "x", "kind": "data", "direction": "in", "type": "core.float",
     "optional": false, "constraints": {}, "description": ""}

For every category the class marks as dynamic, the instance ports replace the class-declared
ports (which act as the default interface). Connections keep referring to ports by name; the
stable ``id`` lets editors tell a rename (same id, new name) from a remove + add.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from quanta.sdk.ports import EventInput, EventOutput, Input, Output

PORT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PORT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
CATEGORIES = ("inputs", "outputs", "event_inputs", "event_outputs")
MAX_PORTS = 64


class InterfaceError(ValueError):
    pass


def category(kind: str, direction: str) -> str:
    return ("" if kind == "data" else "event_") + ("inputs" if direction == "in" else "outputs")


@dataclass(frozen=True)
class PortSpec:
    id: str
    name: str
    kind: str = "data"  # data | event
    direction: str = "in"  # in | out
    type: str | None = None
    optional: bool = False
    constraints: dict = field(default_factory=dict)
    description: str = ""
    display_name: str | None = None

    @property
    def category(self) -> str:
        return category(self.kind, self.direction)

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"id": self.id, "name": self.name, "kind": self.kind, "direction": self.direction}
        if self.kind == "data":
            d["type"] = self.type
            if self.direction == "in":
                d["optional"] = self.optional
            d["constraints"] = dict(self.constraints)
        d["description"] = self.description
        if self.display_name:
            d["display_name"] = self.display_name
        return d

    def declaration(self):
        if self.kind == "event":
            klass = EventInput if self.direction == "in" else EventOutput
            return klass(description=self.description, display_name=self.display_name)
        if self.direction == "in":
            return Input(self.type or "core.any", self.description, self.optional, dict(self.constraints),
                         self.display_name)
        return Output(self.type or "core.any", self.description, dict(self.constraints), self.display_name)


def parse_interface(raw: Any, allowed: dict[str, bool] | None = None,
                    known_type=None) -> tuple[list[PortSpec], list[str]]:
    """Parse saved port records. Returns (ports, errors); invalid records are skipped.

    ``allowed`` maps category -> bool (the class's ``dynamic_interface``); ``known_type`` is an
    optional predicate for data port types.
    """
    errs: list[str] = []
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["interface must be a list of ports"]
    if len(raw) > MAX_PORTS:
        errs.append(f"interface has {len(raw)} ports (maximum {MAX_PORTS})")
    ports: list[PortSpec] = []
    ids: set[str] = set()
    names: dict[str, set[str]] = {"in": set(), "out": set()}
    for i, rec in enumerate(raw[:MAX_PORTS]):
        if not isinstance(rec, dict):
            errs.append(f"port #{i + 1} must be an object")
            continue
        name, pid = rec.get("name"), rec.get("id") or rec.get("name")
        kind, direction = rec.get("kind", "data"), rec.get("direction", "in")
        label = f"port '{name}'" if isinstance(name, str) else f"port #{i + 1}"
        if not isinstance(name, str) or not PORT_NAME_RE.match(name):
            errs.append(f"{label}: name must start with a letter or '_' and contain only letters, digits and '_'")
            continue
        if not isinstance(pid, str) or not PORT_ID_RE.match(pid):
            errs.append(f"{label}: invalid id {pid!r}")
            continue
        if pid in ids:
            errs.append(f"{label}: duplicate port id '{pid}'")
            continue
        if kind not in ("data", "event"):
            errs.append(f"{label}: kind must be 'data' or 'event'")
            continue
        if direction not in ("in", "out"):
            errs.append(f"{label}: direction must be 'in' or 'out'")
            continue
        if name in names[direction]:
            errs.append(f"{label}: duplicate {'input' if direction == 'in' else 'output'} name")
            continue
        cat = category(kind, direction)
        if allowed is not None and not allowed.get(cat):
            errs.append(f"{label}: this node does not allow dynamic {cat.replace('_', ' ')}")
            continue
        ptype = rec.get("type", "core.any") if kind == "data" else None
        if kind == "data":
            if not isinstance(ptype, str) or (known_type is not None and not known_type(ptype)):
                errs.append(f"{label}: unknown type {ptype!r}")
                continue
        constraints = rec.get("constraints") or {}
        if not isinstance(constraints, dict):
            errs.append(f"{label}: constraints must be an object")
            continue
        optional = rec.get("optional", False)
        if not isinstance(optional, bool):
            errs.append(f"{label}: optional must be true or false")
            continue
        desc = rec.get("description", "")
        disp = rec.get("display_name")
        ids.add(pid)
        names[direction].add(name)
        ports.append(PortSpec(pid, name, kind, direction, ptype, optional if direction == "in" else False,
                              dict(constraints), desc if isinstance(desc, str) else "",
                              disp if isinstance(disp, str) and disp else None))
    return ports, errs


def default_interface(cls) -> list[dict]:
    """The class-declared ports of the dynamic categories, as interface records."""
    out = []
    allowed = getattr(cls, "dynamic_interface", {}) or {}
    for cat in CATEGORIES:
        if not allowed.get(cat):
            continue
        kind = "event" if cat.startswith("event") else "data"
        direction = "in" if cat.endswith("inputs") else "out"
        for name, decl in getattr(cls, cat).items():
            spec = PortSpec(name, name, kind, direction, getattr(decl, "type", None), getattr(decl, "optional", False),
                            dict(getattr(decl, "constraints", {}) or {}), decl.description, decl.display_name)
            out.append(spec.to_dict())
    return out


def interface_key(ports: Iterable[PortSpec]) -> str:
    blob = json.dumps([p.to_dict() for p in ports], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
