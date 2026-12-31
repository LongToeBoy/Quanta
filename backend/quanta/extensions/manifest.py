"""quanta.toml extension manifest."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

MANIFEST_NAME = "quanta.toml"
EXTENSION_ID_RE = re.compile(r"^[a-z][a-z0-9_\-]*(\.[a-z][a-z0-9_\-]*)*$")


class ManifestError(Exception):
    pass


@dataclass
class Manifest:
    id: str
    name: str
    version: str
    path: Path
    description: str = ""
    author: str = ""
    license: str = ""
    repository: str = ""
    quanta: str = ""
    entry: str = "__init__:register"
    python_dependencies: list[str] = field(default_factory=list)
    requires: dict[str, str] = field(default_factory=dict)
    capabilities: list[str] = field(default_factory=list)
    resources: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["path"] = str(self.path)
        return d


def load_manifest(directory: Path) -> Manifest:
    file = directory / MANIFEST_NAME
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError(f"{file} not found") from None
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{file}: invalid TOML: {exc}") from None
    ext = raw.get("extension")
    if not isinstance(ext, dict):
        raise ManifestError(f"{file}: missing [extension] table")
    for key in ("id", "name", "version"):
        if not isinstance(ext.get(key), str) or not ext[key]:
            raise ManifestError(f"{file}: [extension].{key} is required")
    if not EXTENSION_ID_RE.match(ext["id"]) or ext["id"] == "core" or ext["id"].startswith("core."):
        raise ManifestError(f"{file}: invalid extension id '{ext['id']}' (lowercase, dot separated, not 'core')")
    try:
        Version(ext["version"])
    except InvalidVersion:
        raise ManifestError(f"{file}: invalid version '{ext['version']}'") from None
    if ext.get("quanta"):
        try:
            SpecifierSet(ext["quanta"])
        except InvalidSpecifier:
            raise ManifestError(f"{file}: invalid quanta version specifier '{ext['quanta']}'") from None
    for dep in ext.get("python_dependencies", []):
        try:
            Requirement(dep)
        except InvalidRequirement:
            raise ManifestError(f"{file}: invalid python dependency '{dep}'") from None
    for dep_id, spec in ext.get("requires", {}).items():
        try:
            SpecifierSet(spec)
        except InvalidSpecifier:
            raise ManifestError(f"{file}: invalid version specifier for '{dep_id}': '{spec}'") from None
    if ":" not in ext.get("entry", "__init__:register"):
        raise ManifestError(f"{file}: entry must look like 'module:function'")
    known = {f for f in Manifest.__dataclass_fields__ if f != "path"}
    return Manifest(path=directory, **{k: v for k, v in ext.items() if k in known})
