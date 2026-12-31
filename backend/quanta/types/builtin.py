"""Built-in core types."""
from __future__ import annotations

from collections.abc import Mapping

from quanta.types.registry import TypeDef, TypeRegistry
from quanta.types.values import Event, FileRef
from quanta.sdk.resources import Resource, resource_preview


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


BUILTIN_TYPES = [
    TypeDef("core.any", "Any", "#bdbdbd", "Accepts any value. Only usable as an input.", validator=lambda v: True),
    TypeDef("core.bool", "Boolean", "#e57373", validator=lambda v: isinstance(v, bool)),
    TypeDef("core.number", "Number", "#5c9fd6", "An integer or a float. Accepts both; never converts.",
            validator=lambda v: _is_int(v) or isinstance(v, float)),
    TypeDef("core.int", "Integer", "#4db6ac", parent="core.number", validator=_is_int),
    TypeDef("core.float", "Float", "#64b5f6", parent="core.number", validator=lambda v: isinstance(v, float)),
    TypeDef("core.string", "String", "#aed581", validator=lambda v: isinstance(v, str)),
    TypeDef("core.bytes", "Bytes", "#a1887f", validator=lambda v: isinstance(v, (bytes, bytearray, memoryview))),
    TypeDef("core.list", "List", "#ffb74d", validator=lambda v: isinstance(v, (list, tuple))),
    TypeDef("core.dict", "Dictionary", "#ba68c8", validator=lambda v: isinstance(v, Mapping)),
    TypeDef("core.event", "Event", "#fff176", validator=lambda v: isinstance(v, Event),
            serialize=lambda v: {"name": v.name, "payload": v.payload, "time": v.time, "seq": v.seq,
                                 "domain": v.domain, "tick": v.tick, "source": v.source, "port": v.port},
            deserialize=lambda d: Event(**{k: d.get(k) for k in ("name", "payload", "time", "seq", "domain",
                                                                  "tick", "source", "port") if k in d})),
    TypeDef("core.file", "File reference", "#90a4ae", validator=lambda v: isinstance(v, FileRef),
            serialize=lambda v: {"path": v.path, "media_type": v.media_type},
            deserialize=lambda d: FileRef(str(d["path"]), d.get("media_type"))),
    TypeDef("core.resource", "Resource", "#8d6e63",
            "A live handle (process, connection, device, stream). Shared by reference, never serialized.",
            validator=lambda v: isinstance(v, Resource), metadata=lambda v: v.describe(), preview=resource_preview),
]


def register_builtin_types(registry: TypeRegistry) -> None:
    for td in BUILTIN_TYPES:
        registry.register(TypeDef(**{**td.__dict__}))
