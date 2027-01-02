"""Video nodes."""
from __future__ import annotations

import asyncio
import time

import numpy as np

from quanta.sdk import EventOutput, Input, Node, NodeError, Output, Parameter, Resource

from .camera import VideoSource, source_from_params
from .common import (ARRAY, CAMERA, CAT, COLORS, FRAME, FRAME_INPUTS, VideoFrame, check_image, convert,
                     frame_from, is_simulated, load_cv2, make_frame, readonly, resolve_path)
from .simulated import PROFILES


def camera_params(sources: bool = True) -> dict:
    return {
        "device": Parameter("string", default="", description=(
            "empty or 0: the first camera; a camera index, a stream URL (rtsp://, http://), or a "
            f"simulated camera: {', '.join('sim://' + p for p in PROFILES)}")),
        "width": Parameter("int", default=0, minimum=0, maximum=16384, unit="px", description="0: the device default"),
        "height": Parameter("int", default=0, minimum=0, maximum=16384, unit="px", description="0: the device default"),
        "fps": Parameter("float", default=0.0, minimum=0.0, maximum=1000.0, description="0: the device default"),
        "color": Parameter("choice", default="bgr", choices=COLORS, description="bgr is OpenCV's channel order"),
        "queue_frames": Parameter("int", default=4, minimum=1, maximum=10000,
                                  description="frames buffered between the grabber and the workflow"),
        "overflow": Parameter("choice", default="drop_oldest", choices=("drop_oldest", "drop_newest"),
                              description="when the queue is full: keep the newest frames or the oldest"),
    }


async def _open(p: dict, ctx, **kw) -> VideoSource:
    if is_simulated(p["device"]):
        src = source_from_params(p, **kw)
    else:  # opening a real camera can take seconds
        src = await asyncio.to_thread(source_from_params, p, **kw)
    return ctx.own(src)


def _frame(item, src: VideoSource, seq: int, expected: int) -> VideoFrame:
    img, t, index, pos = item
    return VideoFrame(img, "gray" if img.ndim == 2 else src.color, time=t, sequence=seq, index=index,
                      dropped=max(0, index - expected), fps=src.fps, position=pos, source=src.label)


