"""Registry of node definitions."""
from __future__ import annotations

from dataclasses import dataclass

from quanta.sdk.generics import var_name
from quanta.sdk.interface import InterfaceError, parse_interface
from quanta.sdk.node import Node
from quanta.sdk.ports import ParameterError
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
        self._aliases: dict[str, str] = {}  # former identifier -> current identifier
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
                t = getattr(port, "type", None)
                if var_name(t) is None and t not in self.types:
                    errs.append(f"port '{name}' uses unknown type '{t}'")
        for v, tv in (cls.type_vars or {}).items():
            if getattr(tv, "bound", None) not in self.types:
                errs.append(f"type variable '{v}' has unknown bound '{getattr(tv, 'bound', None)}'")
        if cls.identifier in self._entries:
            errs.append(f"'{cls.identifier}' is already registered by '{self._entries[cls.identifier].owner}'")
        for a in cls.aliases or ():
            if a in self._aliases and self._aliases[a] != cls.identifier:
                errs.append(f"alias '{a}' is already claimed by '{self._aliases[a]}'")
        return errs

    def register(self, cls: type[Node], owner: str = "core") -> None:
        errs = self.check(cls, owner)
        if errs:
            raise RegistrationError(f"cannot register {getattr(cls, 'identifier', cls)!r}: " + "; ".join(errs))
        self._entries[cls.identifier] = NodeEntry(cls, owner)
        for a in cls.aliases or ():
            self._aliases[a] = cls.identifier

    def unregister_owner(self, owner: str) -> None:
        if owner == "core":
            raise RegistrationError("core node types cannot be unregistered")
        self._entries = {k: e for k, e in self._entries.items() if e.owner != owner}
        self._aliases = {a: t for a, t in self._aliases.items() if t in self._entries}

    def canonical(self, identifier: str) -> str:
        """The current identifier for ``identifier`` (itself unless it is an alias of another node).
        A registered node always wins over an alias of the same name."""
        if identifier in self._entries:
            return identifier
        return self._aliases.get(identifier, identifier)

    def get(self, identifier: str) -> type[Node] | None:
        e = self._entries.get(self.canonical(identifier))
        return e.cls if e else None

    def aliases(self) -> dict[str, str]:
        return {a: t for a, t in self._aliases.items() if a not in self._entries}

    def normalize(self, workflow) -> int:
        """Rewrite aliased node types to their current identifiers (applying ``migrate``), in the
        workflow and all subgraph definitions. Requirements on extensions that no longer provide
        any node of the workflow and are not installed are dropped. Returns the number of nodes
        rewritten. A ``migrate`` that raises ``ParameterError`` leaves the instance unchanged.

        Migration only rewrites the type and parameters; port names of an aliased class must stay
        the same, since connections refer to them."""
        changed = 0
        insts = [*workflow.nodes, *(n for d in workflow.subgraphs.values() for n in d.nodes)]
        for inst in insts:
            new = self.canonical(inst.type)
            if new == inst.type:
                continue
            cls = self._entries[new].cls
            try:
                params = cls.migrate(inst.type, dict(inst.parameters))
            except ParameterError:
                continue  # left as is; validation reports it (migration_failed)
            inst.parameters = dict(params)
            inst.type, inst.version = new, cls.version
            changed += 1
        if changed:
            owners = {e.owner for e in self._entries.values()}
            used = {t.type for t in insts}
            for graph in (workflow, *workflow.subgraphs.values()):
                reqs = graph.requirements.extensions
                for ext in list(reqs):
                    if ext not in owners and not any(u.startswith(ext + ".") for u in used):
                        del reqs[ext]
        return changed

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
        tvars = cls.type_vars  # a generic class's instance ports may use its type variables ("$T")
        ports, errs = parse_interface(raw, cls.dynamic_interface,
                                      lambda t: t in self.types or (t.startswith("$") and t[1:] in tvars))
        if errs:
            return cls, errs
        try:
            return cls.specialize(ports), []
        except InterfaceError as exc:
            return cls, [str(exc)]

    def instance_class(self, inst) -> type[Node] | None:
        return self.resolve(inst)[0]

    def owner(self, identifier: str) -> str | None:
        e = self._entries.get(self.canonical(identifier))
        return e.owner if e else None

    def __contains__(self, identifier: str) -> bool:
        return self.canonical(identifier) in self._entries

    def all(self) -> list[NodeEntry]:
        return list(self._entries.values())

    def describe_all(self) -> list[dict]:
        return [{**e.cls.describe(), "extension": e.owner} for e in self._entries.values()]
