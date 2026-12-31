"""Recorder, Replay, Recording Info, Recording Seek and Recording Export.

The same processing workflow can consume live or recorded data: record the live source's
outputs with a Recorder (one input per channel), then replace the live source by a Replay
whose outputs have the same names. Replay is a ``virtual`` source, so in deterministic mode
every record and everything it causes downstream finishes before the next one."""
from __future__ import annotations

import asyncio
import bisect
import csv
import json
import math
import os
import time
from pathlib import Path

from quanta.sdk import (CodecError, EventInput, EventOutput, FileRef, Input, Node, NodeError, Output,
                        Parameter)

from .store import RecordingError, RecordingWriter, open_recording, prepare_directory

CAT = "Recording"
NATIVE = {bool: "core.bool", int: "core.int", float: "core.float", str: "core.string", list: "core.list",
          tuple: "core.list", dict: "core.dict", bytes: "core.bytes"}


def base_directory(ctx) -> Path:
    base = ((getattr(ctx, "settings", None) or {}).get("files") or {}).get("base_directory") if ctx else None
    return Path(os.path.expanduser(base)).resolve() if base else Path.cwd()


def resolve_path(value, ctx) -> Path:
    """``~`` expands; relative paths use settings.files.base_directory (like the files extension)."""
    if isinstance(value, FileRef):
        value = value.path
    if not isinstance(value, str) or not value.strip():
        raise NodeError("path is empty")
    p = Path(os.path.expanduser(value.strip()))
    return p if p.is_absolute() else base_directory(ctx) / p


def channel_list(text) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(c).strip() for c in text if str(c).strip()]
    return [c.strip() for c in str(text or "").split(",") if c.strip()]


def _number(payload, what: str, keys=("position", "seconds", "time", "value", "speed")) -> float | None:
    if payload is None:
        return None
    if isinstance(payload, dict):
        for k in keys:
            if k in payload:
                payload = payload[k]
                break
    try:
        v = float(payload)
    except (TypeError, ValueError):
        raise NodeError(f"{what}: expected a number, got {payload!r}") from None
    if not math.isfinite(v):
        raise NodeError(f"{what}: {v} is not a finite number")
    return v


def _open(path: Path) -> "object":
    try:
        return open_recording(path)
    except RecordingError as exc:
        raise NodeError(str(exc)) from None