class CameraList(Node):
    """Cameras OpenCV can open: probes indices 0 .. ``probe`` - 1 (each probe briefly opens the
    camera, which may turn on its light), plus the simulated cameras."""
    identifier = "quanta.video.cameras"
    display_name = "Camera List"
    category = CAT
    run_in_thread = True
    outputs = {"cameras": Output("core.list", description="one dictionary per camera"),
               "devices": Output("core.list", description="device names for the device parameter")}
    parameters = {"probe": Parameter("int", default=2, minimum=0, maximum=32),
                  "include_simulated": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        cams = []
        if self.parameters["probe"]:
            cv2 = load_cv2()
            for i in range(self.parameters["probe"]):
                if ctx.cancelled:
                    break
                cap = cv2.VideoCapture(i)
                try:
                    if cap.isOpened():
                        cams.append({"name": str(i), "index": i, "simulated": False, "backend": cap.getBackendName(),
                                     "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                                     "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                                     "fps": float(cap.get(cv2.CAP_PROP_FPS) or 0.0)})
                finally:
                    cap.release()
        if self.parameters["include_simulated"]:
            cams += [{"name": "sim://" + p, "index": None, "simulated": True, "backend": "simulated",
                      "width": 320, "height": 240, "fps": 30.0} for p in PROFILES]
        return {"cameras": cams, "devices": [c["name"] for c in cams]}


class CameraOpen(Node):
    """Opens a camera, stream URL or simulated camera and returns its handle. Frames are grabbed
    in a background thread (started by the first Camera Capture or Camera Snapshot) into a queue
    of ``queue_frames``; when the workflow falls behind, ``overflow`` drops frames and counts them.
    The camera closes at the end of the run, or with Camera Close."""
    identifier = "quanta.video.camera_open"
    display_name = "Camera Open"
    category = CAT
    side_effects = True
    run_in_thread = False
    outputs = {"camera": Output(CAMERA), "info": Output("core.dict")}
    parameters = camera_params()

    async def process(self, inputs, ctx):
        src = await _open(self.parameters, ctx)
        return {"camera": src, "info": src.describe()}


class CameraCapture(Node):
    """Streams frames from a camera: each frame is emitted with its grab time, sequence, source
    frame index (gaps reveal drops) and ``dropped`` count. Connect a camera from Camera Open, or
    leave it unconnected to open ``device`` here. ``every`` keeps one frame in N (the others are
    counted as ``skipped_frames``); ``max_frames`` stops after that many and closes a camera
    opened here. The stream ends when the source ends (end of a file, a lost camera)."""
    identifier = "quanta.video.capture"
    display_name = "Camera Capture"
    category = CAT
    side_effects = True
    streaming = True
    run_in_thread = False
    inputs = {"camera": Input(CAMERA, "from Camera Open; otherwise the device parameters are used", optional=True)}
    outputs = {"camera": Output(CAMERA), "frame": Output(FRAME), "image": Output(ARRAY)}
    event_outputs = {"started": EventOutput(description="payload: the source information"),
                     "received": EventOutput(description="payload: the frame sequence number"),
                     "dropped": EventOutput(description="payload: total frames dropped"),
                     "stopped": EventOutput(description="payload: frames emitted")}
    parameters = {**camera_params(),
                  "every": Parameter("int", default=1, minimum=1, maximum=100000),
                  "max_frames": Parameter("int", default=0, minimum=0, description="0: until the run stops")}

    def setup(self, ctx):
        self._stream = None
        self._own = None  # the source this node opened, closed when it restarts

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        p = self.parameters
        if self._stream is not None:
            self._stream.cancel()
        if self._own is not None:
            old, self._own = self._own, None
            await asyncio.to_thread(old.close, "restarted")
        src = inputs.get("camera")
        own = src is None
        if own:
            src = self._own = await _open(p, ctx)
        reader = src.attach(asyncio.get_running_loop())
        src.start()
        limit, every = p["max_frames"], p["every"]

        async def body(stream):
            seq = n = 0
            expected = None
            seen = {"dropped_frames": 0, "read_failures": src.read_failures}

            async def flush():
                for name in seen:
                    now = reader.dropped if name == "dropped_frames" else src.read_failures
                    if now > seen[name]:
                        stream.count(name, now - seen[name])
                        seen[name] = now
                        if name == "dropped_frames":
                            await stream.emit({}, {"dropped": now})

            try:
                await stream.emit({}, {"started": src.describe()})
                while not stream.cancelled and not src.closed and (not limit or seq < limit):
                    item = await src.next_frame(reader, 0.2)
                    await flush()
                    if item is None:
                        if src.ended and not reader.q:
                            break
                        continue
                    n += 1
                    if (n - 1) % every:
                        stream.count("skipped_frames")
                        continue
                    f = _frame(item, src, seq, item[2] if expected is None else expected)
                    expected = item[2] + every
                    await stream.emit({"frame": f, "image": f.image}, {"received": seq}, time=f.time)
                    seq += 1
                await flush()
            finally:
                src.detach(reader)
                if src.error:
                    ctx.log(f"video source failed: {src.error}", level="error")
                if own and limit and seq >= limit:
                    await asyncio.to_thread(src.close, "max_frames reached")
            await stream.emit({}, {"stopped": seq})

        self._stream = ctx.stream(body)
        return {"camera": src}


class CameraSnapshot(Node):
    """One frame from a camera: the latest grabbed frame, or with ``fresh`` the next one grabbed
    after this activation (waits up to ``timeout``). Connect a camera from Camera Open, or leave
    it unconnected to open ``device`` here (kept open for the rest of the run). Takes a frame at the start of the
    run and on every ``@exec`` event."""
    identifier = "quanta.video.snapshot"
    display_name = "Camera Snapshot"
    category = CAT
    side_effects = True
    stateful = True
    inputs = {"camera": Input(CAMERA, optional=True)}
    outputs = {"frame": Output(FRAME), "image": Output(ARRAY), "camera": Output(CAMERA)}
    parameters = {**camera_params(),
                  "fresh": Parameter("bool", default=True),
                  "timeout": Parameter("float", default=5.0, minimum=0.0, unit="s")}

    def setup(self, ctx):
        self.reset()

    def reset(self):
        self._own = None
        self._seq = 0

    def process(self, inputs, ctx):  # runs in a worker thread: opening and waiting block
        p = self.parameters
        src = inputs.get("camera")
        if src is None:
            if self._own is None or self._own.closed:
                self._own = ctx.own(source_from_params(p))
            src = self._own
        item = src.snapshot(p["fresh"], p["timeout"])
        f = _frame(item, src, self._seq, item[2])
        self._seq += 1
        return {"frame": f, "image": f.image, "camera": src}


class CameraClose(Node):
    """Closes a camera or video source now. Sources are also closed when the run ends."""
    identifier = "quanta.video.camera_close"
    display_name = "Camera Close"
    category = CAT
    side_effects = True
    inputs = {"camera": Input(CAMERA)}
    outputs = {"closed": Output("core.bool", description="false if it was already closed"),
               "info": Output("core.dict", description="final counters")}

    def process(self, inputs, ctx):
        src = inputs["camera"]
        closed = src.close("closed by Camera Close")
        return {"closed": closed, "info": src.describe()}


class VideoFileRead(Node):
    """Streams the frames of a video file (any format OpenCV's FFmpeg build reads), from frame
    ``start``, at most ``max_frames``. ``realtime`` paces frames at the file's frame rate;
    otherwise they flow as fast as the workflow takes them, losslessly. Each frame's ``time``
    is the read start plus its position in the file."""
    identifier = "quanta.video.file_read"
    display_name = "Video File Read"
    category = CAT
    streaming = True
    run_in_thread = False
    inputs = {"path": Input("core.string", "overrides the parameter", optional=True)}
    outputs = {"frame": Output(FRAME), "image": Output(ARRAY), "info": Output("core.dict")}
    event_outputs = {"started": EventOutput(description="payload: the file information"),
                     "received": EventOutput(description="payload: the frame sequence number"),
                     "stopped": EventOutput(description="payload: frames emitted")}
    parameters = {"path": Parameter("file", default="video.mp4", description="relative to settings.files.base_directory"),
                  "start": Parameter("int", default=0, minimum=0, unit="frames"),
                  "max_frames": Parameter("int", default=0, minimum=0, description="0: to the end"),
                  "realtime": Parameter("bool", default=False),
                  "color": Parameter("choice", default="bgr", choices=COLORS),
                  "queue_frames": Parameter("int", default=8, minimum=1, maximum=10000)}

    def setup(self, ctx):
        self._stream = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    async def process(self, inputs, ctx):
        p = self.parameters
        if self._stream is not None:
            self._stream.cancel()
        raw = inputs.get("path") or p["path"]
        dev = raw if is_simulated(raw if isinstance(raw, str) else "") else str(resolve_path(raw, ctx))
        if not is_simulated(dev):
            from pathlib import Path
            if not Path(dev).is_file():
                raise NodeError(f"cannot read {dev}: no such file")
        src = VideoSource(dev, file=True, color=p["color"], queue_frames=p["queue_frames"], overflow="wait",
                          realtime=p["realtime"], start=p["start"])
        await asyncio.to_thread(src.open)
        src = ctx.own(src)
        info = src.describe()
        reader = src.attach(asyncio.get_running_loop())
        src.start()
        limit, t0 = p["max_frames"], time.time()
        offset = src.start_frame / src.fps if src.fps > 0 else 0.0

        async def body(stream):
            await stream.emit({}, {"started": info})
            seq = 0
            expected = src.start_frame
            try:
                while not stream.cancelled and not src.closed and (not limit or seq < limit):
                    item = await src.next_frame(reader, 0.5)
                    if item is None:
                        if src.ended and not reader.q:
                            break
                        continue
                    img, _, index, pos = item
                    f = VideoFrame(img, "gray" if img.ndim == 2 else src.color, time=t0 + pos - offset,
                                   sequence=seq, index=index, dropped=max(0, index - expected), fps=src.fps,
                                   position=pos, source=src.label)
                    expected = index + 1
                    await stream.emit({"frame": f, "image": f.image}, {"received": seq}, time=f.time)
                    seq += 1
            finally:
                src.detach(reader)
                if src.error:
                    ctx.log(f"video file read failed: {src.error}", level="error")
                await asyncio.to_thread(src.close, "finished")
            await stream.emit({}, {"stopped": seq})

        self._stream = ctx.stream(body)
        return {"info": info}


class _Writer(Resource):
    kind = "video-writer"

    def __init__(self, w, path):
        super().__init__(str(path))
        self.w = w

    def _release(self):
        self.w.release()


CODECS = ("mp4v", "MJPG", "XVID", "avc1", "FFV1")


class VideoFileWrite(Node):
    """Appends frames or images to a video file. The file opens on the first activation of a
    run with that frame's size; it closes at the end of the run. ``fps`` 0 takes the frame
    rate of incoming frames (30 if unknown). Frames of another size are resized when ``resize``
    is on, otherwise they fail. Codecs depend on the OpenCV build: mp4v (.mp4) and MJPG (.avi)
    are available in the pip wheels."""
    identifier = "quanta.video.file_write"
    display_name = "Video File Write"
    category = CAT
    side_effects = True
    stateful = True
    inputs = {**FRAME_INPUTS, "path": Input("core.string", "overrides the parameter", optional=True)}
    outputs = {"path": Output("core.string"), "frames": Output("core.int", description="frames written so far")}
    parameters = {"path": Parameter("file", default="video.mp4", description="relative to settings.files.base_directory"),
                  "fps": Parameter("float", default=0.0, minimum=0.0, maximum=1000.0),
                  "codec": Parameter("choice", default="mp4v", choices=CODECS),
                  "resize": Parameter("bool", default=False),
                  "color": Parameter("choice", default="bgr", choices=COLORS, description="for the image input"),
                  "overwrite": Parameter("bool", default=False)}

    def setup(self, ctx):
        self.reset()

    def reset(self):
        self._w, self._frames, self._size = None, 0, None

    def process(self, inputs, ctx):
        cv2 = load_cv2()
        p = self.parameters
        f = frame_from(inputs, p["color"])
        img = convert(f.image, f.color, "bgr")
        h, w = img.shape[:2]
        if self._w is None or self._w.closed:
            path = resolve_path(inputs.get("path") or p["path"], ctx)
            if path.exists() and not p["overwrite"]:
                raise NodeError(f"{path} exists; enable overwrite to replace it")
            path.parent.mkdir(parents=True, exist_ok=True)
            fps = p["fps"] or f.fps or 30.0
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*p["codec"]), fps, (w, h))
            if not writer.isOpened():
                writer.release()
                raise NodeError(f"cannot create {path} with codec {p['codec']} (not in this OpenCV build, "
                                "or it does not suit the file extension)")
            self._w = ctx.own(_Writer(writer, path))
            self._size, self._frames = (w, h), 0
        if (w, h) != self._size:
            if not p["resize"]:
                raise NodeError(f"frame is {w}x{h}; the video is {self._size[0]}x{self._size[1]} (enable resize)")
            img = cv2.resize(img, self._size, interpolation=cv2.INTER_AREA)
        with self._w.use():
            self._w.w.write(np.ascontiguousarray(img))
        self._frames += 1
        return {"path": self._w.label, "frames": self._frames}

    def teardown(self, ctx):
        if self._w is not None:
            self._w.close("finished")


