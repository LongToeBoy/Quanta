"""Inspecting, listing, creating, copying, moving and deleting files and folders.

Destructive nodes (File Move, File Delete) declare ``side_effects`` and ``auto = "never"``:
they run only when their ``@exec`` input (or a workflow ``timing.auto`` override) asks for it,
never just because a path arrived."""
from __future__ import annotations

import fnmatch
import os
import shutil
import uuid
from pathlib import Path

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import CAT, base_directory, os_error, path_input, path_param, resolve


def _protected(ctx) -> list[Path]:
    out = []
    for f in (Path.home, Path.cwd, lambda: base_directory(ctx)):
        try:
            out.append(f().resolve())
        except (OSError, RuntimeError):
            pass
    return out


def refuse_protected(p: Path, ctx, action: str = "delete") -> None:
    """Refuse to remove a filesystem root, the home folder, the working or base directory, or
    any folder containing one of them (a typo like ``~`` or ``..`` must not wipe them)."""
    r = p.resolve()
    if r.anchor and r == Path(r.anchor):
        raise NodeError(f"refusing to {action} a drive or filesystem root: {p}")
    for q in _protected(ctx):
        if r == q or r in q.parents:
            raise NodeError(f"refusing to {action} {p}: it is or contains {q}")


def _aside(p: Path) -> Path:
    return p.with_name(f".{p.name}.quanta-old-{uuid.uuid4().hex[:8]}")


def _remove(p: Path) -> None:
    shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()


class FileExists(Node):
    """Whether something exists at the path, and what it is. Never fails for a missing path."""
    identifier = "quanta.files.exists"
    display_name = "File Exists"
    category = CAT
    inputs = {"path": path_input()}
    outputs = {"exists": Output("core.bool"), "is_file": Output("core.bool"), "is_dir": Output("core.bool"),
               "path": Output("core.string", description="the absolute path checked")}
    parameters = {"path": path_param()}

    def process(self, inputs, ctx):
        p = resolve(inputs, self.parameters, ctx)
        return {"exists": p.exists(), "is_file": p.is_file(), "is_dir": p.is_dir(), "path": str(p)}


class FileInfo(Node):
    """Size, timestamps (seconds since the epoch) and name parts of an existing file or folder."""
    identifier = "quanta.files.info"
    display_name = "File Information"
    category = CAT
    inputs = {"path": path_input()}
    outputs = {"size": Output("core.int", description="bytes; 0 for folders"),
               "modified": Output("core.float"), "created": Output("core.float",
                                                                   description="creation time on Windows, "
                                                                               "metadata change time elsewhere"),
               "is_dir": Output("core.bool"), "name": Output("core.string"), "suffix": Output("core.string"),
               "path": Output("core.string"), "info": Output("core.dict", description="everything above")}
    parameters = {"path": path_param()}

    def process(self, inputs, ctx):
        p = resolve(inputs, self.parameters, ctx)
        try:
            st = p.stat()
        except OSError as exc:
            raise os_error(exc, p) from None
        info = {"size": 0 if p.is_dir() else st.st_size, "modified": st.st_mtime, "created": st.st_ctime,
                "is_dir": p.is_dir(), "name": p.name, "suffix": p.suffix, "path": str(p.resolve())}
        return {**info, "info": dict(info)}


class DirectoryList(Node):
    """Lists the entries of a folder, matched by a glob pattern on the entry name."""
    identifier = "quanta.files.list_directory"
    display_name = "Directory List"
    category = CAT
    inputs = {"path": path_input()}
    outputs = {"paths": Output("core.list", description="absolute paths"),
               "names": Output("core.list", description="paths relative to the listed folder"),
               "count": Output("core.int"), "truncated": Output("core.bool")}
    parameters = {"path": path_param("directory"),
                  "pattern": Parameter("string", default="*", description="glob on the entry name, e.g. *.csv"),
                  "recursive": Parameter("bool", default=False),
                  "include": Parameter("choice", default="all", choices=["all", "files", "directories"]),
                  "include_hidden": Parameter("bool", default=False, description="names starting with a dot"),
                  "max_entries": Parameter("int", default=10000, minimum=1, maximum=1_000_000)}

    def process(self, inputs, ctx):
        root = resolve(inputs, self.parameters, ctx)
        if not root.is_dir():
            raise NodeError(f"not a folder: {root}")
        pr = self.parameters
        found, truncated = [], False
        try:
            walker = os.walk(root) if pr["recursive"] else [(str(root), *_split(root))]
            for here, dirs, files in walker:
                if not pr["include_hidden"]:
                    dirs[:] = [d for d in dirs if not d.startswith(".")]
                names = (dirs if pr["include"] != "files" else []) + (files if pr["include"] != "directories" else [])
                for n in names:
                    if (not pr["include_hidden"] and n.startswith(".")) or not fnmatch.fnmatch(n, pr["pattern"]):
                        continue
                    if len(found) >= pr["max_entries"]:
                        truncated = True
                        break
                    found.append(os.path.join(here, n))
                if truncated or ctx.cancelled:
                    break
        except OSError as exc:
            raise os_error(exc, root) from None
        found.sort()
        return {"paths": found, "names": [os.path.relpath(f, root).replace(os.sep, "/") for f in found],
                "count": len(found), "truncated": truncated}


