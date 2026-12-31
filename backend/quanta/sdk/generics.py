"""Type variables for generic ports.

A port whose type is ``"$T"`` refers to ``type_vars["T"]`` of its node class. Validation binds
every variable per node instance, from (in order of precedence):

1. the node's ``parameter`` (a ``Parameter("type")``), when it is set to a registered type;
2. the types of the outputs connected to the node's ``$T`` inputs (their nearest common
   ancestor, e.g. ``core.int`` and ``core.float`` give ``core.number``);
3. the types of the inputs that the node's ``$T`` outputs feed (the most specific one);
4. the variable's ``bound``.

After binding, the node behaves exactly like a node declared with those concrete types: the
same connection rules apply and the engine validates produced values against them. Nothing is
converted.
"""
from __future__ import annotations

from dataclasses import dataclass

ANY = "core.any"


@dataclass(frozen=True)
class TypeVar:
    bound: str = ANY
    parameter: str | None = None
    description: str = ""

    def describe(self, name: str) -> dict:
        return {"name": name, "bound": self.bound, "parameter": self.parameter, "description": self.description}


def var_name(type_id: str | None) -> str | None:
    """'T' for '$T', else None."""
    return type_id[1:] if isinstance(type_id, str) and type_id.startswith("$") else None