INTERP = {"area": "INTER_AREA", "linear": "INTER_LINEAR", "nearest": "INTER_NEAREST", "cubic": "INTER_CUBIC"}


class FrameConvert(Node):
    """Converts a frame or image: color space, size (``width`` or ``height`` 0 keeps the aspect
    ratio; both 0 keep the size), flip and crop (``crop`` is x, y, width, height in pixels of
    the source). Timing metadata is kept. The result is a new read-only array."""
    identifier = "quanta.video.convert"
    display_name = "Frame Convert"
    category = CAT
    inputs = FRAME_INPUTS
    outputs = {"frame": Output(FRAME), "image": Output(ARRAY)}
    parameters = {"color": Parameter("choice", default="bgr", choices=COLORS),
                  "input_color": Parameter("choice", default="bgr", choices=COLORS, description="for the image input"),
                  "width": Parameter("int", default=0, minimum=0, maximum=16384, unit="px"),
                  "height": Parameter("int", default=0, minimum=0, maximum=16384, unit="px"),
                  "interpolation": Parameter("choice", default="area", choices=tuple(INTERP)),
                  "flip": Parameter("choice", default="none", choices=("none", "horizontal", "vertical", "both")),
                  "crop": Parameter("string", default="", description="x, y, width, height; empty: none")}

    def process(self, inputs, ctx):
        cv2 = load_cv2()
        p = self.parameters
        f = frame_from(inputs, p["input_color"])
        img = f.image
        if p["crop"].strip():
            try:
                x, y, cw, ch = (int(v) for v in p["crop"].replace(";", ",").split(","))
            except ValueError:
                raise NodeError("crop: expected x, y, width, height") from None
            if x < 0 or y < 0 or cw <= 0 or ch <= 0 or x + cw > f.width or y + ch > f.height:
                raise NodeError(f"crop {x},{y},{cw},{ch} is outside the {f.width}x{f.height} frame")
            img = img[y:y + ch, x:x + cw]
        img = convert(img, f.color, p["color"])
        w, h = p["width"], p["height"]
        if w or h:
            ih, iw = img.shape[:2]
            w = w or max(1, round(iw * h / ih))
            h = h or max(1, round(ih * w / iw))
            img = cv2.resize(np.ascontiguousarray(img), (w, h), interpolation=getattr(cv2, INTERP[p["interpolation"]]))
        if p["flip"] != "none":
            img = cv2.flip(np.ascontiguousarray(img), {"horizontal": 1, "vertical": 0, "both": -1}[p["flip"]])
        if img is f.image or not img.flags.owndata and img.base is not None and np.shares_memory(img, f.image):
            img = img.copy()
        out = VideoFrame(readonly(img), p["color"], time=f.time, sequence=f.sequence, index=f.index,
                         dropped=f.dropped, fps=f.fps, position=f.position, source=f.source)
        return {"frame": out, "image": out.image}