# ===================================================================== Recorder
class Recorder(Node):
    """Records every new value on its inputs, one channel per input, with its timestamp: the
    value's own time (virtual time in deterministic runs) or, with ``time = wall``, the wall
    clock when it arrived. Add inputs to record more channels; each input's name is the channel.

    The recording is a directory (relative paths use settings.files.base_directory) with a
    JSON manifest and JSON Lines chunks that rotate after ``chunk_records`` records or
    ``chunk_mb`` megabytes, optionally gzip-compressed. Values are stored through registered
    type serializers (numbers, text, lists, dictionaries, bytes, NumPy arrays, audio blocks,
    video frames, files, events...); values without one, and live resources such as camera
    handles, are counted as unserializable and skipped. Disk writes happen on a background
    thread; if the disk cannot keep up, records beyond ``max_queue`` are dropped and counted.

    ``start`` begins a recording (automatic with ``autostart``), ``stop`` finishes it (manifest
    status complete; publishes ``path``), ``flush`` writes everything queued and publishes
    ``info``. A later ``start`` begins a new recording. Ending the run also finishes it; wire a
    source's ``@done`` to ``stop`` to get ``path`` and ``info`` downstream."""
    identifier = "quanta.recording.recorder"
    display_name = "Recorder"
    category = CAT
    auto = "any_new"
    stateful = True
    side_effects = True
    run_in_thread = True
    dynamic_interface = {"inputs": True}
    inputs = {"value": Input("core.any", "recorded as channel 'value'; add inputs for more channels",
                             optional=True)}
    outputs = {"info": Output("core.dict", "records, bytes, dropped, channels... (on start, flush and stop)"),
               "path": Output("core.string", "the recording directory, when a recording stops")}
    event_inputs = {"start": EventInput("begin a recording"), "stop": EventInput("finish the recording"),
                    "flush": EventInput("write queued records and publish info")}
    event_outputs = {"started": EventOutput("payload: info"), "stopped": EventOutput("payload: final info")}
    parameters = {
        "path": Parameter("directory", default="recordings/recording",
                          description="recording directory (relative to settings.files.base_directory)"),
        "autostart": Parameter("bool", default=True, description="start recording with the first value"),
        "existing": Parameter("choice", default="new", choices=("new", "overwrite", "error"),
                              description="when the directory holds a recording: new = path-2, path-3..."),
        "time": Parameter("choice", default="value", choices=("value", "wall"),
                          description="value = each value's own time (virtual in simulations); wall = arrival"),
        "compress": Parameter("bool", default=False, description="gzip the chunks"),
        "chunk_records": Parameter("int", default=10000, minimum=1),
        "chunk_mb": Parameter("float", default=64.0, minimum=0.01, unit="MB"),
        "max_queue": Parameter("int", default=10000, minimum=1, description="records waiting for the disk"),
        "metadata": Parameter("json", default={}, description="stored in the manifest"),
    }

    def reset(self) -> None:
        self._writer: RecordingWriter | None = None
        self._seen: dict[str, int] = {}
        self._started = False
        self._warned: set[str] = set()

    def _start(self, ctx) -> RecordingWriter:
        p = self.parameters
        meta = p["metadata"] if isinstance(p["metadata"], dict) else {"value": p["metadata"]}
        try:
            d = prepare_directory(resolve_path(p["path"], ctx), p["existing"])
            self._writer = RecordingWriter(d, chunk_records=p["chunk_records"],
                                           chunk_bytes=int(p["chunk_mb"] * 1024 * 1024), compress=p["compress"],
                                           max_queue=p["max_queue"], metadata=meta, time_base=p["time"])
        except (RecordingError, OSError) as exc:
            raise NodeError(f"cannot start recording: {exc}") from None
        self._started = True
        ctx.count("recordings")
        ctx.fire("started", self._writer.info())
        return self._writer

    def _stop(self, ctx) -> dict | None:
        w, self._writer = self._writer, None
        if w is None:
            return None
        info = w.close()
        ctx.fire("stopped", info)
        if info.get("error"):
            ctx.log(f"recording failed: {info['error']}", "error")
        return {"info": info, "path": info["path"]}

    def process(self, inputs, ctx):
        port = ctx.event.port if ctx.event is not None else None
        out: dict = {}
        if port == "start":
            if self._writer is None:
                self._start(ctx)
            out = {"info": self._writer.info()}
        elif port == "stop":
            self._record(inputs, ctx)  # values that arrived with the stop request
            return self._stop(ctx) or {}
        elif port == "flush":
            if self._writer is not None:
                self._record(inputs, ctx)
                self._writer.flush()
                out = {"info": self._writer.info()}
            return out
        self._record(inputs, ctx)
        return out

    def _record(self, inputs, ctx) -> None:
        fresh = []
        for name, decl in type(self).inputs.items():
            m = ctx.meta(name)
            v = inputs.get(name)
            if m is None:
                if v is None or ctx.cause == "event":
                    continue  # unit tests without metadata: a passed value counts as new
            elif self._seen.get(name) == m.seq:
                continue
            else:
                self._seen[name] = m.seq
            fresh.append((name, decl, v, m))
        if not fresh:
            return
        w = self._writer
        if w is None:
            if self._started or not self.parameters["autostart"]:
                ctx.count("ignored", len(fresh))  # stopped, or waiting for start
                return
            w = self._start(ctx)
        wall = self.parameters["time"] == "wall"
        codec = ctx.codec
        for name, decl, v, m in fresh:
            t = time.time() if wall else (m.time if m is not None and m.time is not None else ctx.time)
            declared = decl.type if decl.type not in ("core.any",) and not decl.type.startswith("$") else None
            try:
                enc = codec.encode(v, declared)
            except CodecError as exc:
                w.note_unserializable()
                ctx.count("unserializable")
                if name not in self._warned:
                    self._warned.add(name)
                    ctx.log(f"channel {name!r}: {exc}; such values are skipped", "warning")
                continue
            td = codec.type_of(v, declared)
            tid = td.id if td is not None else (declared or NATIVE.get(type(v)))
            if w.record(t, name, enc, tid):
                ctx.count("records")
            else:
                ctx.count("dropped")

    async def teardown(self, ctx):
        w, self._writer = getattr(self, "_writer", None), None
        if w is not None:
            await asyncio.to_thread(w.close)


