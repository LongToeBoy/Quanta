# quanta-video

Cameras, network streams and video files through OpenCV. Dependencies: `numpy` and
`opencv-python-headless` (4.8+; any OpenCV build works, the headless wheel avoids GUI
libraries). Requires `quanta.numpy`. Capability: `hardware`.

Types: `quanta.video.frame` (a read-only uint8 image with color, time, sequence, source frame
index, dropped count, fps and position) and `quanta.video.camera` (a live video source handle).

## Nodes

| Node | Identifier | Notes |
|---|---|---|
| Camera List | `quanta.video.cameras` | probes camera indices 0 .. `probe` - 1 (each probe briefly opens the camera) and lists the simulated ones |
| Camera Open | `quanta.video.camera_open` | camera index, stream URL (rtsp://, http://) or `sim://`; `width`, `height`, `fps`, `color`, `queue_frames`, `overflow` |
| Camera Capture | `quanta.video.capture` | streaming; from a connected camera or its own `device`; `every` (keep one in N), `max_frames`; events `started`, `received`, `dropped`, `stopped` |
| Camera Snapshot | `quanta.video.snapshot` | one frame per activation; `fresh` waits for a frame grabbed after the call |
| Camera Close | `quanta.video.camera_close` | closes now and outputs the final counters |
| Video File Read | `quanta.video.file_read` | streaming and lossless; `start`, `max_frames`, `realtime` (pace at the file's fps), `color` |
| Video File Write | `quanta.video.file_write` | opens on the first frame with its size; `fps` (0: from the frames), `codec` (mp4v, MJPG, XVID, avc1, FFV1), `resize`, `overwrite` |
| Frame Convert | `quanta.video.convert` | color (bgr, rgb, gray), resize keeping aspect ratio, flip, crop; keeps timing metadata |
| Frame Encode | `quanta.video.encode` | JPEG (`quality`) or PNG bytes and the MIME type |
| Frame Decode | `quanta.video.decode` | image bytes or an image file to a frame |
| Frame Info | `quanta.video.frame_info` | size, channels, color, timing, mean per channel; or a source's counters |

Images are NumPy arrays: (height, width, 3) in BGR (OpenCV's order) or RGB, or (height,
width) for gray. Frames are read-only; Frame Convert returns a new array.

## Grabber, queue and drops

Each source has one background grabber thread that owns every read from the driver, so a slow
driver read never runs on the workflow's event loop and closing never races a read. Opening a
real camera and closing a source run in worker threads. Each reader (every Camera Capture or
Video File Read attached to the source) has its own queue of `queue_frames`, so two captures
on one Camera Open each receive every frame. When a reader falls behind, `drop_oldest` keeps
the newest frames and `drop_newest` keeps the oldest, for that reader only. Drops are counted
(`dropped_frames` on the capture, the `dropped` event; the source's `dropped_frames` totals
all readers) and visible in each frame's `index` and `dropped`. Failed reads are counted as
`read_failures`; after 30 in a row a camera counts as lost and the capture stream ends. Video
files use a lossless `wait` policy instead: the grabber waits until every reader has room.
Snapshots take the latest frame without a queue, so a camera used only for snapshots queues
nothing.

## Simulated cameras

`sim://moving` (a square moving over a gradient), `sim://bars`, `sim://noise?seed=1`,
`sim://counter` (gray level steps with the frame number). Options: `width`, `height`, `fps`
(paced in real time), `frames=N` (ends like a file), `fail_every=N`, `stall_every=N` with
`stall=seconds`. Every profile writes the frame number into the first four pixels of row 0
(little-endian, `stamp=0` turns it off) so order and gaps can be checked. Simulated sources
run the same grabber, queue and policy code as real cameras.

## Tested and untested

`tests/test_video_extension.py` (simulated cameras only) covers continuous timestamped
capture, size and color settings, both drop policies, read failures and `every`, fresh
snapshots, an MJPG file write and read round trip with `start` and `max_frames`, conversions,
PNG and JPEG encoding and decoding, and clean failures. **Not verified on real hardware**: USB
and built-in cameras, `width`/`height`/`fps` negotiation (drivers may ignore requests; the
actual values are reported in the source information), RTSP and HTTP streams, codecs other
than MJPG.
