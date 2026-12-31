"""The video source handle: a camera, stream URL, video file or simulated camera read by a
background grabber thread into a bounded queue. The grabber never touches the workflow and
every loss is counted; ``wait`` (lossless, for files) blocks the grabber instead of dropping."""
from __future__ import annotations

import asyncio
import threading
import time
from collections import deque

import numpy as np

from quanta.sdk import NodeError, Resource, resource_type

from .common import CAMERA, convert, is_simulated, load_cv2, parse_device, readonly
from .simulated import PROP_COUNT, PROP_FPS, PROP_HEIGHT, PROP_POS_FRAMES, PROP_WIDTH, SimCapture, SimError


class Consumer:
    """One reader of a video source: its own bounded queue, wake-up event and drop counter, so
    two Camera Captures on one camera each receive every frame."""
    __slots__ = ("q", "loop", "ready", "dropped")

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.q: deque = deque()
        self.loop = loop
        self.ready = asyncio.Event()
        self.dropped = 0

    def wake(self) -> None:
        try:
            self.loop.call_soon_threadsafe(self.ready.set)
        except RuntimeError:  # the loop has closed
            pass


class VideoSource(Resource):
    kind = "video-source"
    release_waits_for_use = False  # the grabber thread owns every read; release stops it first

    def __init__(self, device: str, *, file: bool = False, width: int = 0, height: int = 0, fps: float = 0.0,
                 color: str = "bgr", queue_frames: int = 4, overflow: str = "drop_oldest",
                 realtime: bool = True, start: int = 0, max_failures: int = 30):
        super().__init__(device or "camera 0")
        self.device, self.file, self.color = device, file, color
        self.simulated = is_simulated(device)
        self.req = (int(width), int(height), float(fps))
        self.width = self.height = 0
        self.fps = 0.0
        self.frame_count = -1
        self.backend = ""
        self.native = None
        self.realtime, self.start_frame = realtime, int(start)
        self.max_failures = 1 if file else max(1, int(max_failures))
        self.overflow = overflow
        self.frames = 0            # frames grabbed
        self.dropped_frames = 0    # frames discarded by the queue policies (all consumers)
        self.read_failures = 0     # reads that returned no image
        self.ended = False         # the source has no more frames (end of file, camera lost)
        self.error: str | None = None
        self._q_max = max(1, int(queue_frames))
        self._cv = threading.Condition(threading.Lock())
        self._latest = None
        self._latest_n = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._consumers: list[Consumer] = []

    # ----- lifecycle -----
    def open(self) -> "VideoSource":
        w, h, fps = self.req
        try:
            if self.simulated:
                cap = SimCapture(self.device)
                self.backend = "simulated"
            else:
                cv2 = load_cv2()
                src = str(self.device) if self.file else parse_device(self.device)
                cap = cv2.VideoCapture(src)
                if not cap.isOpened():
                    cap.release()
                    what = "video file" if self.file else "camera"
                    raise NodeError(f"cannot open {what} {self.device or 0!r}")
                try:
                    self.backend = cap.getBackendName()
                except Exception:
                    self.backend = ""
            if not self.file:
                if w:
                    cap.set(PROP_WIDTH, w)
                if h:
                    cap.set(PROP_HEIGHT, h)
                if fps:
                    cap.set(PROP_FPS, fps)
            elif self.start_frame:
                cap.set(PROP_POS_FRAMES, self.start_frame)
                # some containers seek to a keyframe; count from where the capture really is
                self.start_frame = max(0, int(cap.get(PROP_POS_FRAMES) or self.start_frame))
        except SimError as exc:
            raise NodeError(str(exc)) from None
        self.native = cap
        self.width, self.height = int(cap.get(PROP_WIDTH)), int(cap.get(PROP_HEIGHT))
        self.fps = float(cap.get(PROP_FPS) or 0.0)
        self.frame_count = int(cap.get(PROP_COUNT) or -1)
        self.label = f"{'file' if self.file else 'camera'} {self.device or 0}"
        return self

    def start(self) -> None:
        """Start the grabber (idempotent)."""
        self.check()
        with self._cv:
            if self._thread is None:
                self._thread = threading.Thread(target=self._grab, name=f"quanta-video-{self.id}", daemon=True)
                self._thread.start()

    def attach(self, loop: asyncio.AbstractEventLoop) -> Consumer:
        """Register a reader; frames grabbed from now on are queued for it until ``detach``."""
        c = Consumer(loop)
        with self._cv:
            self._consumers.append(c)
        return c

    def detach(self, c: Consumer) -> None:
        with self._cv:
            if c in self._consumers:
                self._consumers.remove(c)
            c.q.clear()
            self._cv.notify_all()  # a grabber waiting for this queue may continue

    def interrupt(self) -> None:
        with self._cv:
            self._cv.notify_all()
        self._wake()

    def _release(self) -> None:
        self._stop.set()
        self.interrupt()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)
        if t is None or not t.is_alive():
            self._release_native()
        # else: a read is stuck in the driver; the grabber releases the capture when it returns

    def _release_native(self) -> None:
        with self._cv:  # release() and the grabber's exit may race here
            n, self.native = self.native, None
        if n is not None:
            n.release()

    # ----- grabber thread -----
    def _grab(self) -> None:
        cap, index, fails = self.native, self.start_frame, 0
        t0, pace = time.monotonic(), (self.file and self.realtime and self.fps > 0)
        try:
            while not self._stop.is_set():
                if pace:
                    due = t0 + (index - self.start_frame) / self.fps
                    wait = due - time.monotonic()
                    if wait > 0 and self._stop.wait(wait):
                        break
                ok, img = cap.read()
                t = time.time()
                if not ok or img is None:
                    self.read_failures += 1
                    fails += 1
                    index += 1
                    if self.frame_count > 0 and index >= self.frame_count \
                            or fails >= self.max_failures or self._stop.is_set():
                        break
                    if not self.simulated:
                        self._stop.wait(0.01)
                    continue
                fails = 0
                if self.color != "bgr":
                    img = convert(img, "bgr", self.color)
                pos = index / self.fps if self.file and self.fps > 0 else t - self.opened_at
                item = (readonly(img), t, index, pos)
                index += 1
                self.frames += 1
                with self._cv:
                    self._latest, self._latest_n = item, self._latest_n + 1
                    self._cv.notify_all()
                    if self.overflow == "wait":  # lossless: wait until every reader has room
                        while (any(len(c.q) >= self._q_max for c in self._consumers)
                               and not self._stop.is_set()):
                            self._cv.wait(0.1)
                    for c in self._consumers:  # snapshots only: no readers, nothing is queued
                        if len(c.q) < self._q_max:
                            c.q.append(item)
                            continue
                        c.dropped += 1
                        self.dropped_frames += 1
                        if self.overflow == "drop_oldest":
                            c.q.popleft()
                            c.q.append(item)
                self._wake()
        except Exception as exc:  # a driver error ends the source; consumers see ``error``
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.ended = True
            if self.closed:
                self._release_native()
            with self._cv:
                self._cv.notify_all()
            self._wake()

    def _wake(self) -> None:
        with self._cv:
            readers = list(self._consumers)
        for c in readers:
            c.wake()

    # ----- consumers -----
    async def next_frame(self, c: Consumer, timeout: float):
        """The oldest frame queued for ``c`` as (image, time, index, position), or None after
        ``timeout``, at the end of the source or when closed."""
        while True:
            with self._cv:
                if c.q:
                    item = c.q.popleft()
                    self._cv.notify_all()  # a waiting grabber may continue
                    return item
                c.ready.clear()
            if self.closed or self.ended:
                return None
            try:
                await asyncio.wait_for(c.ready.wait(), timeout)
            except asyncio.TimeoutError:
                return None

    def snapshot(self, fresh: bool, timeout: float):
        """The latest frame; with ``fresh`` one grabbed after this call. Blocking."""
        self.start()
        deadline = time.monotonic() + timeout
        with self._cv:
            n = self._latest_n
            while (self._latest is None or (fresh and self._latest_n == n)) and not self.ended:
                left = deadline - time.monotonic()
                if left <= 0 or self.closed:
                    break
                self._cv.wait(min(left, 0.1))
            item = self._latest if not fresh or self._latest_n != n else None
        if item is None:
            raise NodeError(self.error or f"no frame from {self.label} within {timeout:g} s"
                            + (" (the source ended)" if self.ended else ""))
        return item

    @property
    def queued_frames(self) -> int:
        """The longest reader queue."""
        with self._cv:
            return max((len(c.q) for c in self._consumers), default=0)

    def info(self) -> dict:
        return {"device": self.device, "file": self.file, "simulated": self.simulated, "backend": self.backend,
                "width": self.width, "height": self.height, "fps": self.fps, "color": self.color,
                "frame_count": self.frame_count, "frames": self.frames, "dropped_frames": self.dropped_frames,
                "read_failures": self.read_failures, "queued_frames": self.queued_frames,
                "consumers": len(self._consumers), "ended": self.ended,
                "error": self.error}


CAMERA_TYPE = resource_type(CAMERA, VideoSource, "Video source", color="#006064",
                            description="An open camera, stream or video file read by a background grabber.")


def source_from_params(p: dict, **kw) -> VideoSource:
    return VideoSource(p["device"], width=p["width"], height=p["height"], fps=p["fps"], color=p["color"],
                       queue_frames=p["queue_frames"], overflow=p["overflow"], **kw).open()
