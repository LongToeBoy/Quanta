"""Video frames, color conversions, OpenCV loading and paths."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from quanta.sdk import FileRef, Input, NodeError, TypeDef

ARRAY = "quanta.numpy.ndarray"
FRAME = "quanta.video.frame"
CAMERA = "quanta.video.camera"
CAT = "Hardware/Video"
COLORS = ("bgr", "rgb", "gray")
MAX_PIXELS = 100_000_000


@dataclass(frozen=True, eq=False)
class VideoFrame:
    """One image with its timing. ``image`` is a read-only uint8 array of shape (height, width, 3)
    for ``bgr`` (OpenCV's order) and ``rgb``, or (height, width) for ``gray``.

    ``time`` is the wall-clock time (Unix seconds) the frame was grabbed (for files: the start
    time plus the frame's position), ``sequence`` counts delivered frames from 0, ``index`` is the
    source's frame number (gaps reveal dropped frames), ``dropped`` is the number of frames lost
    immediately before this one and ``position`` the time in seconds since the source started."""
    image: np.ndarray
    color: str = "bgr"
    time: float | None = None
    sequence: int = 0
    index: int = 0
    dropped: int = 0
    fps: float = 0.0
    position: float = 0.0
    source: str = ""

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def channels(self) -> int:
        return 1 if self.image.ndim == 2 else int(self.image.shape[2])

    def describe(self) -> dict:
        return {"width": self.width, "height": self.height, "channels": self.channels, "color": self.color,
                "dtype": str(self.image.dtype), "time": self.time, "sequence": self.sequence,
                "index": self.index, "dropped": self.dropped, "fps": self.fps, "position": self.position,
                "source": self.source}

    def __repr__(self) -> str:
        return f"<VideoFrame {self.width}x{self.height} {self.color} seq {self.sequence} index {self.index}>"


def readonly(a: np.ndarray) -> np.ndarray:
    if a.flags.writeable:
        a = a.view()
        a.flags.writeable = False
    return a


def check_image(a, what: str = "image") -> np.ndarray:
    a = np.asarray(a)
    if a.ndim == 3 and a.shape[2] == 1:
        a = a[:, :, 0]
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] not in (3, 4)):
        raise NodeError(f"{what}: expected (height, width), (height, width, 3) or (height, width, 4), got {a.shape}")
    if a.size > MAX_PIXELS * 4:
        raise NodeError(f"{what}: {a.shape} is too large")
    if a.dtype != np.uint8:
        if a.dtype.kind == "f":
            a = np.clip(np.round(a * 255.0 if a.size and float(np.nanmax(a)) <= 1.0 else a), 0, 255).astype(np.uint8)
        elif a.dtype.kind in "iub":
            a = np.clip(a, 0, 255).astype(np.uint8)
        else:
            raise NodeError(f"{what}: dtype {a.dtype} is not an image")
    if a.ndim == 3 and a.shape[2] == 4:
        a = a[:, :, :3]
    return a


def make_frame(image, color: str = "bgr", **kw) -> VideoFrame:
    a = check_image(image)
    if a.ndim == 2:
        color = "gray"
    elif color == "gray":
        raise NodeError("a gray frame needs a (height, width) image")
    return VideoFrame(readonly(a), color, **kw)


FRAME_TYPE = TypeDef(
    FRAME, "Video frame", "#00838f",
    "An image (read-only uint8 NumPy array, BGR, RGB or gray) with time, sequence and frame index.",
    validator=lambda v: isinstance(v, VideoFrame), metadata=lambda f: f.describe(),
    preview=lambda f: {"kind": "text", "text": repr(f)},
    # the image stays inside the dict; the value codec encodes it as a NumPy array
    serialize=lambda f: {"image": f.image, "color": f.color, "time": f.time, "sequence": f.sequence,
                         "index": f.index, "dropped": f.dropped, "fps": f.fps, "position": f.position,
                         "source": f.source},
    deserialize=lambda d: make_frame(d["image"], d.get("color", "bgr"), time=d.get("time"),
                                     sequence=int(d.get("sequence", 0)), index=int(d.get("index", 0)),
                                     dropped=int(d.get("dropped", 0)), fps=d.get("fps"),
                                     position=d.get("position"), source=d.get("source")))

FRAME_INPUTS = {"frame": Input(FRAME, optional=True),
                "image": Input(ARRAY, "(height, width[, 3]) uint8; treated as BGR unless color is set",
                               optional=True)}


def frame_from(inputs, color: str = "bgr") -> VideoFrame:
    f = inputs.get("frame")
    if f is not None:
        if not isinstance(f, VideoFrame):
            raise NodeError(f"frame: expected a video frame, got {type(f).__name__}")
        return f
    img = inputs.get("image")
    if img is None:
        raise NodeError("connect frame or image")
    return make_frame(img, color)


def convert(img: np.ndarray, src: str, dst: str) -> np.ndarray:
    """``img`` from color space ``src`` to ``dst`` (bgr, rgb, gray). Returns ``img`` when equal."""
    if src == dst:
        return img
    cv2 = load_cv2()
    codes = {("bgr", "rgb"): cv2.COLOR_BGR2RGB, ("rgb", "bgr"): cv2.COLOR_RGB2BGR,
             ("bgr", "gray"): cv2.COLOR_BGR2GRAY, ("rgb", "gray"): cv2.COLOR_RGB2GRAY,
             ("gray", "bgr"): cv2.COLOR_GRAY2BGR, ("gray", "rgb"): cv2.COLOR_GRAY2RGB}
    return cv2.cvtColor(np.ascontiguousarray(img), codes[(src, dst)])


_cv2 = None


def load_cv2():
    global _cv2
    if _cv2 is None:
        try:
            import cv2
        except ImportError as exc:
            raise NodeError(f"OpenCV is not available ({exc}); install opencv-python-headless") from None
        try:
            cv2.setLogLevel(2)  # errors only: probing absent cameras is not worth a warning each
        except Exception:
            pass
        _cv2 = cv2
    return _cv2


def is_simulated(device: str) -> bool:
    return isinstance(device, str) and device.startswith("sim://")


def parse_device(device: str):
    """An OpenCV source: a camera index (``0``), a path or a stream URL (rtsp://, http://)."""
    d = (device or "").strip()
    if not d:
        return 0
    return int(d) if d.isdigit() else d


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
