"""Audio blocks, sample conversions, device names and paths."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from quanta.sdk import FileRef, Input, NodeError, Parameter, TypeDef

ARRAY = "quanta.numpy.ndarray"
BLOCK = "quanta.audio.block"
STREAM = "quanta.audio.stream"
CAT = "Hardware/Audio"
SAMPLE_FORMATS = ("float32", "int32", "int16", "int8", "uint8")
SIM_INPUTS = ("sine", "noise", "silence", "chirp")
SIM_OUTPUTS = ("null",)


@dataclass(frozen=True, eq=False)
class AudioBlock:
    """A run of audio frames. ``samples`` has shape (frames, channels) and is read-only.

    ``time`` is the wall-clock time (Unix seconds) of the first frame when the source knows it,
    ``sequence`` counts blocks from 0, ``frame`` is the index of the first frame since the stream
    started (so ``frame`` gaps reveal dropped blocks) and ``dropped`` is the number of frames
    lost immediately before this block."""
    samples: np.ndarray
    sample_rate: int
    time: float | None = None
    sequence: int = 0
    frame: int = 0
    dropped: int = 0

    @property
    def frames(self) -> int:
        return int(self.samples.shape[0])

    @property
    def channels(self) -> int:
        return int(self.samples.shape[1])

    @property
    def duration(self) -> float:
        return self.frames / self.sample_rate

    def describe(self) -> dict:
        return {"frames": self.frames, "channels": self.channels, "sample_rate": self.sample_rate,
                "dtype": str(self.samples.dtype), "duration": self.duration, "time": self.time,
                "sequence": self.sequence, "frame": self.frame, "dropped": self.dropped}

    def __repr__(self) -> str:
        return (f"<AudioBlock {self.frames}x{self.channels} {self.samples.dtype} @{self.sample_rate} Hz "
                f"seq {self.sequence}>")


def make_block(samples, sample_rate: int, **kw) -> AudioBlock:
    a = np.asarray(samples)
    if a.ndim == 1:
        a = a[:, None]
    if a.ndim != 2:
        raise NodeError(f"audio samples need shape (frames, channels), got {a.shape}")
    if a.flags.writeable:
        a = a.view()
        a.flags.writeable = False
    return AudioBlock(a, int(sample_rate), **kw)


BLOCK_TYPE = TypeDef(
    BLOCK, "Audio block", "#ef6c00",
    "Audio frames with sample rate, time, sequence and frame index. samples is a read-only "
    "NumPy array of shape (frames, channels).",
    validator=lambda v: isinstance(v, AudioBlock), metadata=lambda b: b.describe(),
    preview=lambda b: {"kind": "text", "text": repr(b)},
    # the samples array stays inside the dict; the value codec encodes it as a NumPy array
    serialize=lambda b: {"samples": b.samples, "sample_rate": b.sample_rate, "time": b.time,
                         "sequence": b.sequence, "frame": b.frame, "dropped": b.dropped},
    deserialize=lambda d: make_block(d["samples"], int(d["sample_rate"]), time=d.get("time"),
                                     sequence=int(d.get("sequence", 0)), frame=int(d.get("frame", 0)),
                                     dropped=int(d.get("dropped", 0))))

BLOCK_INPUTS = {"block": Input(BLOCK, optional=True),
                "samples": Input(ARRAY, "(frames, channels) or (frames,); needs sample_rate", optional=True)}


def samples_from(inputs, sample_rate: int) -> tuple[np.ndarray, int, AudioBlock | None]:
    """(frames x channels samples, rate, block) from a ``block`` or a ``samples`` input."""
    b = inputs.get("block")
    if b is not None:
        if not isinstance(b, AudioBlock):
            raise NodeError(f"block: expected an audio block, got {type(b).__name__}")
        return b.samples, b.sample_rate, b
    s = inputs.get("samples")
    if s is None:
        raise NodeError("connect block or samples")
    a = np.asarray(s)
    if a.ndim == 1:
        a = a[:, None]
    if a.ndim != 2 or a.dtype.kind not in "iuf":
        raise NodeError(f"samples: expected a real array of shape (frames, channels), got {a.dtype} {a.shape}")
    return a, sample_rate, None


def to_float32(a: np.ndarray) -> np.ndarray:
    """Samples scaled to float32 in [-1, 1)."""
    if a.dtype.kind == "f":
        return a.astype(np.float32, copy=False)
    if a.dtype == np.uint8:
        return (a.astype(np.float32) - 128.0) / 128.0
    if a.dtype.kind in "iu":
        return a.astype(np.float32) / float(2 ** (8 * a.dtype.itemsize - 1))
    raise NodeError(f"samples of dtype {a.dtype} are not audio")


def from_float(a: np.ndarray, dtype: str) -> np.ndarray:
    dt = np.dtype(dtype)
    if dt.kind == "f":
        return a.astype(dt, copy=False)
    full = float(2 ** (8 * dt.itemsize - 1))
    x = np.clip(np.round(a * full), -full, full - 1)
    return (x + 128).astype(dt) if dt == np.uint8 else x.astype(dt)


def is_simulated(device: str) -> bool:
    return isinstance(device, str) and device.startswith("sim://")


def parse_device(device: str):
    """sounddevice device: None (default), an index, or a (sub)string of the device name."""
    d = (device or "").strip()
    if not d:
        return None
    return int(d) if d.isdigit() else d


def load_sounddevice():
    try:
        import sounddevice as sd
    except OSError as exc:  # the wheel bundles PortAudio on Windows/macOS; Linux needs libportaudio2
        raise NodeError(f"PortAudio is not available ({exc}); install libportaudio2 or use a sim:// device") from None
    return sd


def device_params(direction: str) -> dict:
    sims = SIM_INPUTS if direction == "input" else SIM_OUTPUTS
    return {
        "device": Parameter("string", default="", description=(
            f"empty: the default {direction}; a device index or part of its name (see Audio Device List); "
            f"or a simulated device: {', '.join('sim://' + s for s in sims)}")),
        "sample_rate": Parameter("int", default=48000, minimum=1000, maximum=768000, unit="Hz"),
        "channels": Parameter("int", default=1 if direction == "input" else 0, minimum=0 if direction == "output" else 1,
                              maximum=64, description="0: from the data" if direction == "output" else ""),
        "block_size": Parameter("int", default=1024, minimum=0, maximum=1 << 20, unit="frames",
                                description="frames per callback; 0 lets the driver choose"),
        "sample_format": Parameter("choice", default="float32", choices=SAMPLE_FORMATS),
        "latency": Parameter("choice", default="high", choices=("low", "high"),
                             description="the device's suggested low or high (more robust) latency"),
    }


def base_directory(ctx) -> Path:
    base = ((ctx.settings or {}).get("files") or {}).get("base_directory") if ctx is not None else None
    return Path(os.path.expanduser(base)).resolve() if base else Path.cwd()


def resolve_path(value, ctx) -> Path:
    """Like the files extension: ``~`` expands, relative paths use settings.files.base_directory."""
    if isinstance(value, FileRef):
        value = value.path
    if not isinstance(value, str) or not value.strip():
        raise NodeError("path is empty")
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else base_directory(ctx) / p
