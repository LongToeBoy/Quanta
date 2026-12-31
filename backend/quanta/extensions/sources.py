"""Extension sources: local directories and Git repositories.

Fetching only copies files (git clone does not run repository hooks), so the manifest can be
read before any extension code runs.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from quanta.extensions.manifest import MANIFEST_NAME

IGNORE = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".venv", "node_modules", ".quanta")
# Standard transports and local repositories only. Git enforces this list itself (it overrides
# protocol.* config), so remote helpers and custom transports stay unreachable even after
# url.<base>.insteadOf rewrites from the user's Git config.
GIT_PROTOCOLS = ("https", "http", "ssh", "git", "file")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*)://")


class SourceError(Exception):
    pass


@dataclass
class Source:
    kind: str                 # "local" | "git"
    location: str             # absolute path or Git URL
    ref: str = ""             # Git branch, tag or commit
    subdir: str = ""          # extension directory inside the source
    editable: bool = False    # local only: load in place instead of copying
    commit: str = ""          # resolved Git commit, filled in after fetching

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in ("", False)}

    @staticmethod
    def from_dict(d: dict) -> "Source":
        kind = d.get("kind") or ("git" if d.get("git") else "local")
        location = d.get("location") or d.get("git") or d.get("path") or ""
        if kind not in ("local", "git") or not location:
            raise SourceError("a source needs kind 'local' (with a path) or 'git' (with a URL)")
        src = Source(kind, str(location), str(d.get("ref") or ""), str(d.get("subdir") or ""),
                     bool(d.get("editable", False)))
        if src.subdir and (Path(src.subdir).is_absolute() or ".." in Path(src.subdir).parts):
            raise SourceError("subdir must be a relative path inside the source")
        if src.kind == "git" and src.editable:
            raise SourceError("editable installs are only possible from local directories")
        if src.kind == "git":
            check_git_url(src.location)
        if src.ref.startswith("-"):
            raise SourceError("invalid Git ref")
        return src

    @property
    def label(self) -> str:
        s = self.location + (f"@{self.ref}" if self.ref else "") + (f"#{self.subdir}" if self.subdir else "")
        return s


def check_git_url(url: str) -> None:
    """Refuse anything but a standard transport URL, scp-style SSH address or local path."""
    if not url or url.startswith("-") or any(ord(c) < 32 for c in url):
        raise SourceError("invalid Git URL")
    m = _SCHEME_RE.match(url)
    if m:
        if m.group(1).lower() not in GIT_PROTOCOLS:
            raise SourceError(f"unsupported Git transport '{m.group(1)}'; use one of {', '.join(GIT_PROTOCOLS)}")
    elif "::" in url:
        raise SourceError("Git remote helpers ('<transport>::<address>') are not supported")


def _git(args: list[str], cwd: Path | None = None, log=None) -> str:
    git = shutil.which("git")
    if git is None:
        raise SourceError("git was not found on PATH. Install Git (https://git-scm.com/downloads) to "
                          "install extensions from repositories.")
    cmd = [git, "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=always"] + args
    if log:
        log("$ git " + " ".join(args))
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL=":".join(GIT_PROTOCOLS))
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env, timeout=600)
    if r.returncode:
        raise SourceError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def fetch(src: Source, staging: Path, log=None) -> Path:
    """Materialize the source under ``staging`` (or point at it, for editable) and return the
    extension directory, which contains quanta.toml."""
    if src.kind == "local":
        root = Path(src.location).expanduser().resolve()
        if not root.is_dir():
            raise SourceError(f"directory not found: {root}")
        ext_dir = (root / src.subdir) if src.subdir else root
        if not (ext_dir / MANIFEST_NAME).exists():
            raise SourceError(f"no {MANIFEST_NAME} in {ext_dir}")
        if src.editable:
            return ext_dir
        dest = staging / "src"
        shutil.copytree(ext_dir, dest, ignore=IGNORE)
        return dest
    check_git_url(src.location)  # manifest source hints arrive here without Source.from_dict
    if src.ref.startswith("-"):
        raise SourceError("invalid Git ref")
    dest = staging / "repo"
    if src.ref:
        _git(["clone", "--quiet", "--no-checkout", "--", src.location, str(dest)], log=log)
        _git(["checkout", "--quiet", src.ref, "--"], cwd=dest, log=log)
    else:
        _git(["clone", "--quiet", "--depth", "1", "--", src.location, str(dest)], log=log)
    src.commit = _git(["rev-parse", "HEAD"], cwd=dest)
    ext_dir = (dest / src.subdir) if src.subdir else dest
    if not (ext_dir / MANIFEST_NAME).exists():
        raise SourceError(f"no {MANIFEST_NAME} in {src.label}")
    return ext_dir


def looks_like_git(text: str) -> bool:
    return bool(re.match(r"^(https?|ssh|git|file)://", text)) or text.startswith("git@") or text.endswith(".git")