# ===================================================================== Replay
class Replay(Node):
    """Plays a recording back. Each record is published on ``value`` (with ``channel``, the
    recorded ``time`` and ``position``, seconds since the recording's first record) and on the
    output named like its channel, if there is one: give Replay the output names of the live
    source it stands in for, and the rest of the workflow cannot tell the difference.

    Replay is a virtual source. Its emission time is virtual: ``start_time`` plus the recorded
    spacing, always moving forward (seeking and looping do not move it back). In deterministic
    mode each record and all its consequences finish before the next record.

    ``speed`` paces playback against the wall clock: 1 = original timing, 2 = twice as fast,
    0.5 = slowed down, 0 = as fast as the workflow allows. ``mode = step`` plays one record per
    ``step`` event (payload: a count), for example from the last node's ``@done``. ``advance``
    plays the next ``payload`` seconds of the recording at once and ``tick`` the next
    ``tick_seconds``, so a Virtual Clock's ``tick`` can drive playback (external clock). Also:
    ``pause``, ``resume``, ``seek`` (payload: position in seconds), ``restart`` and
    ``set_speed``. ``loop`` starts again at ``start`` after ``end`` (``loops`` times; 0 = until
    stopped)."""
    identifier = "quanta.recording.replay"
    display_name = "Replay"
    category = CAT
    time_domain = "virtual"
    run_in_thread = False
    dynamic_interface = {"outputs": True}
    outputs = {"value": Output("core.any"), "channel": Output("core.string"),
               "time": Output("core.float", "recorded time"),
               "position": Output("core.float", "seconds since the recording's first record")}
    event_inputs = {"pause": EventInput(), "resume": EventInput(),
                    "step": EventInput("play records (payload: count, default 1)"),
                    "advance": EventInput("play the next payload seconds of the recording"),
                    "tick": EventInput("play the next tick_seconds (for a clock's tick)"),
                    "seek": EventInput("payload: position in seconds"), "restart": EventInput("back to start"),
                    "set_speed": EventInput("payload: playback speed; 0 = as fast as possible")}
    event_outputs = {"record": EventOutput("payload: channel, time, position, sequence"),
                     "end": EventOutput("the end was reached (payload: loop number)"),
                     "state": EventOutput("payload: running, position, speed after a control event")}
    parameters = {
        "path": Parameter("directory", default="recordings/recording"),
        "channels": Parameter("string", default="", description="comma-separated channels to play; empty = all"),
        "speed": Parameter("float", default=1.0, minimum=0.0, runtime_mutable=True,
                           description="1 = original timing, 2 = faster, 0.5 = slower, 0 = as fast as possible"),
        "mode": Parameter("choice", default="free", choices=("free", "step")),
        "autostart": Parameter("bool", default=True, description="free: play at once; step: play the first record"),
        "start": Parameter("float", default=0.0, minimum=0.0, unit="s", description="position to start at"),
        "end": Parameter("float", default=0.0, minimum=0.0, unit="s", description="position to stop at; 0 = the end"),
        "loop": Parameter("bool", default=False),
        "loops": Parameter("int", default=0, minimum=0, description="with loop: number of passes; 0 = unbounded"),
        "tick_seconds": Parameter("float", default=1.0, minimum=0.0, unit="s"),
        "start_time": Parameter("float", default=0.0, unit="s", description="virtual time of the first record"),
        "idle_timeout": Parameter("float", default=0.0, minimum=0.0, unit="s",
                                  description="end after this many wall seconds paused or waiting; 0 = never"),
    }

    def setup(self, ctx):
        self._wake = None

    def _init_state(self) -> None:
        p = self.parameters
        self._running = p["mode"] == "free" and p["autostart"]
        self._steps = 1 if p["mode"] == "step" and p["autostart"] else 0
        self._until: float | None = None   # advance: play through this position
        self._seek: float | None = None
        self._speed = p["speed"]
        self._position = p["start"]
        self._wake = asyncio.Event()

    def state(self) -> dict:
        return {"running": self._running, "position": self._position, "speed": self._speed, "steps": self._steps}

    def process(self, inputs, ctx):
        if self._wake is None:
            self._init_state()
        port = ctx.event.port if ctx.event is not None else "step"
        payload = ctx.event.payload if ctx.event is not None else None
        if port == "pause":
            self._running = False
        elif port == "resume":
            self._running = True
        elif port == "step":
            n = _number(payload, "step", ("count", "steps", "value"))
            n = 1 if n is None else int(n)
            if n < 0:
                raise NodeError("step: the count cannot be negative")
            self._steps += n
        elif port in ("advance", "tick"):
            dt = _number(payload, "advance", ("seconds", "time", "value")) if port == "advance" else None
            dt = self.parameters["tick_seconds"] if dt is None else dt
            if dt < 0:
                raise NodeError("advance: playback cannot go backwards; use seek")
            base = self._until if self._until is not None else self._position
            self._until = base + dt
        elif port == "seek":
            pos = _number(payload, "seek")
            if pos is None or pos < 0:
                raise NodeError("seek: expected a position of 0 seconds or more")
            self._seek, self._until = pos, None
        elif port == "restart":
            self._seek, self._until = self.parameters["start"], None
            self._steps = 1 if self.parameters["mode"] == "step" and self.parameters["autostart"] else 0
        elif port == "set_speed":
            s = _number(payload, "set_speed")
            if s is None or s < 0:
                raise NodeError("set_speed: expected a speed of 0 or more")
            self._speed = s
        self._wake.set()
        ctx.fire("state", self.state())
        return {}

    def _due(self) -> bool:
        return self._seek is not None or self._steps > 0 or self._until is not None or self._running

    async def generate(self, ctx):
        if self._wake is None:
            self._init_state()
        p = self.parameters
        rec = await asyncio.to_thread(_open, resolve_path(p["path"], ctx))
        channels = channel_list(p["channels"]) or None
        end = p["end"] or None
        outs = type(self).outputs
        codec = ctx.codec
        vt = p["start_time"]          # virtual emission time, never decreasing
        last_pos: float | None = None  # position of the last record in this continuous stretch
        wall_last: float | None = None
        passes, played = 0, 0
        cursor, buf = None, []
        while not ctx.cancelled:
            if self._seek is not None:
                self._position, self._seek = self._seek, None
                cursor, buf, last_pos, wall_last = None, [], None, None
            idle = p["idle_timeout"] or None
            if not self._due():
                self._wake.clear()
                if not await ctx.wait_for(self._wake, idle):
                    ctx.count("idle_timeouts")
                    return
                continue
            if cursor is None:
                cursor = rec.cursor(self._position, end, channels)
            if not buf:
                buf = await asyncio.to_thread(cursor.read, 32, codec)
                if cursor.bad_lines:
                    ctx.count("bad_lines", cursor.bad_lines)
                    cursor.bad_lines = 0
                if not buf:  # the end
                    passes += 1
                    await ctx.emit({}, {"end": passes}, time=vt)
                    if p["loop"] and played and (p["loops"] == 0 or passes < p["loops"]):
                        ctx.count("loops")
                        self._seek, played = p["start"], 0
                        continue
                    return  # (an empty pass ends looping: nothing to play)
                continue
            r = buf[0]
            if self._until is not None and r.position > self._until + 1e-12:
                self._position, self._until = self._until, None  # advanced through; wait for more
                continue
            stepped = self._steps > 0
            gap = 0.0 if last_pos is None else max(0.0, r.position - last_pos)
            speed = self._speed
            if speed > 0 and not stepped and self._until is None and wall_last is not None and gap > 0:
                delay = wall_last + gap / speed - time.monotonic()
                if delay > 0:  # a control event interrupts the wait
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), delay)
                        continue
                    except asyncio.TimeoutError:
                        pass
            if self._seek is not None:
                continue
            buf.pop(0)
            if stepped:
                self._steps -= 1
            vt += gap
            last_pos, self._position = r.position, r.position
            played += 1
            values = {"value": r.value, "channel": r.channel, "time": r.t, "position": r.position}
            outputs = {k: v for k, v in values.items() if k in outs}
            if r.channel in outs:
                outputs[r.channel] = r.value
            ctx.count("records")
            await ctx.emit(outputs, {"record": {"channel": r.channel, "time": r.t, "position": r.position,
                                                "sequence": r.sequence}}, time=vt)
            wall_last = time.monotonic()


