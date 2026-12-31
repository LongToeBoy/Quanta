"""Base class for node definitions."""
from __future__ import annotations

import re
from typing import Any, ClassVar, Mapping

from quanta.sdk.ports import Input, Output, Parameter, ParameterError

IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_\-]*(\.[a-z][a-z0-9_\-]*)+$")


class NodeError(Exception):
    """Raise from a node to report a user-facing failure (no traceback noise needed)."""


class Node:
    identifier: ClassVar[str] = ""
    display_name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    category: ClassVar[str] = "Uncategorized"
    version: ClassVar[str] = "1.0.0"

    inputs: ClassVar[dict[str, Input]] = {}
    outputs: ClassVar[dict[str, Output]] = {}
    # Class attribute = schema. On instances, ``self.parameters`` holds the validated values.
    parameters: ClassVar[dict[str, Parameter]] = {}

    stateful: ClassVar[bool] = False
    deterministic: ClassVar[bool] = True
    cacheable: ClassVar[bool] = False
    side_effects: ClassVar[bool] = False
    state_boundary: ClassVar[bool] = False
    run_in_thread: ClassVar[bool] = True
    resources: ClassVar[dict[str, Any]] = {}

    def __init__(self, parameters: Mapping[str, Any] | None = None, *, instance_id: str | None = None) -> None:
        self.instance_id = instance_id
        self.parameters = type(self).resolve_parameters(parameters or {})  # type: ignore[misc]

    # ----- lifecycle hooks (each may be sync or async) -----
    def setup(self, context) -> Any:
        return None

    def process(self, inputs: dict[str, Any], context) -> Any:
        raise NotImplementedError

    def emit(self, context) -> Any:
        """State-boundary nodes: return outputs from held state at the start of a tick."""
        raise NotImplementedError

    def reset(self) -> None:
        return None

    def cancel(self) -> None:
        return None

    def teardown(self, context) -> Any:
        return None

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
        if cls.process is Node.process:
            errs.append("process() is not implemented")
        if cls.state_boundary and cls.emit is Node.emit:
            errs.append("state_boundary nodes must implement emit()")
        for kind, ports, klass in (("input", cls.inputs, Input), ("output", cls.outputs, Output)):
            for name, port in ports.items():
                if not isinstance(port, klass):
                    errs.append(f"{kind} '{name}' must be a {klass.__name__}")
        for name, p in cls.parameters.items():
            if not isinstance(p, Parameter):
                errs.append(f"parameter '{name}' must be a Parameter")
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
            "parameters": [p.describe(n) for n, p in cls.parameters.items()],
            "flags": {"stateful": cls.stateful, "deterministic": cls.deterministic, "cacheable": cls.cacheable,
                      "side_effects": cls.side_effects, "state_boundary": cls.state_boundary},
            "resources": dict(cls.resources),
        }