class FrameEncode(Node):
    """Encodes a frame or image as JPEG or PNG bytes (for HTTP, MQTT, files or a dashboard)."""
    identifier = "quanta.video.encode"
    display_name = "Frame Encode"
    category = CAT
    inputs = FRAME_INPUTS
    outputs = {"data": Output("core.bytes"), "mime": Output("core.string")}
    parameters = {"format": Parameter("choice", default="jpeg", choices=("jpeg", "png")),
                  "quality": Parameter("int", default=90, minimum=1, maximum=100, description="JPEG quality"),
                  "color": Parameter("choice", default="bgr", choices=COLORS, description="for the image input")}

    def process(self, inputs, ctx):
        cv2 = load_cv2()
        p = self.parameters
        f = frame_from(inputs, p["color"])
        img = convert(f.image, f.color, "bgr" if f.color != "gray" else "gray")
        ext, flags = (".jpg", [cv2.IMWRITE_JPEG_QUALITY, p["quality"]]) if p["format"] == "jpeg" else (".png", [])
        ok, buf = cv2.imencode(ext, np.ascontiguousarray(img), flags)
        if not ok:
            raise NodeError(f"cannot encode the frame as {p['format']}")
        return {"data": buf.tobytes(), "mime": "image/jpeg" if p["format"] == "jpeg" else "image/png"}


