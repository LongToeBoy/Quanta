"""Port and parameter declarations."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

PARAMETER_TYPES = frozenset({"float", "int", "bool", "string", "text", "choice", "file", "directory", "secret",
                             "json", "type"})
JSON_LIMIT = 1_000_000  # characters of serialized JSON in one parameter


class ParameterError(ValueError):
    pass


@dataclass(frozen=True)
class Input:
    type: str
    description: str = ""
    optional: bool = False
    constraints: dict = field(default_factory=dict)
    display_name: str | None = None

    def describe(self, name: str) -> dict:
        return {"name": name, "display_name": self.display_name or name, "type": self.type,
                "description": self.description, "optional": self.optional, "constraints": dict(self.constraints)}


@dataclass(frozen=True)
class Output:
    type: str
    description: str = ""
    constraints: dict = field(default_factory=dict)
    display_name: str | None = None

    def describe(self, name: str) -> dict:
        return {"name": name, "display_name": self.display_name or name, "type": self.type,
                "description": self.description, "constraints": dict(self.constraints)}


@dataclass(frozen=True)
class EventInput:
    """A named event (control) input. Each arriving event activates the node with ``ctx.event`` set."""

    description: str = ""
    display_name: str | None = None

    def describe(self, name: str) -> dict:
        return {"name": name, "display_name": self.display_name or name, "description": self.description}


@dataclass(frozen=True)
class EventOutput:
    """A named event (control) output, fired with ``ctx.fire(name, payload)``."""

    description: str = ""
    display_name: str | None = None

    def describe(self, name: str) -> dict:
        return {"name": name, "display_name": self.display_name or name, "description": self.description}


CONTROL_INPUTS = {"@exec": "Execution trigger", "@publish": "Publication trigger"}
CONTROL_OUTPUTS = {"@done": "Fires after outputs are published", "@error": "Fires when an activation fails"}
AUTO_POLICIES = ("all_new", "any_new", "once", "never")
BUSY_POLICIES = ("queue", "drop", "latest", "parallel")


@dataclass(frozen=True)
class Parameter:
    """Declarative node configuration. ``control`` is a UI hint ("slider", "multiline", "code").

    ``language`` names the syntax of a ``control="code"`` text parameter (e.g. "python").
    """

    type: str
    default: Any = None
    description: str = ""
    display_name: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    choices: tuple | None = None
    unit: str | None = None
    control: str | None = None
    language: str | None = None
    required: bool = False
    runtime_mutable: bool = False

    def __post_init__(self) -> None:
        if self.type not in PARAMETER_TYPES:
            raise ParameterError(f"unknown parameter type '{self.type}' (expected one of {sorted(PARAMETER_TYPES)})")
        if self.type == "choice" and not self.choices:
            raise ParameterError("choice parameters need 'choices'")
        if self.choices is not None and not isinstance(self.choices, tuple):
            object.__setattr__(self, "choices", tuple(self.choices))
        if self.default is not None:
            self.validate(self.default)

    def validate(self, value: Any) -> Any:
        """Return the normalised value or raise ParameterError."""
        if value is None:
            if self.required:
                raise ParameterError("value is required")
            return None
        t = self.type
        if t == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ParameterError(f"expected a number, got {type(value).__name__}")
            value = float(value)
            if not math.isfinite(value):
                raise ParameterError("value must be finite")
        elif t == "int":
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ParameterError(f"expected an integer, got {type(value).__name__}")
        elif t == "bool":
            if not isinstance(value, bool):
                raise ParameterError(f"expected a boolean, got {type(value).__name__}")
        elif t == "choice":
            if value not in self.choices:
                raise ParameterError(f"{value!r} is not one of {list(self.choices)}")
        elif t == "json":
            import json
            try:
                text = json.dumps(value, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ParameterError(f"expected a JSON value: {exc}") from None
            if len(text) > JSON_LIMIT:
                raise ParameterError(f"JSON value is larger than {JSON_LIMIT} characters")
            stack = [value]
            while stack:  # json.dumps silently turns int/float/bool/None keys into strings
                v = stack.pop()
                if isinstance(v, dict):
                    bad = next((k for k in v if not isinstance(k, str)), None)
                    if bad is not None:
                        raise ParameterError(f"expected a JSON value: object key {bad!r} is not a string")
                    stack.extend(v.values())
                elif isinstance(v, (list, tuple)):
                    stack.extend(v)
            return json.loads(text)  # a plain copy: lists, dicts, str, int, float, bool, None
        elif not isinstance(value, str):
            raise ParameterError(f"expected a string, got {type(value).__name__}")
        if t in ("float", "int"):
            if self.minimum is not None and value < self.minimum:
                raise ParameterError(f"{value} is below the minimum {self.minimum}")
            if self.maximum is not None and value > self.maximum:
                raise ParameterError(f"{value} is above the maximum {self.maximum}")
        return value

    def describe(self, name: str) -> dict:
        return {"name": name, "display_name": self.display_name or name, "type": self.type,
                "default": self.default, "description": self.description, "minimum": self.minimum,
                "maximum": self.maximum, "step": self.step,
                "choices": list(self.choices) if self.choices else None, "unit": self.unit,
                "control": self.control, "language": self.language, "required": self.required, "runtime_mutable": self.runtime_mutable}
