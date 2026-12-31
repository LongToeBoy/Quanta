"""The registration API handed to an extension's ``register(api)`` function.

Registrations are staged here and committed by the loader only if ``register`` succeeds.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from quanta.types.registry import TypeDef


class ExtensionAPI:
    def __init__(self, extension_id: str, path: Path | None = None, logger: logging.Logger | None = None) -> None:
        self.extension_id = extension_id
        self.path = path
        self.logger = logger or logging.getLogger(f"quanta.ext.{extension_id}")
        self.staged_nodes: list[type] = []
        self.staged_types: list[TypeDef] = []
        self.staged_rules: list[tuple[str, str]] = []
        self.staged_previews: list[tuple[str, Callable[[Any], dict]]] = []
        self.staged_visualizations: dict[str, str] = {}

    def register_node(self, cls: type) -> type:
        """Register a Node subclass. Usable as a class decorator."""
        self.staged_nodes.append(cls)
        return cls

    def register_nodes(self, *classes: type) -> None:
        for c in classes:
            self.register_node(c)

    def register_type(self, typedef: TypeDef | None = None, **kwargs: Any) -> TypeDef:
        td = typedef if typedef is not None else TypeDef(**kwargs)
        td.owner = self.extension_id
        self.staged_types.append(td)
        return td

    def register_compatibility(self, source: str, target: str) -> None:
        """Declare that values of ``source`` may be passed unchanged to ``target`` ports."""
        self.staged_rules.append((source, target))

    def register_preview(self, type_id: str, fn: Callable[[Any], dict]) -> None:
        self.staged_previews.append((type_id, fn))

    def register_visualization(self, key: str, module_path: str) -> None:
        """Reserved: map a node or type id to a frontend module shipped by the extension (deferred)."""
        self.staged_visualizations[key] = module_path