# ===================================================================== Info
class RecordingInfo(Node):
    """What a recording holds: channels with their types and record counts, duration, number of
    records, bytes, dropped and unserializable counts, status (``recording`` means it was not
    closed; chunks the manifest does not list yet are still found and counted)."""
    identifier = "quanta.recording.info"
    display_name = "Recording Info"
    category = CAT
    inputs = {"path": Input("core.string", "overrides the path parameter (e.g. Recorder.path)", optional=True)}
    outputs = {"info": Output("core.dict"), "channels": Output("core.list"),
               "duration": Output("core.float", "seconds"),
               "records": Output("core.int")}
    parameters = {"path": Parameter("directory", default="recordings/recording")}

    def process(self, inputs, ctx):
        rec = _open(resolve_path(inputs.get("path") or self.parameters["path"], ctx))
        info = rec.info()
        return {"info": info, "channels": sorted(info["channels"]), "duration": rec.duration,
                "records": int(info.get("records") or 0)}


# ===================================================================== Seek
class RecordingSeek(Node):
    """Random access: the value of every channel at ``position`` (seconds since the recording's
    first record): the latest record at or before it (``match = previous``) or the closest one
    (``nearest``). Drive ``position`` from a clock's ``time`` to sample a recording on any
    schedule. Values are on ``values`` (channel -> value) and on outputs named like channels.
    The index is built once per run; values are read from disk on demand."""
    identifier = "quanta.recording.seek"
    display_name = "Recording Seek"
    category = CAT
    stateful = True
    dynamic_interface = {"outputs": True}
    inputs = {"position": Input("core.float", "seconds since the first record")}
    outputs = {"values": Output("core.dict", "channel -> value (missing before a channel's first record)"),
               "time": Output("core.float", "recorded time of the latest record used"),
               "found": Output("core.int", "number of channels with a value")}
    parameters = {"path": Parameter("directory", default="recordings/recording"),
                  "channels": Parameter("string", default="", description="comma-separated; empty = all"),
                  "match": Parameter("choice", default="previous", choices=("previous", "nearest"))}

    def reset(self) -> None:
        self._rec = None
        self._index = None
        self._cache: dict[str, tuple] = {}

    def process(self, inputs, ctx):
        pos = _number(inputs.get("position"), "position")
        if pos is None:
            raise NodeError("position is required")
        if self._rec is None:
            self._rec = _open(resolve_path(self.parameters["path"], ctx))
            self._index = self._rec.index(channel_list(self.parameters["channels"]) or None)
        nearest = self.parameters["match"] == "nearest"
        values, latest = {}, None
        for ch, (ps, refs) in self._index.items():
            i = bisect.bisect_right(ps, pos + 1e-12) - 1
            if nearest and i + 1 < len(ps) and (i < 0 or ps[i + 1] - pos < pos - ps[i]):
                i += 1
            if i < 0:
                continue
            hit = self._cache.get(ch)
            if hit is None or hit[0] != i:
                hit = (i, self._rec.read_at(refs[i], ctx.codec))
                self._cache[ch] = hit
            r = hit[1]
            values[ch] = r.value
            latest = r.t if latest is None else max(latest, r.t)
        outs = type(self).outputs
        result = {"values": values, "time": latest, "found": len(values)}
        result.update({ch: v for ch, v in values.items() if ch in outs and ch not in ("values", "time", "found")})
        return {k: v for k, v in result.items() if k in outs}


