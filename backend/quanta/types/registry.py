"""Extensible type registry."""
from __future__ import annotations

import reprlib
from dataclasses import dataclass, field
from typing import Any, Callable

ANY = "core.any"


def _array_summary(x: Any) -> str | None:
    """A one-line summary of a large array-like (shape and dtype), or None for anything else."""
    shape, dtype = getattr(x, "shape", None), getattr(x, "dtype", None)
    if shape is None or dtype is None or callable(shape) or not isinstance(shape, tuple):
        return None
    n = 1
    for d in shape:
        n *= int(d)
    return f"<{type(x).__name__} {shape} {dtype}>" if n > 16 else None


class _BoundedRepr(reprlib.Repr):
    """repr() that never walks a whole container: a list of 1000 arrays is summarized from its first few
    items, and an array-like inside a container is shown as its shape and dtype, not its elements."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.maxlevel, self.maxlist, self.maxtuple, self.maxdict, self.maxset = 3, 12, 12, 12, 12
        self.maxstring = self.maxother = limit

    def repr_instance(self, x: Any, level: int) -> str:
        return _array_summary(x) or super().repr_instance(x, level)


def bounded_repr(value: Any, limit: int = 200) -> str:
    """``repr(value)`` cut to about ``limit`` characters, built without formatting what it will discard."""
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        text = _BoundedRepr(limit).repr(value)
    else:
        text = _array_summary(value) or repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


class TypeRegistryError(Exception):
    pass


@dataclass
class TypeDef:
    id: str
    display_name: str
    color: str = "#9aa0a6"
    description: str = ""
    parent: str | None = None
    validator: Callable[[Any], bool] | None = None
    constraint_checker: Callable[[dict, dict], str | None] | None = None
    metadata: Callable[[Any], dict] | None = None
    preview: Callable[[Any], dict] | None = None
    serialize: Callable[[Any], Any] | None = None
    deserialize: Callable[[Any], Any] | None = None
    owner: str = "core"

    def describe(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "color": self.color,
            "description": self.description,
            "parent": self.parent,
            "owner": self.owner,
            "serializable": self.serialize is not None,
            "has_preview": self.preview is not None,
        }


@dataclass
class _Rule:
    source: str
    target: str
    owner: str


class TypeRegistry:
    def __init__(self) -> None:
        self._types: dict[str, TypeDef] = {}
        self._rules: dict[tuple[str, str], _Rule] = {}

    def register(self, typedef: TypeDef) -> None:
        if typedef.id in self._types:
            raise TypeRegistryError(f"type '{typedef.id}' is already registered by '{self._types[typedef.id].owner}'")
        if typedef.parent is not None and typedef.parent not in self._types:
            raise TypeRegistryError(f"type '{typedef.id}' has unknown parent '{typedef.parent}'")
        self._types[typedef.id] = typedef

    def add_compatibility(self, source: str, target: str, owner: str = "core") -> None:
        for t in (source, target):
            if t not in self._types:
                raise TypeRegistryError(f"compatibility rule references unknown type '{t}'")
        self._rules[(source, target)] = _Rule(source, target, owner)

    def set_preview(self, type_id: str, fn: Callable[[Any], dict]) -> None:
        self.get(type_id).preview = fn

    def unregister_owner(self, owner: str) -> None:
        self._rules = {k: r for k, r in self._rules.items() if r.owner != owner}
        self._types = {k: t for k, t in self._types.items() if t.owner != owner}

    def get(self, type_id: str) -> TypeDef:
        try:
            return self._types[type_id]
        except KeyError:
            raise TypeRegistryError(f"unknown type '{type_id}'") from None

    def __contains__(self, type_id: str) -> bool:
        return type_id in self._types

    def all(self) -> list[TypeDef]:
        return list(self._types.values())

    def ancestors(self, type_id: str) -> list[str]:
        out, cur = [], self._types.get(type_id)
        while cur is not None and cur.parent is not None:
            out.append(cur.parent)
            cur = self._types.get(cur.parent)
        return out

    def check(self, out_type: str, in_type: str, out_constraints: dict | None = None,
              in_constraints: dict | None = None) -> str | None:
        """Return None if an output of ``out_type`` may connect to ``in_type``, else a reason."""
        for t in (out_type, in_type):
            if t not in self._types:
                return f"unknown type '{t}'"
        if in_type == ANY:
            return None
        lineage = [out_type, *self.ancestors(out_type)]
        if in_type not in lineage and not any((t, in_type) in self._rules for t in lineage):
            return f"type '{out_type}' is not compatible with '{in_type}'"
        in_c = in_constraints or {}
        if not in_c:
            return None
        out_c = out_constraints or {}
        checker = self._types[in_type].constraint_checker
        if checker is not None:
            return checker(out_c, in_c)
        for key, want in in_c.items():
            if want is None or want == "*":
                continue
            if key not in out_c:
                return f"output does not declare constraint '{key}' required by input ({key}={want!r})"
            if out_c[key] != want:
                return f"constraint mismatch on '{key}': output {out_c[key]!r}, input requires {want!r}"
        return None

    def validate_value(self, type_id: str, value: Any) -> bool:
        td = self.get(type_id)
        cur: TypeDef | None = td
        while cur is not None:
            if cur.validator is not None:
                return bool(cur.validator(value))
            cur = self._types.get(cur.parent) if cur.parent else None
        return True

    def inspect(self, type_id: str, value: Any) -> dict:
        """Bounded metadata about a value, without importing any numerical library."""
        info: dict[str, Any] = {"type": type_id, "python_type": f"{type(value).__module__}.{type(value).__qualname__}"}
        for attr in ("shape", "dtype", "device"):
            v = getattr(value, attr, None)
            if v is not None and not callable(v):
                info[attr] = tuple(v) if attr == "shape" else str(v)
        if isinstance(value, (list, tuple, dict, str, bytes)):
            info["length"] = len(value)
        td = self._types.get(type_id)
        if td is not None and td.metadata is not None:
            try:
                info.update(td.metadata(value))
            except Exception as exc:  # metadata must never break execution
                info["metadata_error"] = repr(exc)
        return info

    def preview(self, type_id: str, value: Any, limit: int = 200) -> dict:
        td = self._types.get(type_id)
        if td is not None and td.preview is not None:
            try:
                return td.preview(value)
            except Exception as exc:
                return {"kind": "error", "text": repr(exc)}
        return {"kind": "text", "text": bounded_repr(value, limit)}

    def describe_all(self) -> dict:
        return {
            "types": [t.describe() for t in self._types.values()],
            "compatibility": [{"source": r.source, "target": r.target, "owner": r.owner} for r in self._rules.values()],
        }
