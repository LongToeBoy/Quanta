"""Registry of node definitions."""
from __future__ import annotations

from dataclasses import dataclass

from quanta.sdk.interface import InterfaceError, parse_interface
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
        from quanta.registry.core_nodes import CORE_NODES
        for cls in CORE_NODES:
            self.register(cls, "core")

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
        if owner == "core":
            raise RegistrationError("core node types cannot be unregistered")
        self._entries = {k: e for k, e in self._entries.items() if e.owner != owner}

    def get(self, identifier: str) -> type[Node] | None:
        e = self._entries.get(identifier)
        return e.cls if e else None

    def resolve(self, inst) -> tuple[type[Node] | None, list[str]]:
        """The class for a workflow node instance (specialized when it carries an interface).

        Returns (class or None when the type is not installed, interface errors).
        """
        cls = self.get(inst.type)
        if cls is None:
            return None, []
        raw = getattr(inst, "interface", None)
        if raw is None:
            return cls, []
        if not cls.dynamic_interface:
            return cls, [f"'{inst.type}' has a fixed interface; the saved interface is ignored"]
        ports, errs = parse_interface(raw, cls.dynamic_interface, lambda t: t in self.types)
        if errs:
            return cls, errs
        try:
            return cls.specialize(ports), []
        except InterfaceError as exc:
            return cls, [str(exc)]

    def instance_class(self, inst) -> type[Node] | None:
        return self.resolve(inst)[0]

    def owner(self, identifier: str) -> str | None:
        e = self._entries.get(identifier)
        return e.owner if e else None

    def __contains__(self, identifier: str) -> bool:
        return identifier in self._entries

    def all(self) -> list[NodeEntry]:
        return list(self._entries.values())

    def describe_all(self) -> list[dict]:
        return [{**e.cls.describe(), "extension": e.owner} for e in self._entries.values()]