# ===================================================================== Export
def plain(v, codec, max_elements: int):
    """A JSON-friendly view of a decoded value: arrays as nested lists (or a summary when
    larger than ``max_elements``), other registered types through their metadata."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, (list, tuple)):
        return [plain(x, codec, max_elements) for x in v]
    if isinstance(v, dict):
        return {str(k): plain(x, codec, max_elements) for k, x in v.items()}
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": len(v)}
    shape, tolist = getattr(v, "shape", None), getattr(v, "tolist", None)
    if shape is not None and callable(tolist) and not isinstance(v, type):
        size = getattr(v, "size", None) or 0
        if size <= max_elements:
            return plain(tolist(), codec, max_elements)
        return {"shape": list(shape), "dtype": str(getattr(v, "dtype", "")), "elements": int(size)}
    td = codec.type_of(v)
    if td is not None and td.metadata is not None:
        try:
            return plain(td.metadata(v), codec, max_elements)
        except Exception:
            pass
    return repr(v)


class RecordingExport(Node):
    """Exports a recording (or a time range and some channels of it) for other tools:
    ``csv`` (columns time, position, channel, sequence, value; non-scalar values as JSON),
    ``jsonl`` (one object per record) or ``json`` (one array). Values are converted to plain
    data: NumPy arrays become lists up to ``max_elements`` elements (larger ones a shape
    summary); audio blocks, video frames and other registered types their metadata. The
    recording itself stays the lossless copy."""
    identifier = "quanta.recording.export"
    display_name = "Recording Export"
    category = CAT
    side_effects = True
    inputs = {"path": Input("core.string", "overrides the path parameter (e.g. Recorder.path)", optional=True)}
    outputs = {"file": Output("core.file"), "rows": Output("core.int")}
    parameters = {
        "path": Parameter("directory", default="recordings/recording"),
        "output": Parameter("file", default="", description="export file; empty = export.<format> in the recording"),
        "format": Parameter("choice", default="csv", choices=("csv", "jsonl", "json")),
        "channels": Parameter("string", default="", description="comma-separated; empty = all"),
        "start": Parameter("float", default=0.0, minimum=0.0, unit="s"),
        "end": Parameter("float", default=0.0, minimum=0.0, unit="s", description="0 = the end"),
        "max_elements": Parameter("int", default=10000, minimum=0),
    }

    def process(self, inputs, ctx):
        p = self.parameters
        rec = _open(resolve_path(inputs.get("path") or p["path"], ctx))
        fmt = p["format"]
        out = resolve_path(p["output"], ctx) if p["output"] else rec.directory / f"export.{fmt}"
        cur = rec.cursor(p["start"], p["end"] or None, channel_list(p["channels"]) or None)
        codec, n = ctx.codec, 0
        tmp = out.with_name(out.name + ".part")
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f) if fmt == "csv" else None
                if w is not None:
                    w.writerow(["time", "position", "channel", "sequence", "value"])
                elif fmt == "json":
                    f.write("[")
                for r in cur:
                    v = plain(codec.decode(r.value), codec, p["max_elements"])
                    if w is not None:
                        cell = v if isinstance(v, (int, float, str)) or v is None else json.dumps(v)
                        w.writerow([r.t, r.position, r.channel, r.sequence,
                                    "" if cell is None else cell])
                    else:
                        line = json.dumps({"time": r.t, "position": r.position, "channel": r.channel,
                                           "sequence": r.sequence, "value": v})
                        f.write(("," if n else "") + "\n" + line if fmt == "json" else line + "\n")
                    n += 1
                if fmt == "json":
                    f.write("\n]\n")
            os.replace(tmp, out)
        except OSError as exc:
            raise NodeError(f"cannot export to {out}: {exc}") from None
        finally:
            if tmp.exists():
                tmp.unlink()
        if cur.bad_lines:
            ctx.count("bad_lines", cur.bad_lines)
        ctx.count("rows", n)
        mime = {"csv": "text/csv", "jsonl": "application/x-ndjson", "json": "application/json"}[fmt]
        return {"file": FileRef(str(out), mime), "rows": n}


RECORDING_NODES = [Recorder, Replay, RecordingInfo, RecordingSeek, RecordingExport]
