"""Watching a file or folder for changes.

File Watch is a streaming node: each activation (re)starts a background watch of the given
path, which keeps emitting after ``process()`` returns until the run stops or the path input
changes. The ``poll`` backend compares modification time and size every ``interval`` seconds
and needs nothing extra; ``watchfiles`` uses operating-system notifications when that optional
package is installed. ``auto`` picks watchfiles when available."""
from __future__ import annotations

import asyncio
import fnmatch
import os

from quanta.sdk import EventOutput, Node, NodeError, Output, Parameter

from .common import CAT, path_input, path_param, resolve

try:  # optional
    import watchfiles  # type: ignore
except Exception:  # pragma: no cover - depends on the environment
    watchfiles = None

KINDS = ("created", "modified", "deleted")


def snapshot(root: str, recursive: bool, pattern: str) -> dict[str, tuple[int, int]]:
    out = {}
    if os.path.isfile(root):
        try:
            st = os.stat(root)
            out[root] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
        return out
    if not os.path.isdir(root):
        return out
    walker = os.walk(root) if recursive else [(root, [], [e.name for e in os.scandir(root) if e.is_file()])]
    for here, _dirs, files in walker:
        for n in files:
            if fnmatch.fnmatch(n, pattern):
                f = os.path.join(here, n)
                try:
                    st = os.stat(f)
                except OSError:
                    continue
                out[f] = (st.st_mtime_ns, st.st_size)
    return out


def diff(old: dict, new: dict) -> list[tuple[str, str]]:
    ch = [("created", p) for p in new.keys() - old.keys()]
    ch += [("deleted", p) for p in old.keys() - new.keys()]
    ch += [("modified", p) for p in new.keys() & old.keys() if new[p] != old[p]]
    return sorted(ch, key=lambda c: (c[1], c[0]))


class FileWatch(Node):
    """Emits an event for every file created, modified or deleted under the path (or for the
    file itself). The payload of each event is the absolute path of the changed file."""
    identifier = "quanta.files.watch"
    display_name = "File Watch"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = {"path": path_input()}
    outputs = {"path": Output("core.string", description="the file that changed"),
               "change": Output("core.string", description="created, modified or deleted")}
    event_outputs = {"created": EventOutput(description="payload: the path"),
                     "modified": EventOutput(description="payload: the path"),
                     "deleted": EventOutput(description="payload: the path"),
                     "changed": EventOutput(description="any of the above; payload {change, path}")}
    parameters = {"path": path_param("directory", "file or folder to watch"),
                  "pattern": Parameter("string", default="*", description="glob on file names inside a folder"),
                  "recursive": Parameter("bool", default=True),
                  "interval": Parameter("float", default=0.5, minimum=0.02, maximum=3600, unit="s",
                                        description="poll period"),
                  "backend": Parameter("choice", default="auto", choices=["auto", "poll", "watchfiles"])}

    def setup(self, ctx):
        self._stream = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    def process(self, inputs, ctx):
        root = str(resolve(inputs, self.parameters, ctx))
        pr = dict(self.parameters)
        backend = pr["backend"]
        if backend == "watchfiles" and watchfiles is None:
            raise NodeError("the watchfiles backend needs the optional 'watchfiles' package")
        if backend == "auto":
            backend = "watchfiles" if watchfiles is not None and os.path.exists(root) else "poll"
        if self._stream is not None:
            self._stream.cancel()

        async def emit(stream, changes):
            for kind, path in changes:
                await stream.emit({"path": path, "change": kind},
                                  {kind: path, "changed": {"change": kind, "path": path}})
                stream.count(kind)

        async def poll(stream):
            state = await stream.run_blocking(snapshot, root, pr["recursive"], pr["pattern"])
            while True:
                await asyncio.sleep(pr["interval"])
                new = await stream.run_blocking(snapshot, root, pr["recursive"], pr["pattern"])
                changes = diff(state, new)
                state = new
                if changes:
                    await emit(stream, changes)

        async def notify(stream):
            names = {watchfiles.Change.added: "created", watchfiles.Change.modified: "modified",
                     watchfiles.Change.deleted: "deleted"}
            single = os.path.isfile(root)
            async for batch in watchfiles.awatch(root, recursive=pr["recursive"], step=int(pr["interval"] * 1000)):
                changes = sorted({(names[c], os.path.abspath(p)) for c, p in batch
                                  if (single or fnmatch.fnmatch(os.path.basename(p), pr["pattern"]))
                                  and (c == watchfiles.Change.deleted or os.path.isfile(p))},
                                 key=lambda c: (c[1], c[0]))
                if changes:
                    await emit(stream, changes)

        self._stream = ctx.stream(poll if backend == "poll" else notify)


WATCH_NODES = [FileWatch]
