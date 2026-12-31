"""Safe JSON encoding of workflow values through the type registry.

``ValueCodec.encode`` turns a value into JSON-safe data; ``decode`` restores it. JSON-native
values (None, bool, int, str, finite floats, lists, string-keyed dictionaries) stay as they
are. Everything else is tagged:

* ``{"$f": "nan" | "inf" | "-inf"}`` for non-finite floats,
* ``{"$bytes": base64}`` for bytes,
* ``{"$map": [[key, value], ...]}`` for dictionaries with non-string keys or keys starting
  with ``$`` (so user data can never be mistaken for a tag),
* ``{"$type": type id, "value": ...}`` for values of a registered type with ``serialize``
  (the most specific matching type wins; a declared ``type_id`` is tried first).

Decoding only ever calls registered ``deserialize`` functions: nothing is imported or
unpickled from the data, so recordings and messages from untrusted sources are safe to load.
Live resources and values without a registered serializer raise ``CodecError``."""
from __future__ import annotations

import base64
import math
import numbers
from collections.abc import Mapping
from typing import Any

from quanta.types.registry import TypeRegistry, TypeRegistryError

MAX_DEPTH = 64


class CodecError(ValueError):
    pass


class ValueCodec:
    def __init__(self, types: TypeRegistry) -> None:
        self.types = types
        self._serializable: list | None = None

    # ----- encoding -----
    def encode(self, value: Any, type_id: str | None = None) -> Any:
        return self._enc(value, type_id, 0)

    def _candidates(self) -> list:
        if self._serializable is None:  # most specific (deepest) types first
            tds = [t for t in self.types.all() if t.serialize is not None and t.validator is not None]
            self._serializable = sorted(tds, key=lambda t: -len(self.types.ancestors(t.id)))
        return self._serializable

    def type_of(self, value: Any, type_id: str | None = None, search: bool = True):
        """The registered type that would serialize ``value`` (``type_id`` first; with
        ``search``, any matching type), or None."""
        if type_id and type_id in self.types:
            td = self.types.get(type_id)
            if td.serialize is not None and (td.validator is None or td.validator(value)):
                return td
        if not search:
            return None
        for td in self._candidates():
            try:
                if td.validator(value):
                    return td
            except Exception:
                continue
        return None

    def _enc(self, v: Any, type_id: str | None, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise CodecError("value is nested too deeply")
        if v is None or isinstance(v, (bool, str)):
            return v
        if isinstance(v, numbers.Integral):  # also NumPy integer scalars
            return int(v)
        if type(v).__name__ == "bool_":  # NumPy booleans
            return bool(v)
        if isinstance(v, numbers.Real) and not isinstance(v, float):
            v = float(v)
        if isinstance(v, float):
            if math.isfinite(v):
                return v
            return {"$f": "nan" if math.isnan(v) else ("inf" if v > 0 else "-inf")}
        if isinstance(v, (bytes, bytearray, memoryview)):
            return {"$bytes": base64.b64encode(bytes(v)).decode("ascii")}
        if _is_resource(v):
            raise CodecError(f"{v!r} is a live resource and cannot be serialized")
        container = isinstance(v, (list, tuple, Mapping))
        td = self.type_of(v, type_id, search=not container)  # plain containers are never guessed
        if td is not None:
            try:
                data = td.serialize(v)
            except Exception as exc:
                raise CodecError(f"cannot serialize a {td.id} value: {exc}") from None
            return {"$type": td.id, "value": self._enc(data, None, depth + 1)}
        if isinstance(v, (list, tuple)):
            return [self._enc(x, None, depth + 1) for x in v]
        if isinstance(v, Mapping):
            if all(isinstance(k, str) and not k.startswith("$") for k in v):
                return {k: self._enc(x, None, depth + 1) for k, x in v.items()}
            return {"$map": [[self._enc(k, None, depth + 1), self._enc(x, None, depth + 1)] for k, x in v.items()]}
        raise CodecError(f"no registered serializer for {type(v).__module__}.{type(v).__qualname__} values")

    # ----- decoding -----
    def decode(self, data: Any) -> Any:
        return self._dec(data, 0)

    def _dec(self, d: Any, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise CodecError("data is nested too deeply")
        if isinstance(d, list):
            return [self._dec(x, depth + 1) for x in d]
        if not isinstance(d, dict):
            return d
        if len(d) == 1:
            (k, x), = d.items()
            if k == "$f":
                return float(x)
            if k == "$bytes":
                try:
                    return base64.b64decode(x, validate=True)
                except Exception:
                    raise CodecError("invalid $bytes data") from None
            if k == "$map":
                return {_hashable(self._dec(a, depth + 1)): self._dec(b, depth + 1) for a, b in x}
        if "$type" in d and set(d) == {"$type", "value"}:
            try:
                td = self.types.get(str(d["$type"]))
            except TypeRegistryError:
                raise CodecError(f"unknown type {d['$type']!r} (is its extension installed?)") from None
            if td.deserialize is None:
                raise CodecError(f"type {td.id} has no registered deserializer")
            try:
                return td.deserialize(self._dec(d["value"], depth + 1))
            except CodecError:
                raise
            except Exception as exc:
                raise CodecError(f"invalid {td.id} data: {exc}") from None
        if any(isinstance(k, str) and k.startswith("$") for k in d):
            raise CodecError(f"unknown tag in {sorted(d)!r}")
        return {k: self._dec(x, depth + 1) for k, x in d.items()}


def _hashable(k: Any) -> Any:
    return tuple(_hashable(x) for x in k) if isinstance(k, list) else k


def _is_resource(v: Any) -> bool:
    from quanta.sdk.resources import Resource
    return isinstance(v, Resource)