class FrameDecode(Node):
    """Decodes JPEG, PNG, BMP or other image bytes (or reads an image file) into a frame."""
    identifier = "quanta.video.decode"
    display_name = "Frame Decode"
    category = CAT
    inputs = {"data": Input("core.bytes", optional=True), "path": Input("core.string", optional=True)}
    outputs = {"frame": Output(FRAME), "image": Output(ARRAY)}
    parameters = {"color": Parameter("choice", default="bgr", choices=COLORS)}

    def process(self, inputs, ctx):
        cv2 = load_cv2()
        data = inputs.get("data")
        if data is None:
            if not inputs.get("path"):
                raise NodeError("connect data or path")
            path = resolve_path(inputs["path"], ctx)
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise NodeError(f"cannot read {path}: {exc.strerror or exc}") from None
        img = cv2.imdecode(np.frombuffer(bytes(data), np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise NodeError("the data is not an image OpenCV can decode")
        f = make_frame(convert(img, "bgr", self.parameters["color"]), self.parameters["color"], time=time.time())
        return {"frame": f, "image": f.image}


class FrameInfo(Node):
    """Size, channels, color, timing and source of a frame, or the counters of a video source
    (frames grabbed, dropped, read failures, queue fill)."""
    identifier = "quanta.video.frame_info"
    display_name = "Frame Info"
    category = CAT
    inputs = {**FRAME_INPUTS, "camera": Input(CAMERA, optional=True)}
    outputs = {"info": Output("core.dict"), "width": Output("core.int"), "height": Output("core.int"),
               "channels": Output("core.int"), "time": Output("core.float"), "sequence": Output("core.int")}

    def process(self, inputs, ctx):
        info = {}
        if inputs.get("camera") is not None:
            info["source"] = inputs["camera"].describe()
        if inputs.get("frame") is not None or inputs.get("image") is not None:
            f = frame_from(inputs)
            info.update(f.describe())
            info["mean"] = [float(v) for v in np.atleast_1d(f.image.reshape(-1, f.channels).mean(axis=0))]
            return {"info": info, "width": f.width, "height": f.height, "channels": f.channels,
                    "time": f.time, "sequence": f.sequence}
        if not info:
            raise NodeError("connect frame, image or camera")
        s = info["source"]
        return {"info": info, "width": s["width"], "height": s["height"]}


NODES = [CameraList, CameraOpen, CameraCapture, CameraSnapshot, CameraClose, VideoFileRead, VideoFileWrite,
         FrameConvert, FrameEncode, FrameDecode, FrameInfo]
