from __future__ import annotations

from quanta.sdk import NodeError, Parameter, TypeVar

ITEM = {"T": TypeVar(parameter="item_type",
                     description="the item type: set it, or leave auto to take it from the connected input")}
ITEM_TYPE = Parameter("type", default="", display_name="Item type",
                      description="type of the published item; empty = from the connected input")
MAX_ITEMS = 1_000_000


def as_list(v, name: str = "list") -> list:
    """A new list with the items of ``v`` (a list or tuple)."""
    if not isinstance(v, (list, tuple)):
        raise NodeError(f"'{name}' must be a list, got {type(v).__name__}")
    return list(v)


def as_dict(v, name: str = "dict") -> dict:
    if not isinstance(v, dict):
        raise NodeError(f"'{name}' must be a dict, got {type(v).__name__}")
    return dict(v)


def as_int(v, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise NodeError(f"'{name}' must be an integer, got {type(v).__name__}")
    return v


def pick(inputs: dict, params: dict, name: str):
    """The data input ``name`` when it has a value, else the parameter of the same name."""
    return inputs[name] if name in inputs else params[name]
