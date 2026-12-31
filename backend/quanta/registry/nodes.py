"""Registry of node definitions."""
from __future__ import annotations

from dataclasses import dataclass

from quanta.sdk.node import Node
from quanta.types.registry import TypeRegistry


class RegistrationError(Exception):
    pass


@dataclass
class NodeEntry:
    cls: type[Node]
    owner: str


class NodeRegistry:
    def __init__(self, types: TypeRegistry) -> None:
        self.types = types
        self._entries: dict[str, NodeEntry] = {}

    def check(self, cls: type, owner: str) -> list[str]:
        if not (isinstance(cls, type) and issubclass(cls, Node)):
            return [f"{cls!r} is not a Node subclass"]
        errs = cls.definition_errors()
        if owner != "core" and not cls.identifier.startswith(owner + "."):
            errs.append(f"identifier '{cls.identifier}' must start with the extension id '{owner}.'")
        if cls.identifier.startswith("core.") and owner != "core":
            errs.append("the 'core.' namespace is reserved")
        for ports in (cls.inputs, cls.outputs):
            for name, port in ports.items():
                if getattr(port, "type", None) not in self.types:
                    errs.append(f"port '{name}' uses unknown type '{getattr(port, 'type', None)}'")
        if cls.identifier in self._entries:
            errs.append(f"'{cls.identifier}' is already registered by '{self._entries[cls.identifier].owner}'")
        return errs

    def register(self, cls: type[Node], owner: str = "core") -> None:
        errs = self.check(cls, owner)
        if errs:
            raise RegistrationError(f"cannot register {getattr(cls, 'identifier', cls)!r}: " + "; ".join(errs))
        self._entries[cls.identifier] = NodeEntry(cls, owner)

    def unregister_owner(self, owner: str) -> None:
        self._entries = {k: e for k, e in self._entries.items() if e.owner != owner}

    def get(self, identifier: str) -> type[Node] | None:
        e = self._entries.get(identifier)
        return e.cls if e else None

    def owner(self, identifier: str) -> str | None:
        e = self._entries.get(identifier)
        return e.owner if e else None

    def __contains__(self, identifier: str) -> bool:
        return identifier in self._entries

    def all(self) -> list[NodeEntry]:
        return list(self._entries.values())

    def describe_all(self) -> list[dict]:
        return [{**e.cls.describe(), "extension": e.owner} for e in self._entries.values()]
