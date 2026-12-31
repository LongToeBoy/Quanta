"""Audio nodes."""
from __future__ import annotations

import asyncio

import numpy as np

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter, Resource

from .common import (ARRAY, BLOCK, BLOCK_INPUTS, CAT, STREAM, AudioBlock, device_params, from_float,
                     is_simulated, load_sounddevice, make_block, resolve_path, samples_from, to_float32)
from .simulated import SIMULATED_DEVICES
from .streams import AudioStream, open_stream

MAX_FILE_SAMPLES = 200_000_000


class AudioDeviceList(Node):
    """Audio devices known to PortAudio (index, name, host API, channel counts, default sample
    rate and latencies) plus the simulated devices. Device names and indices are accepted by the
    ``device`` parameter of Microphone Input and Speaker Output."""
    identifier = "quanta.audio.devices"
    display_name = "Audio Device List"
    category = CAT
    outputs = {"devices": Output("core.list", description="one dictionary per device"),
               "inputs": Output("core.list", description="names of devices with input channels"),
               "outputs": Output("core.list", description="names of devices with output channels"),
               "default_input": Output("core.string"), "default_output": Output("core.string"),
               "error": Output("core.string", description="why PortAudio could not be queried")}
    parameters = {"include_simulated": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        devices, error, d_in, d_out = [], "", "", ""
        try:
            sd = load_sounddevice()
            apis = [a["name"] for a in sd.query_hostapis()]
            for d in sd.query_devices():
                devices.append({"index": d["index"], "name": d["name"], "hostapi": apis[d["hostapi"]],
                                "max_input_channels": d["max_input_channels"],
                                "max_output_channels": d["max_output_channels"],
                                "default_samplerate": d["default_samplerate"],
                                "default_low_input_latency": d["default_low_input_latency"],
                                "default_high_input_latency": d["default_high_input_latency"],
                                "default_low_output_latency": d["default_low_output_latency"],
                                "default_high_output_latency": d["default_high_output_latency"],
                                "simulated": False})
            i, o = sd.default.device
            d_in = next((d["name"] for d in devices if d["index"] == i), "")
            d_out = next((d["name"] for d in devices if d["index"] == o), "")
        except Exception as exc:
            error = str(exc)
            ctx.log(f"audio devices unavailable: {exc}", level="warning")
        if self.parameters["include_simulated"]:
            devices += [dict(d) for d in SIMULATED_DEVICES]
        return {"devices": devices, "default_input": d_in, "default_output": d_out, "error": error,
                "inputs": [d["name"] for d in devices if d["max_input_channels"] > 0],
                "outputs": [d["name"] for d in devices if d["max_output_channels"] > 0]}


class MicrophoneInput(Node):
    """Captures audio as a stream of blocks (a streaming node; starts when the run starts and
    restarts on @exec). The driver callback copies each block into a queue of ``queue_blocks``
    blocks and returns at once; when the workflow falls behind and the queue is full, ``overflow``
    drops the oldest or the newest block, counted as ``dropped_blocks`` (the next block's frame
    index shows the gap). Driver-side overflows are counted as ``overflows`` and fire
    ``overflow``. Each block is emitted as ``block`` and ``samples`` (frames x channels) with the
    capture time as the emission time. ``max_blocks`` stops after that many blocks."""
    identifier = "quanta.audio.microphone"
    display_name = "Microphone Input"
    category = CAT
    side_effects = True
    streaming = True
    run_in_thread = False
    outputs = {"stream": Output(STREAM), "block": Output(BLOCK), "samples": Output(ARRAY)}
    event_outputs = {"started": EventOutput(description="payload: the stream information"),
                     "received": EventOutput(description="payload: the block sequence number"),
                     "overflow": EventOutput(description="payload: total driver overflows"),
                     "stopped": EventOutput(description="payload: blocks captured")}
    parameters = {**device_params("input"),
                  "queue_blocks": Parameter("int", default=32, minimum=1, maximum=100000),
                  "overflow": Parameter("choice", default="drop_oldest", choices=("drop_oldest", "drop_newest")),
                  "max_blocks": Parameter("int", default=0, minimum=0, description="0: until the run stops")}

    def setup(self, ctx):
        self._stream = None
        self._audio = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()
        if self._audio is not None:
            self._audio.interrupt()

    async def process(self, inputs, ctx):
        p = self.parameters
        if self._stream is not None:
            self._stream.cancel()
        if self._audio is not None:
            old, self._audio = self._audio, None
            await asyncio.to_thread(old.close, "restarted")  # stopping a driver stream can block
        kw = dict(queue_blocks=p["queue_blocks"], overflow=p["overflow"])
        if is_simulated(p["device"]):
            audio = open_stream("input", p, **kw)
        else:
            audio = await asyncio.to_thread(open_stream, "input", p, **kw)
        audio = ctx.own(audio)
        self._audio = audio
        audio.attach_loop(asyncio.get_running_loop())
        if audio.simulated:
            audio.start()
        else:
            await asyncio.to_thread(audio.start)
        limit = p["max_blocks"]

        async def body(stream):
            await stream.emit({}, {"started": audio.describe()})
            seq = expected = 0
            seen = {"overflows": 0, "dropped_blocks": 0}

            async def flush():
                for name in seen:
                    now = getattr(audio, name)
                    if now > seen[name]:
                        stream.count(name, now - seen[name])
                        seen[name] = now
                        if name == "overflows":
                            await stream.emit({}, {"overflow": now})

            try:
                while not stream.cancelled and not audio.closed and (not limit or seq < limit):
                    item = await audio.next_block(0.2)
                    await flush()
                    if item is None:
                        continue
                    data, t, frame = item
                    blk = make_block(data, audio.sample_rate, time=t, sequence=seq, frame=frame,
                                     dropped=max(0, frame - expected))
                    expected = frame + len(data)
                    await stream.emit({"block": blk, "samples": blk.samples}, {"received": seq}, time=t)
                    seq += 1
                await flush()
            finally:
                if limit and seq >= limit:
                    await asyncio.to_thread(audio.close, "max_blocks reached")
            await stream.emit({}, {"stopped": seq})

        self._stream = ctx.stream(body)
        return {"stream": audio}


class SpeakerOutput(Node):
    """Plays audio blocks or sample arrays. The stream opens on the first activation with the
    data's sample rate and channel count (or ``channels``); mono data is copied to every channel.
    Frames go into a playback buffer of ``buffer_seconds`` that the driver callback reads without
    blocking; when it runs dry the callback plays silence (``silent_frames``). When the buffer is
    full, ``when_full`` waits up to ``timeout`` (backpressure), or drops the newest or oldest
    frames (``dropped_frames``). At the end of a run that was not cancelled, ``drain`` waits for
    the buffer to finish playing."""
    identifier = "quanta.audio.speaker"
    display_name = "Speaker Output"
    category = CAT
    side_effects = True
    stateful = True
    inputs = BLOCK_INPUTS
    outputs = {"stream": Output(STREAM), "queued": Output("core.float", description="seconds waiting to play")}
    event_outputs = {"dropped": EventOutput(description="payload: frames dropped by this write")}
    parameters = {**device_params("output"),
                  "buffer_seconds": Parameter("float", default=1.0, minimum=0.01, maximum=600.0, unit="s"),
                  "when_full": Parameter("choice", default="wait", choices=("wait", "drop_newest", "drop_oldest")),
                  "timeout": Parameter("float", default=5.0, minimum=0.0, unit="s"),
                  "drain": Parameter("bool", default=True),
                  "drain_timeout": Parameter("float", default=30.0, minimum=0.0, unit="s")}

    def setup(self, ctx):
        self.reset()

    def reset(self):
        self._audio = None
        self._silent = 0

    def cancel(self):
        if self._audio is not None:
            self._audio.interrupt()

    def process(self, inputs, ctx):
        p = self.parameters
        data, rate, _ = samples_from(inputs, p["sample_rate"])
        a = self._audio
        if a is None or a.closed:
            ch = p["channels"] or data.shape[1]
            a = ctx.own(open_stream("output", p, channels=ch, sample_rate=rate, buffer_seconds=p["buffer_seconds"]))
            a.start()
            self._audio, self._silent = a, 0
        if rate != a.sample_rate:
            raise NodeError(f"sample rate {rate} Hz does not match the open stream ({a.sample_rate} Hz)")
        if data.shape[1] != a.channels:
            if data.shape[1] != 1:
                raise NodeError(f"{data.shape[1]} channels do not match the stream's {a.channels}")
            data = np.repeat(data, a.channels, axis=1)
        data = from_float(to_float32(data), a.sample_format)
        dropped = a.write(data, p["when_full"], p["timeout"])
        if dropped:
            ctx.count("dropped_frames", dropped)
            ctx.fire("dropped", dropped)
        if a.silent_frames > self._silent:
            ctx.count("silent_frames", a.silent_frames - self._silent)
            self._silent = a.silent_frames
        return {"stream": a, "queued": a.queued_frames / a.sample_rate}

    async def teardown(self, ctx):
        a = self._audio
        if a is not None and not a.closed and self.parameters["drain"] and not ctx.cancelled:
            wait = min(self.parameters["drain_timeout"], a.queued_frames / a.sample_rate + 1.0)
            await asyncio.to_thread(a.drain, wait)


class AudioFileRead(Node):
    """Reads an audio file (WAV, FLAC, OGG/Vorbis, AIFF and the other formats of libsndfile;
    MP3 with libsndfile 1.1 or later). ``start`` and ``frames`` select a range; ``dtype`` float
    formats scale to [-1, 1], integer formats keep the integer samples."""
    identifier = "quanta.audio.file_read"
    display_name = "Audio File Read"
    category = CAT
    inputs = {"path": Input("core.string", "overrides the parameter", optional=True)}
    outputs = {"block": Output(BLOCK), "samples": Output(ARRAY), "sample_rate": Output("core.int"),
               "channels": Output("core.int"), "frames": Output("core.int"), "duration": Output("core.float"),
               "format": Output("core.string"), "subtype": Output("core.string")}
    parameters = {"path": Parameter("file", default="", description="relative to settings.files.base_directory"),
                  "start": Parameter("int", default=0, minimum=0, unit="frames"),
                  "frames": Parameter("int", default=0, minimum=0, unit="frames", description="0: to the end"),
                  "dtype": Parameter("choice", default="float32", choices=("float32", "float64", "int32", "int16"))}

    def process(self, inputs, ctx):
        import soundfile as sf
        p = self.parameters
        path = resolve_path(inputs.get("path") or p["path"], ctx)
        try:
            with sf.SoundFile(str(path)) as f:
                total = max(0, f.frames - p["start"])
                n = min(total, p["frames"]) if p["frames"] else total
                if n * f.channels > MAX_FILE_SAMPLES:
                    raise NodeError(f"{n:,} frames x {f.channels} channels is more than {MAX_FILE_SAMPLES:,} "
                                    "samples; read a range with start and frames")
                if p["start"]:
                    f.seek(min(p["start"], f.frames))
                data = f.read(n, dtype=p["dtype"], always_2d=True)
                rate, ch, fmt, sub = f.samplerate, f.channels, f.format, f.subtype
        except NodeError:
            raise
        except (sf.LibsndfileError, RuntimeError, OSError) as exc:
            raise NodeError(f"cannot read {path}: {exc}") from None
        blk = make_block(data, rate, time=None, sequence=0, frame=p["start"])
        return {"block": blk, "samples": blk.samples, "sample_rate": rate, "channels": ch, "frames": len(data),
                "duration": len(data) / rate, "format": fmt, "subtype": sub}


class _SoundFile(Resource):
    kind = "audio-file"

    def __init__(self, f, path):
        super().__init__(str(path))
        self.f = f

    def _release(self):
        self.f.close()


SUBTYPES = ("PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE", "PCM_U8", "VORBIS")


class AudioFileWrite(Node):
    """Writes audio blocks or sample arrays to a file. The file opens on the first activation of
    a run with the data's sample rate and channel count; every activation appends; it closes at
    the end of the run. ``format`` auto picks it from the file extension. Float samples are
    expected in [-1, 1]."""
    identifier = "quanta.audio.file_write"
    display_name = "Audio File Write"
    category = CAT
    side_effects = True
    stateful = True
    inputs = {**BLOCK_INPUTS, "path": Input("core.string", "overrides the parameter", optional=True)}
    outputs = {"path": Output("core.string"), "frames": Output("core.int", description="frames written so far")}
    event_outputs = {"written": EventOutput(description="payload: frames written by this activation")}
    parameters = {"path": Parameter("file", default="recording.wav", description="relative to settings.files.base_directory"),
                  "sample_rate": Parameter("int", default=48000, minimum=1000, maximum=768000, unit="Hz",
                                           description="for samples input"),
                  "format": Parameter("choice", default="auto", choices=("auto", "WAV", "FLAC", "OGG", "AIFF", "W64", "RF64")),
                  "subtype": Parameter("choice", default="PCM_16", choices=SUBTYPES),
                  "overwrite": Parameter("bool", default=False)}

    def setup(self, ctx):
        self._file = None
        self._frames = 0

    def reset(self):
        self._file, self._frames = None, 0

    def process(self, inputs, ctx):
        import soundfile as sf
        p = self.parameters
        data, rate, _ = samples_from(inputs, p["sample_rate"])
        if self._file is None or self._file.closed:
            path = resolve_path(inputs.get("path") or p["path"], ctx)
            if path.exists() and not p["overwrite"]:
                raise NodeError(f"{path} exists; enable overwrite to replace it")
            fmt = None if p["format"] == "auto" else p["format"]
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                f = sf.SoundFile(str(path), "w", samplerate=rate, channels=data.shape[1], subtype=p["subtype"], format=fmt)
            except (sf.LibsndfileError, RuntimeError, OSError, TypeError, ValueError) as exc:
                raise NodeError(f"cannot create {path}: {exc}") from None
            self._file = ctx.own(_SoundFile(f, path))
            self._rate, self._channels, self._frames = rate, data.shape[1], 0
        if rate != self._rate or data.shape[1] != self._channels:
            raise NodeError(f"data is {rate} Hz x {data.shape[1]} channels; the file is {self._rate} Hz x {self._channels}")
        with self._file.use():
            self._file.f.write(data if data.dtype.kind != "u" else to_float32(data))
        self._frames += len(data)
        ctx.fire("written", len(data))
        return {"path": self._file.label, "frames": self._frames}

    def teardown(self, ctx):
        if self._file is not None:
            self._file.close("finished")


class AudioBuffer(Node):
    """A sliding window over incoming audio: keeps the last ``frames`` frames and outputs them
    as one array (oldest first), for example to feed an FFT. With ``hop`` the window is output
    only after that many new frames (if a block covers several hops, only the newest window is
    output and the rest are counted as ``skipped_windows``); ``wait_full`` holds output until
    the window is full. The output is a fresh read-only array; the buffer is never shared."""
    identifier = "quanta.audio.buffer"
    display_name = "Audio Buffer"
    category = CAT
    stateful = True
    run_in_thread = False
    inputs = BLOCK_INPUTS
    outputs = {"window": Output(ARRAY), "block": Output(BLOCK), "filled": Output("core.int")}
    event_outputs = {"ready": EventOutput(description="payload: window sequence number")}
    parameters = {"frames": Parameter("int", default=4096, minimum=1, maximum=50_000_000),
                  "hop": Parameter("int", default=0, minimum=0, description="0: output on every input"),
                  "wait_full": Parameter("bool", default=True),
                  "sample_rate": Parameter("int", default=48000, minimum=1, description="for samples input")}

    def reset(self):
        self._buf = None
        self._pos = self._filled = self._since = self._total = self._seq = 0
        self._time = None

    def process(self, inputs, ctx):
        p = self.parameters
        data, rate, blk = samples_from(inputs, p["sample_rate"])
        n = p["frames"]
        if self._buf is None or self._buf.shape[1] != data.shape[1] or self._buf.dtype != data.dtype or rate != self._rate:
            if self._buf is not None:
                ctx.log("audio format changed; buffer restarted", level="warning")
            self._buf = np.zeros((n, data.shape[1]), dtype=data.dtype)
            self._pos = self._filled = self._since = self._total = 0
            self._time = None
            self._rate = rate
        k = len(data)
        if k >= n:
            self._buf[:] = data[-n:]
            self._pos = 0
        else:
            end = self._pos + k
            if end <= n:
                self._buf[self._pos:end] = data
            else:
                cut = n - self._pos
                self._buf[self._pos:] = data[:cut]
                self._buf[:k - cut] = data[cut:]
            self._pos = end % n
        just_full = self._filled < n <= self._filled + k
        self._filled = min(n, self._filled + k)
        self._total += k
        self._since += k
        if blk is not None and blk.time is not None:
            self._time = blk.time + (k / rate) - self._filled / rate
        if p["wait_full"] and self._filled < n:
            return {"filled": self._filled}
        hop = p["hop"]
        if hop and p["wait_full"] and just_full:
            self._since = min(self._since, hop)  # hops before the first full window are not skipped
        if hop:
            if self._since < hop:
                return {"filled": self._filled}
            skipped = self._since // hop - 1
            if skipped:
                ctx.count("skipped_windows", skipped)
            self._since %= hop
        else:
            self._since = 0
        if self._filled < n:
            window = self._buf[:self._filled].copy()
        else:
            window = np.concatenate((self._buf[self._pos:], self._buf[:self._pos]))
        out = make_block(window, rate, time=self._time, sequence=self._seq, frame=self._total - self._filled)
        self._seq += 1
        ctx.fire("ready", out.sequence)
        return {"window": out.samples, "block": out, "filled": self._filled}


class AudioStreamInfo(Node):
    """Information about an audio stream handle and/or an audio block: sample rate, channels,
    block size, sample format, device, input and output latency (seconds), and the loss counters
    (driver overflows and underflows, dropped blocks and frames). A block adds frames, duration,
    time, sequence and dropped frames."""
    identifier = "quanta.audio.info"
    display_name = "Audio Stream Information"
    category = CAT
    run_in_thread = False
    inputs = {"stream": Input(STREAM, optional=True), "block": Input(BLOCK, optional=True)}
    outputs = {"info": Output("core.dict"), "sample_rate": Output("core.int"), "channels": Output("core.int"),
               "block_size": Output("core.int"), "sample_format": Output("core.string"),
               "device": Output("core.string"), "input_latency": Output("core.float"),
               "output_latency": Output("core.float"), "frames": Output("core.int"),
               "duration": Output("core.float"), "time": Output("core.float"), "sequence": Output("core.int")}

    def process(self, inputs, ctx):
        s, b = inputs.get("stream"), inputs.get("block")
        if s is None and b is None:
            raise NodeError("connect stream or block")
        info: dict = {}
        if s is not None:
            if not isinstance(s, AudioStream):
                raise NodeError(f"stream: expected an audio stream, got {type(s).__name__}")
            info.update(s.describe())
            info["stream_frames"] = info.pop("frames")
        if b is not None:
            if not isinstance(b, AudioBlock):
                raise NodeError(f"block: expected an audio block, got {type(b).__name__}")
            bd = b.describe()
            dtype = bd.pop("dtype")
            info.update(bd)
            info.setdefault("sample_format", dtype)
            info.setdefault("block_size", bd["frames"])
        out = {"info": info}
        for k in ("sample_rate", "channels", "block_size", "sample_format", "device", "input_latency",
                  "output_latency", "frames", "duration", "time", "sequence"):
            if info.get(k) is not None:
                out[k] = info[k]
        return out


NODES = [AudioDeviceList, MicrophoneInput, SpeakerOutput, AudioFileRead, AudioFileWrite, AudioBuffer, AudioStreamInfo]
