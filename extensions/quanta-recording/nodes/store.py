"""On-disk recording format: a directory with ``manifest.json`` and JSON Lines chunks.

    recording/
        manifest.json          format, version, status, channels, chunks, counts, t0/t1
        chunk-00000.jsonl      one record per line: {"t": time, "p": position, "c": channel,
        chunk-00001.jsonl.gz       "s": sequence, "v": value encoded by the value codec}

Values are encoded with ``ValueCodec`` (registered type serializers, never pickle), so a
recording is plain JSON that can be inspected, diffed and loaded from untrusted sources.
Chunks rotate after ``chunk_records`` records or ``chunk_bytes`` bytes, which keeps long
recordings seekable and bounds the loss when a process dies: the manifest is rewritten on every
rotation, flush and close, and the reader also picks up chunk files the manifest does not list
yet (a recording that was not closed). A truncated last line is skipped and counted.

The writer does file I/O on its own thread behind a bounded queue: ``record()`` never blocks;
when the disk cannot keep up, records are dropped and counted."""
from __future__ import annotations

import gzip
import json
import math
import os
import queue
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

FORMAT = "quanta.recording"
VERSION = 1
MANIFEST = "manifest.json"
CHUNK_RE = re.compile(r"^chunk-(\d{5,9})\.jsonl(\.gz)?$")
MAX_MANIFEST = 64 * 1024 * 1024
MAX_LINE = 512 * 1024 * 1024


class RecordingError(Exception):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _open_text(path: Path, mode: str):
    if path.name.endswith(".gz"):
        return gzip.open(path, mode + "t", encoding="utf-8", newline="\n")
    return open(path, mode, encoding="utf-8", newline="\n")


def is_recording(path: Path) -> bool:
    return (path / MANIFEST).is_file()


def prepare_directory(path: Path, existing: str) -> Path:
    """The directory to record into. ``existing``: ``new`` picks ``name-2``, ``name-3``... when
    ``path`` already holds a recording, ``overwrite`` deletes the old recording's own files (and
    nothing else), ``error`` refuses."""
    if path.exists() and not path.is_dir():
        raise RecordingError(f"{path} exists and is not a directory")
    used = path.is_dir() and any(path.iterdir())
    if used:
        if existing == "error":
            raise RecordingError(f"{path} already exists")
        if existing == "overwrite":
            if not is_recording(path) and any(CHUNK_RE.match(p.name) is None for p in path.iterdir()):
                raise RecordingError(f"{path} is not a recording; refusing to overwrite it")
            for p in path.iterdir():
                if p.name == MANIFEST or CHUNK_RE.match(p.name) or p.name == MANIFEST + ".tmp":
                    p.unlink()
        else:
            n = 2
            while True:
                cand = path.with_name(f"{path.name}-{n}")
                if not cand.exists() or (cand.is_dir() and not any(cand.iterdir())):
                    path = cand
                    break
                n += 1
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_manifest(directory: Path, manifest: dict) -> None:
    tmp = directory / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, allow_nan=False), encoding="utf-8")
    os.replace(tmp, directory / MANIFEST)


def _finite(t: float | None) -> float | None:
    return t if t is not None and math.isfinite(t) else None


