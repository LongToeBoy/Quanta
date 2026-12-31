"""Base class for node definitions."""
from __future__ import annotations

import re
from typing import Any, ClassVar, Mapping

from quanta.sdk.generics import TypeVar, var_name
from quanta.sdk.interface import CATEGORIES, InterfaceError, PortSpec, default_interface, interface_key
from quanta.sdk.ports import (AUTO_POLICIES, CONTROL_INPUTS, CONTROL_OUTPUTS, EventInput, EventOutput, Input,
                              Output, Parameter, ParameterError)

IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_\-]*(\.[a-z][a-z0-9_\-]*)+$")
PORT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class NodeError(Exception):
    """Raise from a node to report a user-facing failure."""


class Node:
    identifier: ClassVar[str] = ""
    display_name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    category: ClassVar[str] = "Uncategorized"
    version: ClassVar[str] = "1.0.0"

    inputs: ClassVar[dict[str, Input]] = {}
    outputs: ClassVar[dict[str, Output]] = {}
    event_inputs: ClassVar[dict[str, EventInput]] = {}
    event_outputs: ClassVar[dict[str, EventOutput]] = {}
    # Class attribute = schema. On instances, ``self.parameters`` holds the validated values.
    parameters: ClassVar[dict[str, Parameter]] = {}

    # Automatic execution policy when @exec is not connected (see docs/TIMING.md).
    # None = derived: "never" if the node declares event inputs, else "all_new" when data
    # inputs are connected, else "once".
    auto: ClassVar[str | None] = None
    stateful: ClassVar[bool] = False
    deterministic: ClassVar[bool] = True
    cacheable: ClassVar[bool] = False
    side_effects: ClassVar[bool] = False
    state_boundary: ClassVar[bool] = False
    concurrent_safe: ClassVar[bool] = False
    time_domain: ClassVar[str] = "realtime"  # sources only: "virtual" or "realtime"
    run_in_thread: ClassVar[bool] = True
    resources: ClassVar[dict[str, Any]] = {}
    # Port categories an instance may redefine, e.g. {"inputs": True, "outputs": True}.
    # For those categories the class-declared ports are only the default interface.
    dynamic_interface: ClassVar[dict[str, bool]] = {}
    # Runs user-supplied code: workflows using it need explicit trust before they execute.
    executes_code: ClassVar[bool] = False
    # Subgraph structure (instance, Group Input/Output): flattened away, never executed.
    structural: ClassVar[bool] = False
    # Set on classes produced by specialize(): the registered class and the instance ports.
    base_definition: ClassVar[type | None] = None
    interface_ports: ClassVar[tuple[PortSpec, ...]] = ()
    # Generic ports: a port typed "$T" uses type_vars["T"] (see quanta.sdk.generics).
    type_vars: ClassVar[dict[str, TypeVar]] = {}
    # Set on classes produced by bind(): variable -> concrete type.
    type_bindings: ClassVar[dict[str, str]] = {}
    # Former identifiers of this node (e.g. after moving it to another extension). Workflows
    # saved with an alias load as this node; see migrate().
    aliases: ClassVar[tuple[str, ...]] = ()
    # May call context.stream() to publish asynchronously after an activation returns (for
    # example while reading a device). Streaming nodes need realtime mode, like realtime sources.
    streaming: ClassVar[bool] = False
    # Declarative UI widget the editor and dashboard draw on the node, e.g.
    # {"kind": "slider", "parameter": "value", "event": "set"}: the widget shows parameter
    # ``parameter`` and, during a run, sends its new value as the payload of event input ``event``
    # (otherwise it edits the parameter). Purely presentational; see docs/VISUALIZATION.md.
    widget: ClassVar[dict | None] = None

    def __init__(self, parameters: Mapping[str, Any] | None = None, *, instance_id: str | None = None) -> None:
        self.instance_id = instance_id
        self.parameters = type(self).resolve_parameters(parameters or {})  # type: ignore[misc]

    # ----- lifecycle hooks (setup/process/teardown may be sync or async) -----
    def setup(self, context) -> Any:
        return None

    def process(self, inputs: dict[str, Any], context) -> Any:
        """One activation. Return a dict of (a subset of) outputs, or None."""
        return None

    async def generate(self, context) -> None:
        """Sources only: long-running loop calling ``await context.emit(...)``."""
        raise NotImplementedError

    def reset(self) -> None:
        return None

    def cancel(self) -> None:
        return None

    def teardown(self, context) -> Any:
        return None

    @classmethod
    def is_source(cls) -> bool:
        return cls.generate is not Node.generate

    @classmethod
    def needs_realtime(cls) -> bool:
        """Realtime sources and streaming nodes cannot run in deterministic mode."""
        return (cls.is_source() and cls.time_domain != "virtual") or cls.streaming

    # ----- dynamic interfaces -----
    @classmethod
    def specialize(cls, ports: list[PortSpec]) -> type["Node"]:
        """A subclass whose dynamic port categories hold ``ports`` (cached per interface)."""
        base = cls.base_definition or cls
        cache = base.__dict__.get("_specializations")
        if cache is None:
            cache = {}
            setattr(base, "_specializations", cache)
        key = interface_key(ports)
        hit = cache.get(key)
        if hit is not None:
            return hit
        allowed = base.dynamic_interface or {}
        decl: dict[str, dict] = {c: ({} if allowed.get(c) else dict(getattr(base, c))) for c in CATEGORIES}
        for p in ports:
            if not allowed.get(p.category):
                raise InterfaceError(f"'{base.identifier}' does not allow dynamic {p.category.replace('_', ' ')}")
            decl[p.category][p.name] = p.declaration()
        for a, b in (("inputs", "event_inputs"), ("outputs", "event_outputs")):
            clash = set(decl[a]) & set(decl[b])
            if clash:
                raise InterfaceError(f"port name(s) {sorted(clash)} used for both data and events")
        sub = type(base.__name__, (base,), {**decl, "base_definition": base, "interface_ports": tuple(ports),
                                             "__module__": base.__module__, "__qualname__": base.__qualname__,
                                             "__doc__": base.__doc__})
        if len(cache) > 512:
            cache.clear()
        cache[key] = sub
        return sub

    @classmethod
    def bind(cls, bindings: dict[str, str]) -> type["Node"]:
        """A subclass whose ``$T`` port types are replaced by ``bindings`` (cached)."""
        if not cls.type_vars:
            return cls
        full = {v: bindings.get(v, tv.bound) for v, tv in cls.type_vars.items()}
        cache = cls.__dict__.get("_bound")
        if cache is None:
            cache = {}
            setattr(cls, "_bound", cache)
        key = tuple(sorted(full.items()))
        hit = cache.get(key)
        if hit is not None:
            return hit

        def sub(ports: dict) -> dict:
            out = {}
            for name, p in ports.items():
                v = var_name(getattr(p, "type", None))
                out[name] = p if v is None else type(p)(**{**p.__dict__, "type": full.get(v, "core.any")})
            return out
        bound = type(cls.__name__, (cls,), {"inputs": sub(cls.inputs), "outputs": sub(cls.outputs),
                                             "type_bindings": full, "type_vars": {}, "_generic": cls,
                                             "__module__": cls.__module__, "__qualname__": cls.__qualname__,
                                             "__doc__": cls.__doc__})
        if len(cache) > 256:
            cache.clear()
        cache[key] = bound
        return bound

    @classmethod
    def migrate(cls, old_type: str, parameters: dict[str, Any]) -> dict[str, Any]:
        """Parameters for an instance saved under the alias ``old_type``. Default: unchanged."""
        return parameters

    @classmethod
    def template(cls, ports: list[PortSpec]) -> dict[str, Any] | None:
        """Optional: parameter values (e.g. starter code) matching an interface. None = no template."""
        return None

    @classmethod
    def has_template(cls) -> bool:
        return (cls.base_definition or cls).template.__func__ is not Node.template.__func__

    # ----- parameters -----
    @classmethod
    def resolve_parameters(cls, values: Mapping[str, Any]) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for name, spec in cls.parameters.items():
            raw = values.get(name, spec.default)
            try:
                resolved[name] = spec.validate(raw)
            except ParameterError as exc:
                raise ParameterError(f"parameter '{name}': {exc}") from None
        return resolved

    def set_parameter(self, name: str, value: Any) -> None:
        spec = type(self).parameters.get(name)
        if spec is None:
            raise ParameterError(f"unknown parameter '{name}'")
        if not spec.runtime_mutable:
            raise ParameterError(f"parameter '{name}' is not runtime-mutable")
        self.parameters[name] = spec.validate(value)  # type: ignore[index]

    # ----- introspection -----
    @classmethod
    def definition_errors(cls) -> list[str]:
        errs = []
        if not IDENTIFIER_RE.match(cls.identifier or ""):
            errs.append(f"identifier '{cls.identifier}' must be namespaced, lowercase, dot separated")
        if cls.process is Node.process and not cls.is_source():
            errs.append("process() is not implemented")
        if cls.auto is not None and cls.auto not in AUTO_POLICIES:
            errs.append(f"auto must be one of {AUTO_POLICIES}")
        if cls.time_domain not in ("virtual", "realtime"):
            errs.append("time_domain must be 'virtual' or 'realtime'")
        if cls.concurrent_safe and cls.stateful:
            errs.append("stateful nodes cannot be concurrent_safe")
        for kind, ports, klass in (("input", cls.inputs, Input), ("output", cls.outputs, Output),
                                   ("event input", cls.event_inputs, EventInput),
                                   ("event output", cls.event_outputs, EventOutput)):
            for name, port in ports.items():
                if not isinstance(port, klass):
                    errs.append(f"{kind} '{name}' must be a {klass.__name__}")
                if not PORT_RE.match(name):
                    errs.append(f"{kind} name '{name}' is invalid (names starting with '@' are reserved)")
        for a, b in ((cls.inputs, cls.event_inputs), (cls.outputs, cls.event_outputs)):
            for name in set(a) & set(b):
                errs.append(f"port name '{name}' is used for both data and events")
        for cat in cls.dynamic_interface or {}:
            if cat not in CATEGORIES:
                errs.append(f"dynamic_interface key '{cat}' must be one of {list(CATEGORIES)}")
        for name, p in cls.parameters.items():
            if not isinstance(p, Parameter):
                errs.append(f"parameter '{name}' must be a Parameter")
        for v, tv in (cls.type_vars or {}).items():
            if not isinstance(tv, TypeVar):
                errs.append(f"type variable '{v}' must be a TypeVar")
            elif tv.parameter is not None and getattr(cls.parameters.get(tv.parameter), "type", None) != "type":
                errs.append(f"type variable '{v}': parameter '{tv.parameter}' must be a Parameter('type')")
        for ports in (cls.inputs, cls.outputs):
            for name, port in ports.items():
                v = var_name(getattr(port, "type", None))
                if v is not None and v not in (cls.type_vars or {}):
                    errs.append(f"port '{name}' uses undeclared type variable '${v}'")
        for a in cls.aliases or ():
            if not IDENTIFIER_RE.match(a) or a == cls.identifier:
                errs.append(f"invalid alias '{a}'")
        return errs

    @classmethod
    def describe(cls) -> dict:
        return {
            "identifier": cls.identifier,
            "display_name": cls.display_name or cls.identifier.rsplit(".", 1)[-1],
            "description": cls.description or (cls.__doc__ or "").strip(),
            "category": cls.category,
            "version": cls.version,
            "inputs": [p.describe(n) for n, p in cls.inputs.items()],
            "outputs": [p.describe(n) for n, p in cls.outputs.items()],
            "event_inputs": [p.describe(n) for n, p in cls.event_inputs.items()],
            "event_outputs": [p.describe(n) for n, p in cls.event_outputs.items()],
            "control_inputs": [{"name": n, "description": d} for n, d in CONTROL_INPUTS.items()],
            "control_outputs": [{"name": n, "description": d} for n, d in CONTROL_OUTPUTS.items()],
            "parameters": [p.describe(n) for n, p in cls.parameters.items()],
            "flags": {"stateful": cls.stateful, "deterministic": cls.deterministic, "cacheable": cls.cacheable,
                      "side_effects": cls.side_effects, "state_boundary": cls.state_boundary,
                      "concurrent_safe": cls.concurrent_safe, "source": cls.is_source(),
                      "time_domain": cls.time_domain if cls.is_source() else None, "auto": cls.auto,
                      "streaming": cls.streaming,
                      "executes_code": cls.executes_code, "structural": cls.structural},
            "has_template": cls.has_template(),
            "dynamic_interface": {c: bool((cls.dynamic_interface or {}).get(c)) for c in CATEGORIES},
            "default_interface": default_interface(cls) if cls.dynamic_interface else None,
            "resources": dict(cls.resources),
            "type_vars": [tv.describe(v) for v, tv in (cls.type_vars or {}).items()],
            "aliases": list(cls.aliases or ()),
            "widget": dict(cls.widget) if cls.widget else None,
        }
