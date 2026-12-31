"""quanta.toml extension manifest.

Reading a manifest never executes extension code: it is plain TOML, validated here.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

MANIFEST_NAME = "quanta.toml"
EXTENSION_ID_RE = re.compile(r"^[a-z][a-z0-9_\-]*(\.[a-z][a-z0-9_\-]*)*$")
SYSTEM_KINDS = ("executable", "library", "env", "file")
PLATFORMS = ("windows", "linux", "macos")


class ManifestError(Exception):
    pass


@dataclass
class SystemDependency:
    """A prerequisite outside Python that QUANTA checks for but never installs.

    kind: executable (found on PATH), library (shared library the OS loader can find),
    env (environment variable is set), file (path exists; environment variables are expanded).
    """
    name: str
    kind: str = "executable"
    check: str = ""               # what to look for; defaults to name
    optional: bool = False
    description: str = ""
    url: str = ""
    install: dict[str, str] = field(default_factory=dict)  # platform -> instructions, or "default"

    @property
    def target(self) -> str:
        return self.check or self.name

    def instructions(self, platform: str) -> str:
        return self.install.get(platform) or self.install.get("default", "")


@dataclass
class SourceHint:
    """Where to fetch a required extension that is not installed yet."""
    git: str = ""
    ref: str = ""
    path: str = ""                # local path, relative to the declaring extension's directory
    subdir: str = ""

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v}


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
    python: str = ""
    entry: str = "__init__:register"
    python_dependencies: list[str] = field(default_factory=list)
    requires: dict[str, str] = field(default_factory=dict)
    optional_requires: dict[str, str] = field(default_factory=dict)
    sources: dict[str, SourceHint] = field(default_factory=dict)
    system_dependencies: list[SystemDependency] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    resources: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()}
        d["path"] = str(self.path)
        d["sources"] = {k: v.to_dict() for k, v in self.sources.items()}
        d["system_dependencies"] = [asdict(s) for s in self.system_dependencies]
        return d


def _spec(file: Path, value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ManifestError(f"{file}: {what} must be a string")
    try:
        SpecifierSet(value)
    except InvalidSpecifier:
        raise ManifestError(f"{file}: invalid version specifier for {what}: '{value}'") from None
    return value


def _ext_map(file: Path, raw: object, key: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(f"{file}: [extension].{key} must be a table of id = \"specifier\"")
    out = {}
    for dep_id, spec in raw.items():
        if not EXTENSION_ID_RE.match(dep_id):
            raise ManifestError(f"{file}: invalid extension id in {key}: '{dep_id}'")
        out[dep_id] = _spec(file, spec, f"'{dep_id}'")
    return out


def _system(file: Path, raw: object) -> list[SystemDependency]:
    if raw is None:
        return []
    if isinstance(raw, dict):  # [extension.system_dependencies.<name>] tables
        raw = [{"name": k, **v} if isinstance(v, dict) else v for k, v in raw.items()]
    if not isinstance(raw, list):
        raise ManifestError(f"{file}: system_dependencies must be a list of tables")
    out = []
    known = set(SystemDependency.__dataclass_fields__)
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            raise ManifestError(f"{file}: every system dependency needs a name")
        unknown = set(item) - known
        if unknown:
            raise ManifestError(f"{file}: system dependency '{item['name']}': unknown keys {sorted(unknown)}")
        bad = sorted(k for k in ("kind", "check", "description", "url") if not isinstance(item.get(k, ""), str))
        if bad or not isinstance(item.get("optional", False), bool):
            raise ManifestError(f"{file}: system dependency '{item['name']}': "
                                + (f"{bad} must be strings" if bad else "optional must be true or false"))
        dep = SystemDependency(**item)
        if dep.kind not in SYSTEM_KINDS:
            raise ManifestError(f"{file}: system dependency '{dep.name}': kind must be one of {list(SYSTEM_KINDS)}")
        if not isinstance(dep.install, dict) or not all(isinstance(v, str) for v in dep.install.values()):
            raise ManifestError(f"{file}: system dependency '{dep.name}': install must map platform to text")
        bad = set(dep.install) - set(PLATFORMS) - {"default"}
        if bad:
            raise ManifestError(f"{file}: system dependency '{dep.name}': unknown platforms {sorted(bad)}")
        out.append(dep)
    return out


def _sources(file: Path, raw: object) -> dict[str, SourceHint]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(f"{file}: [extension.sources] must be a table")
    out = {}
    for dep_id, v in raw.items():
        if isinstance(v, str):
            v = {"git": v} if "://" in v or v.endswith(".git") or v.startswith("git@") else {"path": v}
        if not isinstance(v, dict) or set(v) - {"git", "ref", "path", "subdir"} or not (v.get("git") or v.get("path")) \
                or not all(isinstance(x, str) for x in v.values()):
            raise ManifestError(f"{file}: source for '{dep_id}' needs 'git' or 'path' (optional 'ref', 'subdir')")
        out[dep_id] = SourceHint(**v)
    return out


def parse_manifest(raw: dict, directory: Path, file: Path | None = None) -> Manifest:
    file = file or directory / MANIFEST_NAME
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
    for key in ("quanta", "python"):
        if ext.get(key):
            _spec(file, ext[key], key)
    deps = ext.get("python_dependencies", [])
    if not isinstance(deps, list):
        raise ManifestError(f"{file}: python_dependencies must be a list of PEP 508 strings")
    for dep in deps:
        try:
            Requirement(dep)
        except (InvalidRequirement, TypeError):
            raise ManifestError(f"{file}: invalid python dependency '{dep}' (PEP 508 expected)") from None
    requires = _ext_map(file, ext.get("requires"), "requires")
    optional = _ext_map(file, ext.get("optional_requires"), "optional_requires")
    both = set(requires) & set(optional)
    if both:
        raise ManifestError(f"{file}: {sorted(both)} listed in both requires and optional_requires")
    if ext["id"] in requires or ext["id"] in optional:
        raise ManifestError(f"{file}: an extension cannot require itself")
    entry = ext.get("entry", "__init__:register")
    if not isinstance(entry, str) or ":" not in entry:
        raise ManifestError(f"{file}: entry must look like 'module:function'")
    known = {f for f in Manifest.__dataclass_fields__ if f != "path"}
    values = {k: v for k, v in ext.items() if k in known}
    values.update(requires=requires, optional_requires=optional, sources=_sources(file, ext.get("sources")),
                  system_dependencies=_system(file, ext.get("system_dependencies")))
    return Manifest(path=directory, **values)


def load_manifest(directory: Path) -> Manifest:
    file = directory / MANIFEST_NAME
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError(f"{file} not found") from None
    except UnicodeDecodeError:
        raise ManifestError(f"{file}: not valid UTF-8") from None
    except OSError as exc:
        raise ManifestError(f"{file}: cannot be read: {exc.strerror or exc}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{file}: invalid TOML: {exc}") from None
    return parse_manifest(raw, directory, file)