class RecordingWriter:
    """Writes one recording. ``record()`` is thread-safe and non-blocking."""

    def __init__(self, directory: Path, *, chunk_records: int = 10000, chunk_bytes: int = 64 * 1024 * 1024,
                 compress: bool = False, max_queue: int = 10000, metadata: dict | None = None,
                 time_base: str = "activation") -> None:
        self.directory = directory
        self.chunk_records = max(1, int(chunk_records))
        self.chunk_bytes = max(1024, int(chunk_bytes))
        self.compress = compress
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue(maxsize=max(1, int(max_queue)))
        self._seq = 0
        self.queued = 0          # records accepted by record()
        self.dropped = 0         # queue overflow (disk too slow)
        self.unserializable = 0  # counted by the caller through note_unserializable()
        self.error: str | None = None
        self._closed = False
        self._t_start: float | None = None  # first record's time: position 0
        self.manifest: dict[str, Any] = {
            "format": FORMAT, "version": VERSION, "status": "recording", "created": _now_iso(),
            "closed": None, "time_base": time_base, "metadata": metadata or {}, "channels": {},
            "chunks": [], "records": 0, "bytes": 0, "disk_bytes": 0, "dropped": 0, "unserializable": 0,
            "t0": None, "t1": None, "duration": 0.0, "compressed": bool(compress)}
        _write_manifest(directory, self.manifest)
        self._file = None
        self._chunk: dict | None = None
        self._thread = threading.Thread(target=self._run, name=f"recorder {directory.name}", daemon=True)
        self._thread.start()

    # ----- producer side (any thread) -----
    def record(self, t: float | None, channel: str, encoded: Any, type_id: str | None = None) -> bool:
        """Queue one record (``encoded`` is codec output). False when it was dropped."""
        if self._closed:
            return False
        with self._lock:
            t = _finite(t)
            if t is None:
                t = time.time()
            if self._t_start is None:
                self._t_start = t
            seq = self._seq
            self._seq += 1
            pos = max(0.0, t - self._t_start)  # arrival order; a slightly earlier stamp clamps to 0
            try:
                self._queue.put_nowait((t, pos, channel, seq, encoded, type_id))
            except queue.Full:
                self.dropped += 1
                return False
            self.queued += 1
            return True

    def note_unserializable(self, n: int = 1) -> None:
        with self._lock:
            self.unserializable += n

    def flush(self, timeout: float | None = 30.0) -> None:
        """Write everything queued so far and update the manifest (blocks)."""
        if self._closed or not self._thread.is_alive():
            return
        done = threading.Event()
        self._queue.put(("flush", done))
        done.wait(timeout)

    def close(self, timeout: float | None = 60.0) -> dict:
        """Write everything, finish the manifest (status complete) and return it (blocks)."""
        if not self._closed:
            self._closed = True
            self._queue.put(None)
            self._thread.join(timeout)
        return self.info()

    def info(self) -> dict:
        with self._lock:
            m = dict(self.manifest)
            m["queued"] = self.queued
            m["pending"] = self._queue.qsize()
            m["dropped"] = self.dropped
            m["unserializable"] = self.unserializable
            m["path"] = str(self.directory)
            m["error"] = self.error
            m["channels"] = {k: dict(v) for k, v in m["channels"].items()}
            m["chunks"] = len(m["chunks"])
            return m

    # ----- writer thread -----
    def _run(self) -> None:
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                if item[0] == "flush":
                    if self._file is not None:
                        self._file.flush()
                    self._sync_manifest()
                    item[1].set()
                    continue
                self._write(*item)
        except Exception as exc:  # disk full, permission denied...: stop and report
            self.error = f"{type(exc).__name__}: {exc}"
            while True:  # release flushers and count what can no longer be written
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    continue
                if item[0] == "flush":
                    item[1].set()
                else:
                    with self._lock:
                        self.dropped += 1
        finally:
            self._finish()

    def _write(self, t, pos, channel, seq, encoded, type_id) -> None:
        line = json.dumps({"t": t, "p": pos, "c": channel, "s": seq, "v": encoded},
                          separators=(",", ":"), allow_nan=False) + "\n"
        n = len(line.encode("utf-8"))
        ch = self._chunk
        if ch is not None and (ch["records"] >= self.chunk_records or ch["bytes"] + n > self.chunk_bytes):
            self._close_chunk()
            ch = None
        if ch is None:
            idx = len(self.manifest["chunks"])
            name = f"chunk-{idx:05d}.jsonl" + (".gz" if self.compress else "")
            self._file = _open_text(self.directory / name, "w")
            ch = self._chunk = {"file": name, "records": 0, "bytes": 0, "t0": t, "t1": t, "p0": pos, "p1": pos}
            with self._lock:
                self.manifest["chunks"].append(ch)
            self._sync_manifest()
        self._file.write(line)
        with self._lock:
            ch["records"] += 1
            ch["bytes"] += n
            ch["t1"], ch["p1"] = t, pos
            m = self.manifest
            m["records"] += 1
            m["bytes"] += n
            m["t0"] = t if m["t0"] is None else m["t0"]
            m["t1"] = t
            m["duration"] = pos
            c = m["channels"].setdefault(channel, {"type": type_id, "records": 0})
            c["records"] += 1
            if c["type"] is None and type_id:
                c["type"] = type_id

    def _close_chunk(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
        self._chunk = None

    def _sync_manifest(self) -> None:
        with self._lock:
            self.manifest["dropped"] = self.dropped
            self.manifest["unserializable"] = self.unserializable
            self.manifest["disk_bytes"] = sum(
                (self.directory / c["file"]).stat().st_size for c in self.manifest["chunks"]
                if (self.directory / c["file"]).exists())
            snapshot = json.loads(json.dumps(self.manifest))
        _write_manifest(self.directory, snapshot)

    def _finish(self) -> None:
        try:
            self._close_chunk()
        except Exception as exc:
            self.error = self.error or f"{type(exc).__name__}: {exc}"
        with self._lock:
            self.manifest["status"] = "failed" if self.error else "complete"
            self.manifest["closed"] = _now_iso()
            if self.error:
                self.manifest["error"] = self.error
        try:
            self._sync_manifest()
        except Exception as exc:
            self.error = self.error or f"{type(exc).__name__}: {exc}"


# ===== reading =====
class Record(tuple):
    """(time, position, channel, sequence, value). ``value`` is still codec-encoded until decoded."""
    __slots__ = ()

    def __new__(cls, t, p, c, s, v):
        return tuple.__new__(cls, (t, p, c, s, v))

    t = property(lambda self: self[0])
    position = property(lambda self: self[1])
    channel = property(lambda self: self[2])
    sequence = property(lambda self: self[3])
    value = property(lambda self: self[4])


class Recording:
    """A recording opened for reading. Only files matching ``chunk-NNNNN.jsonl[.gz]`` inside the
    directory are ever opened, whatever the manifest says."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        mpath = directory / MANIFEST
        if not mpath.is_file():
            raise RecordingError(f"{directory} is not a recording (no {MANIFEST})")
        if mpath.stat().st_size > MAX_MANIFEST:
            raise RecordingError(f"{mpath} is too large")
        try:
            m = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RecordingError(f"cannot read {mpath}: {exc}") from None
        if not isinstance(m, dict) or m.get("format") != FORMAT:
            raise RecordingError(f"{mpath} is not a {FORMAT} manifest")
        if not isinstance(m.get("version"), int) or m["version"] > VERSION:
            raise RecordingError(f"recording version {m.get('version')!r} is newer than this extension supports")
        self.manifest = m
        chunks, names = [], set()
        for c in m.get("chunks") or []:
            name = c.get("file") if isinstance(c, dict) else None
            if not isinstance(name, str) or not CHUNK_RE.match(name) or name in names:
                raise RecordingError(f"invalid chunk entry {c!r} in {mpath}")
            names.add(name)
            chunks.append(dict(c))
        # chunks written after the last manifest update (a recording that was not closed)
        extra = sorted((p.name for p in directory.iterdir() if CHUNK_RE.match(p.name) and p.name not in names),
                       key=lambda n: int(CHUNK_RE.match(n).group(1)))
        chunks.extend({"file": n, "records": None, "t0": None, "t1": None, "p0": None, "p1": None} for n in extra)
        chunks.sort(key=lambda c: int(CHUNK_RE.match(c["file"]).group(1)))
        self.chunks = chunks
        self.recovered = bool(extra)

    @property
    def duration(self) -> float:
        d = self.manifest.get("duration")
        return float(d) if isinstance(d, (int, float)) else 0.0

    @property
    def channels(self) -> dict:
        ch = self.manifest.get("channels")
        return ch if isinstance(ch, dict) else {}

    def info(self) -> dict:
        m = self.manifest
        keys = ("format", "version", "status", "created", "closed", "time_base", "metadata", "records", "bytes",
                "disk_bytes", "dropped", "unserializable", "t0", "t1", "duration", "compressed", "error")
        out = {k: m.get(k) for k in keys}
        out["channels"] = {k: dict(v) if isinstance(v, dict) else v for k, v in self.channels.items()}
        out["chunks"] = len(self.chunks)
        out["recovered_chunks"] = sum(1 for c in self.chunks if c.get("records") is None)
        out["path"] = str(self.directory)
        return out

    def cursor(self, start: float = 0.0, end: float | None = None, channels=None) -> "Cursor":
        return Cursor(self, start, end, channels)

    def index(self, channels=None) -> dict[str, tuple[list[float], list[tuple[int, int]]]]:
        """Per channel: record positions (ascending) and (chunk, byte offset) references for
        ``read_at``. Values are not decoded or kept, so indexing a long recording is cheap."""
        want = set(channels) if channels else None
        out: dict[str, tuple[list[float], list[tuple[int, int]]]] = {}
        parser = Cursor(self, 0.0, None, None)
        for ci, c in enumerate(self.chunks):
            path = self.directory / c["file"]
            if not path.is_file():
                continue
            opener = gzip.open if path.name.endswith(".gz") else open
            try:
                with opener(path, "rb") as f:
                    offset = 0
                    for raw in f:
                        here, offset = offset, offset + len(raw)
                        r = parser._parse(raw.decode("utf-8", "replace"))
                        if r is None or (want is not None and r[2] not in want):
                            continue
                        ps, refs = out.setdefault(r[2], ([], []))
                        if ps and r[1] < ps[-1]:  # arrival order with an earlier stamp: keep sorted
                            r = Record(r[0], ps[-1], r[2], r[3], r[4])
                        ps.append(r[1])
                        refs.append((ci, here))
            except (OSError, EOFError, gzip.BadGzipFile):
                continue
        self.bad_lines = parser.bad_lines
        return out

    def read_at(self, ref: tuple[int, int], codec=None) -> Record:
        ci, offset = ref
        path = self.directory / self.chunks[ci]["file"]
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rb") as f:
            f.seek(offset)
            raw = f.readline(MAX_LINE)
        r = Cursor(self, 0.0, None, None)._parse(raw.decode("utf-8", "replace"))
        if r is None:
            raise RecordingError(f"unreadable record at {path.name}:{offset}")
        return Record(r[0], r[1], r[2], r[3], codec.decode(r[4])) if codec is not None else r


class Cursor:
    """Sequential reader from position ``start`` (seconds since the first record) to ``end``."""

    def __init__(self, rec: Recording, start: float, end: float | None, channels) -> None:
        self.rec = rec
        self.start = max(0.0, float(start or 0.0))
        self.end = end
        self.channels = set(channels) if channels else None
        self.bad_lines = 0
        self._it = self._iter()

    def _iter(self) -> Iterator[Record]:
        for c in self.rec.chunks:
            p1 = c.get("p1")
            if isinstance(p1, (int, float)) and p1 < self.start:
                continue  # the whole chunk is before the start
            p0 = c.get("p0")
            if self.end is not None and isinstance(p0, (int, float)) and p0 > self.end:
                return
            path = self.rec.directory / c["file"]
            if not path.is_file():
                self.bad_lines += 1
                continue
            try:
                with _open_text(path, "r") as f:
                    for line in f:
                        r = self._parse(line)
                        if r is None:
                            continue
                        if r[1] < self.start:
                            continue
                        if self.end is not None and r[1] > self.end:
                            return
                        if self.channels is not None and r[2] not in self.channels:
                            continue
                        yield r
            except (OSError, EOFError, gzip.BadGzipFile):
                self.bad_lines += 1  # a truncated compressed chunk: keep what was readable

    def _parse(self, line: str) -> Record | None:
        try:
            d = json.loads(line)
            t, p, c, s = d["t"], d["p"], d["c"], d["s"]
            if not (isinstance(t, (int, float)) and isinstance(p, (int, float)) and isinstance(c, str)
                    and isinstance(s, int)):
                raise ValueError
            return Record(float(t), float(p), c, s, d.get("v"))
        except (ValueError, KeyError, TypeError):
            if line.strip():
                self.bad_lines += 1
            return None

    def read(self, n: int, codec=None) -> list[Record]:
        """Up to ``n`` records (fewer at the end), decoded with ``codec`` when given."""
        out = []
        for r in self._it:
            out.append(Record(r[0], r[1], r[2], r[3], codec.decode(r[4])) if codec is not None else r)
            if len(out) >= n:
                break
        return out

    def __iter__(self):
        return self._it


def open_recording(path: Path) -> Recording:
    if path.is_file() and path.name == MANIFEST:
        path = path.parent
    return Recording(path)

