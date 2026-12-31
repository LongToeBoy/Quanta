"""Convenience facade wiring registries, extensions and the engine together."""
from __future__ import annotations

import os
from pathlib import Path

from quanta.engine import Engine, Run, RunResult
from quanta.extensions.loader import ExtensionManager, ExtensionRecord
from quanta.extensions.lockfile import LOCK_NAME, linked_paths, read_lock
from quanta.extensions.packages import PackageBackend, UvBackend
from quanta.graph.composites import CompositeStore
from quanta.graph.io import update_requirements
from quanta.graph.model import Workflow
from quanta.graph.validate import ValidationReport, validate_workflow
from quanta.registry.nodes import NodeRegistry
from quanta.runtime.secrets import SecretStore
from quanta.runtime.trust import TrustStore
from quanta.types.builtin import register_builtin_types
from quanta.types.registry import TypeRegistry


def default_extension_paths() -> list[Path]:
    env = os.environ.get("QUANTA_EXTENSIONS")
    if env:
        return [Path(p) for p in env.split(os.pathsep) if p]
    return [Path.cwd() / "extensions"]


class Quanta:
    def __init__(self, extension_paths: list[Path] | None = None, disabled: set[str] | None = None,
                 data_dir: Path | None = None, package_backend: PackageBackend | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else Path.cwd() / ".quanta"
        self.types = TypeRegistry()
        register_builtin_types(self.types)
        self.nodes = NodeRegistry(self.types)
        lock = read_lock(self.data_dir / LOCK_NAME)  # extensions installed by the extension manager
        self.extensions = ExtensionManager(self.nodes, self.types,
                                           extension_paths if extension_paths is not None else default_extension_paths(),
                                           set(disabled or ()) | set(lock["disabled"]),
                                           managed_dir=self.data_dir / "extensions", linked=linked_paths(lock))
        self.secrets = SecretStore(self.data_dir / "secrets.json")
        self.trust_store = TrustStore(self.data_dir / "trust.json")
        self.composites = CompositeStore(self.data_dir / "composites")
        self.engine = Engine(self.nodes, self.types, self.secrets, trust=self.trust_store)
        self._package_backend = package_backend
        if package_backend is not None:  # verify dependencies against the environment it manages
            self.extensions.package_versions = package_backend.installed
        self._service = None

    @property
    def manager(self):
        """The extension installation and management service (created on first use)."""
        if self._service is None:
            from quanta.extensions.service import ExtensionService
            self._service = ExtensionService(self, self._package_backend or UvBackend(), self.data_dir)
        return self._service

    def load_extensions(self) -> list[ExtensionRecord]:
        return self.extensions.load_all()

    def validate(self, workflow: Workflow) -> ValidationReport:
        self.nodes.normalize(workflow)  # aliased (renamed) node types -> current ids
        return validate_workflow(workflow, self.nodes, self.types)

    def untrusted_code(self, workflow: Workflow) -> list[str]:
        """Ids of code-executing nodes whose current content is not trusted."""
        return [i.id for i in self.trust_store.untrusted(workflow, self.nodes)]

    def trust(self, workflow: Workflow, node_ids: list[str] | None = None) -> list[str]:
        """Trust the current content of the workflow's code nodes (all, or ``node_ids``). Returns the ids."""
        insts = [i for i in self.trust_store.untrusted(workflow, self.nodes) if node_ids is None or i.id in node_ids]
        self.trust_store.trust(insts)
        return [i.id for i in insts]

    def stamp_requirements(self, workflow: Workflow) -> None:
        update_requirements(workflow, self.nodes, self.extensions.versions())

    def prepare(self, workflow: Workflow, **options) -> Run:
        return self.engine.prepare(workflow, **options)

    async def run(self, workflow: Workflow, **options) -> RunResult:
        return await self.engine.run(workflow, **options)

    def run_sync(self, workflow: Workflow, **options) -> RunResult:
        return self.engine.run_sync(workflow, **options)
