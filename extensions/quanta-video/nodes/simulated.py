"""Simulated cameras with the shape of ``cv2.VideoCapture``, so the whole capture path (grabber
thread, bounded queue, drop policies, read failures) runs without hardware.

Devices, as the ``device`` parameter of the camera nodes:

* ``sim://moving`` a bright square moving over a gradient (default).
* ``sim://bars`` static color bars.
* ``sim://noise?seed=1`` random pixels.
* ``sim://counter`` a gray level that steps with the frame number.

Options: ``width`` and ``height`` (default 320 x 240), ``fps`` (default 30; frames are paced
like a real camera), ``frames=N`` ends the source after N frames (like a file),
``fail_every=N`` makes every Nth read fail, ``stall_every=N`` and ``stall=seconds`` pause after
every N frames. Every profile stamps the frame number into the first four pixels of row 0
(little-endian bytes, all channels) so tests can check order and gaps; ``stamp=0`` turns it off."""
from __future__ import annotations

import time
import urllib.parse

import numpy as np

PROFILES = ("moving", "bars", "noise", "counter")
DEFAULTS = {"width": 320, "height": 240, "fps": 30.0, "seed": 0, "frames": 0, "fail_every": 0,
            "stall_every": 0, "stall": 0.0, "stamp": 1}
# cv2.CAP_PROP_* values, so the simulator needs no OpenCV import
PROP_POS_FRAMES, PROP_WIDTH, PROP_HEIGHT, PROP_FPS, PROP_COUNT = 1, 3, 4, 5, 7


class SimError(ValueError):
    pass


def parse(url: str) -> tuple[str, dict]:
    parts = urllib.parse.urlsplit(url)
    profile = parts.netloc or parts.path.strip("/") or "moving"
    if parts.scheme != "sim" or profile not in PROFILES:
        raise SimError(f"unknown simulated camera {url!r}; choose one of {', '.join('sim://' + p for p in PROFILES)}")
    opts = dict(DEFAULTS)
    for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if k not in opts:
            raise SimError(f"{url}: unknown option {k!r} (known: {', '.join(opts)})")
        try:
            opts[k] = type(opts[k])(v)
        except ValueError:
            raise SimError(f"{url}: option {k!r} must be a number") from None
    if not (1 <= opts["width"] <= 8192 and 1 <= opts["height"] <= 8192 and 0 < opts["fps"] <= 1000):
        raise SimError(f"{url}: width and height must be 1..8192 and fps 0..1000")
    return profile, opts


def stamp_of(image: np.ndarray) -> int:
    """The frame number a simulated camera wrote into ``image``."""
    row = image[0, :4] if image.ndim == 2 else image[0, :4, 0]
    return int.from_bytes(bytes(int(x) for x in row), "little")


class SimCapture:
    def __init__(self, url: str):
        self.url = url
        self.profile, self.opts = parse(url)
        self._w, self._h, self._fps = self.opts["width"], self.opts["height"], self.opts["fps"]
        self._rng = np.random.default_rng(self.opts["seed"])
        self._n = 0
        self._next = None
        self._open = True
        self._base = None

    # ----- the cv2.VideoCapture surface used by the camera handle -----
    def isOpened(self) -> bool:
        return self._open

    def get(self, prop: int) -> float:
        return {PROP_WIDTH: self._w, PROP_HEIGHT: self._h, PROP_FPS: self._fps, PROP_POS_FRAMES: self._n,
                PROP_COUNT: self.opts["frames"] or -1}.get(prop, 0.0)

    def set(self, prop: int, value: float) -> bool:
        if prop == PROP_WIDTH and value > 0:
            self._w, self._base = int(value), None
        elif prop == PROP_HEIGHT and value > 0:
            self._h, self._base = int(value), None
        elif prop == PROP_FPS and value > 0:
            self._fps = float(value)
        else:
            return False
        return True

    def release(self) -> None:
        self._open = False

    def read(self):
        if not self._open:
            return False, None
        o = self.opts
        if o["frames"] and self._n >= o["frames"]:
            return False, None
        now = time.monotonic()
        if self._next is None:
            self._next = now
        if self._next > now:
            time.sleep(self._next - now)
        self._next = max(self._next + 1.0 / self._fps, time.monotonic() - 1.0)
        n = self._n
        self._n += 1
        if o["stall_every"] and n and n % o["stall_every"] == 0:
            time.sleep(o["stall"])
            self._next = time.monotonic()
        if o["fail_every"] and (n + 1) % o["fail_every"] == 0:
            return False, None
        return True, self._render(n)

    # ----- images -----
    def _render(self, n: int) -> np.ndarray:
        w, h = self._w, self._h
        if self.profile == "noise":
            img = self._rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
        elif self.profile == "counter":
            img = np.full((h, w, 3), n % 256, dtype=np.uint8)
        elif self.profile == "bars":
            if self._base is None:
                colors = np.array([[255, 255, 255], [0, 255, 255], [255, 255, 0], [0, 255, 0],
                                   [255, 0, 255], [0, 0, 255], [255, 0, 0], [0, 0, 0]], dtype=np.uint8)
                self._base = colors[(np.arange(w) * 8 // w)][None, :, :].repeat(h, axis=0)
            img = self._base.copy()
        else:
            if self._base is None:
                x = np.linspace(0, 255, w, dtype=np.float32)[None, :]
                y = np.linspace(0, 255, h, dtype=np.float32)[:, None]
                self._base = np.stack([np.broadcast_to(x, (h, w)), np.broadcast_to(y, (h, w)),
                                       np.full((h, w), 64, np.float32)], axis=2).astype(np.uint8)
            img = self._base.copy()
            s = max(2, min(w, h) // 6)
            span = max(1, w - s)
            x0 = (n * 4) % (2 * span)
            x0 = x0 if x0 < span else 2 * span - x0
            y0 = (h - s) // 2
            img[y0:y0 + s, x0:x0 + s] = 255
        if self.opts["stamp"] and w >= 4:
            img[0, :4] = np.frombuffer(int(n & 0xFFFFFFFF).to_bytes(4, "little"), dtype=np.uint8)[:, None]
        return img
