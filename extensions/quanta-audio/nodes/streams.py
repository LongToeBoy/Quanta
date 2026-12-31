"""The audio stream handle. The driver callback runs on PortAudio's (or the simulator's) thread;
it never blocks and never touches the workflow: input blocks are copied into a bounded queue,
output frames are taken from a bounded buffer, and every loss is counted."""
from __future__ import annotations

import asyncio
import threading
import time
from collections import deque

import numpy as np

from quanta.sdk import NodeError, Resource, resource_type

from .common import STREAM, is_simulated, load_sounddevice, parse_device
from .simulated import SimError, SimInputStream, SimOutputStream


class AudioStream(Resource):
    kind = "audio-stream"
    release_waits_for_use = False  # stopping the stream is safe from any thread

    def __init__(self, direction: str, device: str, sample_rate: int, channels: int, block_size: int,
                 sample_format: str, *, queue_blocks: int = 32, overflow: str = "drop_oldest",
                 buffer_seconds: float = 1.0):
        super().__init__(f"{direction} {device or 'default'}")
        self.direction, self.device, self.sample_rate = direction, device, int(sample_rate)
        self.channels, self.block_size, self.sample_format = int(channels), int(block_size), sample_format
        self.simulated = is_simulated(device)
        self.native = None
        self.device_name = device
        self.overflows = 0          # driver-reported input overflows (samples lost in the device)
        self.underflows = 0         # driver-reported output underflows
        self.dropped_blocks = 0     # input blocks discarded by the queue policy
        self.dropped_frames = 0     # output frames discarded by the buffer policy
        self.silent_frames = 0      # output frames played as silence because the buffer was empty
        self.frames = 0             # frames captured or played
        self.overflow = overflow
        # input side
        self._q: deque = deque()
        self._q_max = max(1, int(queue_blocks))
        self._q_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready: asyncio.Event | None = None
        # output side
        self._out: deque = deque()
        self._out_offset = 0
        self._out_frames = 0
        self._out_cap = max(1, int(buffer_seconds * self.sample_rate))
        self._out_cv = threading.Condition()
        self._playing = False
        self._interrupted = False

    # ----- lifecycle -----
    def open(self) -> "AudioStream":
        cb = self._on_input if self.direction == "input" else self._on_output
        args = dict(samplerate=self.sample_rate, channels=self.channels, blocksize=self.block_size,
                    dtype=self.sample_format, callback=cb)
        try:
            if self.simulated:
                cls = SimInputStream if self.direction == "input" else SimOutputStream
                self.native = cls(self.device, **args)
                self.device_name = self.device
            else:
                sd = load_sounddevice()
                cls = sd.InputStream if self.direction == "input" else sd.OutputStream
                self.native = cls(device=parse_device(self.device), latency=self._latency, **args)
                try:
                    self.device_name = sd.query_devices(self.native.device)["name"]
                except Exception:
                    self.device_name = str(self.native.device)
        except SimError as exc:
            raise NodeError(str(exc)) from None
        except Exception as exc:  # PortAudioError, ValueError (bad device, unsupported settings)
            raise NodeError(f"cannot open audio {self.direction} {self.device or '(default)'}: {exc}") from None
        self.label = f"{self.direction} {self.device_name}"
        return self

    _latency = "high"

    def start(self) -> None:
        self.check()
        try:
            self.native.start()
        except Exception as exc:
            raise NodeError(f"cannot start audio {self.direction}: {exc}") from None

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop, self._ready = loop, asyncio.Event()

    def interrupt(self) -> None:
        with self._out_cv:
            self._interrupted = True
            self._out_cv.notify_all()
        self._wake()

    def _release(self) -> None:
        n = self.native
        graceful = self.direction == "output" and not self._interrupted
        try:
            if n is not None:
                try:  # stop() plays out what the driver still holds; abort() discards it (cancel)
                    n.stop() if graceful or not hasattr(n, "abort") else n.abort()
                finally:
                    n.close()
        finally:
            self.interrupt()

    # ----- inspection -----
    @property
    def latency(self) -> float:
        lat = getattr(self.native, "latency", 0.0) if self.native is not None else 0.0
        return float(lat[0] if isinstance(lat, (tuple, list)) else lat)

    def info(self) -> dict:
        return {"direction": self.direction, "device": self.device_name, "simulated": self.simulated,
                "sample_rate": self.sample_rate, "channels": self.channels, "block_size": self.block_size,
                "sample_format": self.sample_format,
                "input_latency": self.latency if self.direction == "input" else None,
                "output_latency": self.latency if self.direction == "output" else None,
                "frames": self.frames, "overflows": self.overflows, "underflows": self.underflows,
                "dropped_blocks": self.dropped_blocks, "dropped_frames": self.dropped_frames,
                "silent_frames": self.silent_frames, "queued_frames": self.queued_frames}

    # ----- input: driver thread -> bounded queue -> stream body -----
    def _on_input(self, indata, frames, time_info, status) -> None:
        if status.input_overflow:
            self.overflows += 1
        try:  # some host APIs (MME, DirectSound, some ALSA) report an ADC time of 0
            now, adc = float(time_info.currentTime), float(time_info.inputBufferAdcTime)
            lag = now - adc if 0 < adc <= now and now - adc < 1.0 else 0.0
        except (AttributeError, TypeError, ValueError):
            lag = 0.0
        item = (indata.copy(), time.time() - lag, self.frames)  # the driver reuses indata
        self.frames += frames
        with self._q_lock:
            if len(self._q) >= self._q_max:
                self.dropped_blocks += 1
                if self.overflow == "drop_newest":
                    return
                self._q.popleft()
            self._q.append(item)
        self._wake()

    def _wake(self) -> None:
        loop, ev = self._loop, self._ready
        if loop is not None and ev is not None:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:  # the loop has closed
                pass

    async def next_block(self, timeout: float):
        """The oldest queued (samples, time, frame), or None after ``timeout`` or when closed."""
        while True:
            with self._q_lock:
                if self._q:
                    return self._q.popleft()
                self._ready.clear()
            if self.closed:
                return None
            try:
                await asyncio.wait_for(self._ready.wait(), timeout)
            except asyncio.TimeoutError:
                return None

    @property
    def queued_blocks(self) -> int:
        return len(self._q)

    # ----- output: workflow thread -> bounded buffer -> driver thread -----
    @property
    def queued_frames(self) -> int:
        if self.direction == "output":
            return self._out_frames
        with self._q_lock:
            return sum(len(x[0]) for x in self._q)

    def write(self, data: np.ndarray, when_full: str, timeout: float) -> int:
        """Queue frames for playback. Returns the number of frames discarded."""
        self.check()
        n = len(data)
        if n > self._out_cap:
            if when_full == "drop_newest":
                self.dropped_frames += n
                return n
            if when_full != "drop_oldest":
                raise NodeError(f"{n} frames do not fit the {self._out_cap}-frame playback buffer; "
                                "raise buffer_seconds")
            data, dropped = data[-self._out_cap:], n - self._out_cap
            self.dropped_frames += dropped
            n = len(data)
        else:
            dropped = 0
        deadline = time.monotonic() + timeout
        with self._out_cv:
            while self._out_frames + n > self._out_cap:
                if when_full == "drop_newest":
                    self.dropped_frames += n
                    return dropped + n
                if when_full == "drop_oldest":
                    dropped += self._discard_oldest(self._out_frames + n - self._out_cap)
                    break
                left = deadline - time.monotonic()
                if self._interrupted or self.closed:
                    raise NodeError("audio output stopped")
                if left <= 0:
                    raise NodeError(f"the playback buffer stayed full for {timeout:g} s")
                self._out_cv.wait(min(left, 0.1))
            self._out.append(data)
            self._out_frames += n
            self._playing = True
        return dropped

    def _discard_oldest(self, frames: int) -> int:
        done = 0
        while done < frames and self._out:
            head = self._out[0]
            avail = len(head) - self._out_offset
            take = min(avail, frames - done)
            self._out_offset += take
            done += take
            if self._out_offset >= len(head):
                self._out.popleft()
                self._out_offset = 0
        self._out_frames -= done
        self.dropped_frames += done
        return done

    def _on_output(self, outdata, frames, time_info, status) -> None:
        if status.output_underflow:
            self.underflows += 1
        if not self._out_cv.acquire(blocking=False):  # never wait in the audio thread
            outdata.fill(0)
            if self._playing:
                self.silent_frames += frames
            return
        try:
            pos = 0
            while pos < frames and self._out:
                head = self._out[0]
                take = min(len(head) - self._out_offset, frames - pos)
                outdata[pos:pos + take] = head[self._out_offset:self._out_offset + take]
                pos += take
                self._out_offset += take
                if self._out_offset >= len(head):
                    self._out.popleft()
                    self._out_offset = 0
            self._out_frames -= pos
            self.frames += pos
            if pos < frames:
                outdata[pos:].fill(0)
                if self._playing:
                    self.silent_frames += frames - pos
                if not self._out:
                    self._playing = False
            self._out_cv.notify_all()
        finally:
            self._out_cv.release()

    def drain(self, timeout: float) -> bool:
        """Wait until queued frames have been played. False on timeout or interruption."""
        deadline = time.monotonic() + timeout
        with self._out_cv:
            while self._out_frames > 0 and not self.closed and not self._interrupted:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._out_cv.wait(min(left, 0.1))
        return self._out_frames == 0


STREAM_TYPE = resource_type(STREAM, AudioStream, "Audio stream", color="#bf360c",
                            description="An open microphone or speaker stream (sounddevice or simulated).")


def open_stream(direction: str, p: dict, channels: int | None = None, sample_rate: int | None = None,
                **kw) -> AudioStream:
    s = AudioStream(direction, p["device"], sample_rate or p["sample_rate"], channels or p["channels"],
                    p["block_size"], p["sample_format"], **kw)
    s._latency = p["latency"]
    return s.open()