def _split(root):
    dirs, files = [], []
    for e in os.scandir(root):
        (dirs if e.is_dir() else files).append(e.name)
    return dirs, files


class DirectoryCreate(Node):
    """Creates a folder (and, optionally, missing parents). An existing folder is fine by default."""
    identifier = "quanta.files.create_directory"
    display_name = "Directory Create"
    category = CAT
    side_effects = True
    inputs = {"path": path_input()}
    outputs = {"path": Output("core.string"), "created": Output("core.bool", description="false if it existed")}
    parameters = {"path": path_param("directory"), "parents": Parameter("bool", default=True),
                  "exist_ok": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        p = resolve(inputs, self.parameters, ctx)
        existed = p.is_dir()
        try:
            p.mkdir(parents=self.parameters["parents"], exist_ok=self.parameters["exist_ok"])
        except OSError as exc:
            raise os_error(exc, p) from None
        return {"path": str(p.resolve()), "created": not existed}


class _Transfer(Node):
    category = CAT
    side_effects = True
    inputs = {"source": path_input(), "destination": path_input()}
    outputs = {"path": Output("core.string", description="the absolute destination path")}
    parameters = {"source": path_param(), "destination": path_param(desc="a file path, or an existing "
                                                                               "folder to put it in"),
                  "overwrite": Parameter("bool", default=False, description="replace an existing destination")}

    def _paths(self, inputs, ctx):
        src = resolve(inputs, self.parameters, ctx, "source")
        dst = resolve(inputs, self.parameters, ctx, "destination")
        if not src.exists():
            raise NodeError(f"source does not exist: {src}")
        if dst.is_dir():
            dst = dst / src.name
        if dst.resolve() == src.resolve():
            raise NodeError(f"source and destination are the same: {src}")
        if dst.exists():
            if not self.parameters["overwrite"]:
                raise NodeError(f"destination exists: {dst} (enable overwrite to replace it)")
            if dst.is_dir() != src.is_dir():
                raise NodeError(f"cannot replace {'a folder' if dst.is_dir() else 'a file'} with "
                                f"{'a folder' if src.is_dir() else 'a file'}: {dst}")
        return src, dst


class FileCopy(_Transfer):
    """Copies a file (with its timestamps) or, recursively, a folder."""
    identifier = "quanta.files.copy"
    display_name = "File Copy"

    def process(self, inputs, ctx):
        src, dst = self._paths(inputs, ctx)
        try:
            if src.is_dir():
                if dst.exists():  # replace the folder: copy next to it, then swap
                    refuse_protected(dst, ctx, "replace")
                    tmp = dst.with_name(f".{dst.name}.quanta-new-{uuid.uuid4().hex[:8]}")
                    try:
                        shutil.copytree(src, tmp)
                    except OSError:
                        shutil.rmtree(tmp, ignore_errors=True)
                        raise
                    old = _aside(dst)
                    os.replace(dst, old)
                    os.replace(tmp, dst)
                    shutil.rmtree(old, ignore_errors=True)
                else:
                    shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        except OSError as exc:
            raise os_error(exc, dst) from None
        return {"path": str(dst.resolve())}


class FileMove(_Transfer):
    """Moves or renames a file or folder. Runs only on ``@exec`` (or ``timing.auto``)."""
    identifier = "quanta.files.move"
    display_name = "File Move"
    auto = "never"

    def process(self, inputs, ctx):
        src, dst = self._paths(inputs, ctx)
        old = None
        try:
            if dst.exists():  # set the destination aside; restore it if the move fails
                refuse_protected(dst, ctx, "replace")
                old = _aside(dst)
                os.replace(dst, old)
            try:
                shutil.move(str(src), str(dst))
            except OSError:
                if old is not None:
                    if dst.exists():
                        _remove(dst)
                    os.replace(old, dst)
                    old = None
                raise
            if old is not None:
                try:
                    _remove(old)
                except OSError:
                    pass
        except OSError as exc:
            raise os_error(exc, dst) from None
        return {"path": str(dst.resolve())}


class FileDelete(Node):
    """Deletes a file, or a folder when ``recursive`` is on (an empty folder otherwise).
    Runs only on ``@exec`` (or ``timing.auto``); a missing path is an error unless ``missing_ok``."""
    identifier = "quanta.files.delete"
    display_name = "File Delete"
    category = CAT
    side_effects = True
    auto = "never"
    inputs = {"path": path_input()}
    outputs = {"deleted": Output("core.bool", description="false when it was already missing")}
    parameters = {"path": path_param(),
                  "recursive": Parameter("bool", default=False, description="delete a folder and everything in it"),
                  "missing_ok": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        p = resolve(inputs, self.parameters, ctx)
        if not p.exists() and not p.is_symlink():
            if self.parameters["missing_ok"]:
                return {"deleted": False}
            raise NodeError(f"does not exist: {p}")
        refuse_protected(p, ctx)
        try:
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p) if self.parameters["recursive"] else p.rmdir()
            else:
                p.unlink()
        except OSError as exc:
            if p.is_dir() and not self.parameters["recursive"]:
                raise NodeError(f"folder is not empty: {p} (enable recursive to delete its contents)") from None
            raise os_error(exc, p) from None
        return {"deleted": True}


MANAGE_NODES = [FileExists, FileInfo, DirectoryList, DirectoryCreate, FileCopy, FileMove, FileDelete]
