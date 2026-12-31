"""Simulated audio devices with the shape of sounddevice streams, so the whole capture and
playback path (callback, bounded buffers, overflow policies) runs without hardware.

Inputs, as the device name of Microphone Input:

* ``sim://sine?frequency=440&amplitude=0.5`` a sine (channel k is shifted by k * 90 degrees).
* ``sim://noise?amplitude=0.1&seed=1`` uniform white noise.
* ``sim://silence``.
* ``sim://chirp?start=100&stop=4000&period=2`` a repeating linear sweep.

Common options: ``stall_every=N`` and ``stall=seconds`` pause the generator after every N
blocks (a late driver, so the consumer sees bursts), ``overflow_every=N`` reports a driver
input overflow every N blocks.

Output: ``sim://null`` consumes audio in real time and keeps the last ``keep`` seconds
(default 10) in ``recorded`` for inspection."""
from __future__ import annotations

import threading
import time
import urllib.parse
from collections import deque
from types import SimpleNamespace

import numpy as np

from .common import SIM_INPUTS, SIM_OUTPUTS, from_float


class SimError(ValueError):
    pass


def _parse(url: str, allowed: tuple[str, ...], defaults: dict) -> tuple[str, dict]:
    parts = urllib.parse.urlsplit(url)
    profile = parts.netloc or parts.path.strip("/")
    if parts.scheme != "sim" or profile not in allowed:
        raise SimError(f"unknown simulated device {url!r}; choose one of {', '.join('sim://' + a for a in allowed)}")
    opts = dict(defaults)
    for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if k not in opts:
            raise SimError(f"{url}: unknown option {k!r} (known: {', '.join(opts)})")
        try:
            opts[k] = type(opts[k])(v)
        except ValueError:
            raise SimError(f"{url}: option {k!r} must be a number") from None
    return profile, opts


class _SimStream:
    def __init__(self, samplerate, channels, blocksize, dtype, callback):
        self.samplerate = float(samplerate)
        self.channels = int(channels)
        self.blocksize = int(blocksize) or 512
        self.dtype = dtype
        self.callback = callback
        self.latency = self.blocksize / self.samplerate
        self.device = -1
        self._stop = threading.Event()
        self._thread = None
        self._t0 = time.monotonic()
        self.blocks = 0

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def time(self) -> float:
        return time.monotonic() - self._t0

    def start(self):
        self._stop.clear()
        self._t0 = time.monotonic()
        self._thread = threading.Thread(target=self._run, name=f"sim-audio-{self.name}", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)

    abort = stop

    def close(self):
        self.stop()

    def _pace(self):
        period = self.blocksize / self.samplerate
        n = 0
        while not self._stop.is_set():
            due = (n + 1) * period
            delay = due - self.time
            if delay > 0 and self._stop.wait(delay):
                return
            yield n
            n += 1
            self.blocks = n


class SimInputStream(_SimStream):
    def __init__(self, url, samplerate, channels, blocksize, dtype, callback):
        self.profile, self.opts = _parse(url, SIM_INPUTS, {
            "frequency": 440.0, "amplitude": 0.5, "seed": 0, "start": 100.0, "stop": 4000.0, "period": 2.0,
            "stall_every": 0, "stall": 0.0, "overflow_every": 0})
        self.name = self.profile
        super().__init__(samplerate, channels, blocksize, dtype, callback)
        self._rng = np.random.default_rng(int(self.opts["seed"]))

    def _signal(self, n: int) -> np.ndarray:
        o, bs, sr = self.opts, self.blocksize, self.samplerate
        t = (n * bs + np.arange(bs)) / sr
        if self.profile == "silence":
            x = np.zeros((bs, self.channels))
        elif self.profile == "noise":
            x = self._rng.uniform(-o["amplitude"], o["amplitude"], (bs, self.channels))
        else:
            if self.profile == "sine":
                ph = 2 * np.pi * o["frequency"] * t
            else:  # chirp: linear sweep, restarting every period
                tau = np.mod(t, o["period"])
                k = (o["stop"] - o["start"]) / o["period"]
                ph = 2 * np.pi * (o["start"] * tau + 0.5 * k * tau ** 2)
            x = o["amplitude"] * np.sin(ph[:, None] + np.arange(self.channels) * (np.pi / 2))
        return from_float(x, self.dtype)

    def _run(self):
        o = self.opts
        for n in self._pace():
            now = self.time
            info = SimpleNamespace(inputBufferAdcTime=now - self.latency, currentTime=now, outputBufferDacTime=0.0)
            status = SimpleNamespace(input_overflow=bool(o["overflow_every"]) and (n + 1) % int(o["overflow_every"]) == 0,
                                     output_underflow=False)
            self.callback(self._signal(n), self.blocksize, info, status)
            if o["stall_every"] and (n + 1) % int(o["stall_every"]) == 0 and self._stop.wait(o["stall"]):
                return


class SimOutputStream(_SimStream):
    def __init__(self, url, samplerate, channels, blocksize, dtype, callback):
        self.profile, self.opts = _parse(url, SIM_OUTPUTS, {"keep": 10.0})
        self.name = self.profile
        super().__init__(samplerate, channels, blocksize, dtype, callback)
        self.recorded = deque()
        self._rec_lock = threading.Lock()
        self.frames_played = 0
        self._keep = max(1, int(self.opts["keep"] * self.samplerate / self.blocksize))

    def _run(self):
        for _ in self._pace():
            out = np.zeros((self.blocksize, self.channels), dtype=self.dtype)
            now = self.time
            info = SimpleNamespace(inputBufferAdcTime=0.0, currentTime=now, outputBufferDacTime=now + self.latency)
            self.callback(out, self.blocksize, info, SimpleNamespace(input_overflow=False, output_underflow=False))
            with self._rec_lock:
                self.recorded.append(out)
                while len(self.recorded) > self._keep:
                    self.recorded.popleft()
            self.frames_played += self.blocksize

    def recording(self) -> np.ndarray:
        with self._rec_lock:
            blocks = list(self.recorded)
        return np.concatenate(blocks) if blocks else np.zeros((0, self.channels), dtype=self.dtype)


SIMULATED_DEVICES = [
    *({"index": None, "name": f"sim://{p}", "hostapi": "simulated", "max_input_channels": 64,
       "max_output_channels": 0, "default_samplerate": 48000.0, "simulated": True} for p in SIM_INPUTS),
    *({"index": None, "name": f"sim://{p}", "hostapi": "simulated", "max_input_channels": 0,
       "max_output_channels": 64, "default_samplerate": 48000.0, "simulated": True} for p in SIM_OUTPUTS),
]
