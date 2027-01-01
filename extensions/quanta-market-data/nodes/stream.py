"""Candles as a stream: replay of historical data, a batch player driven by events, and a stream guard for any
candle source, so historical and live feeds look the same downstream (registered type ``Candle`` only)."""
from __future__ import annotations

import asyncio
import time as _time

import numpy as np
import pyarrow as pa
import pyarrow.dataset as ds

from quanta.sdk import EventInput, EventOutput, Input, Node, NodeError, Output, Parameter

from .core import CAT, ohlc_dict
from .model import CANDLE, CANDLES, Candle, batch_from_candles, instrument_codes, require_candles, row_candle, timestamps_ns
from .scan import scan_dataset, source_params
from .sources import local_path, _progress

CANDLE_OUTPUTS = {"candle": Output(CANDLE), "ohlc": Output("core.dict", "open, high, low, close, volume, time for generic plots"),
                  "key": Output("core.string", "instrument key"), "index": Output("core.int", "0-based position in the replay")}


def _sorted_rows(t: pa.Table, sort: bool) -> np.ndarray:
    """Row order for playback: time order. Unsorted input is an error unless ``sort`` is set (then ties keep file order)."""
    ts = timestamps_ns(t)
    if np.any(np.diff(ts) < 0):
        if not sort:
            raise NodeError("candles are not in time order; sort them first (Candle Sort) or set sort = true (an explicit reorder)")
        return np.argsort(ts, kind="stable")
    return np.arange(len(ts))


def _read_local(p, ctx) -> pa.Table:
    path = local_path(p["path"], ctx)
    if not path.exists():
        raise NodeError(f"path does not exist: {path}")
    if path.is_file() and path.suffix.lower() in (".csv", ".tsv", ".txt"):
        from .sources import CsvCandleSource
        n = CsvCandleSource()
        n.parameters = {**{k: v.default for k, v in CsvCandleSource.parameters.items()}, **{k: p[k] for k in p if k in CsvCandleSource.parameters}}
        return n.process({}, ctx)["candles"]
    dataset = ds.dataset(str(path), format="parquet", partitioning="hive")
    return scan_dataset(dataset, p, ctx, progress=_progress(ctx))[0]


class MarketReplay(Node):
    """Historical Market Replay: reads candles (local Parquet or CSV, with the source parameters) and emits them one at a
    time as Candle values, in time order, with the candle's own time as the virtual time. Downstream nodes cannot tell it
    from a live feed. ``speed`` paces playback against the wall clock: 1 = real time between candle starts, 0 = as fast as
    the workflow allows. Nothing is filled in: a gap in the data is a gap in the replay."""
    identifier = "quanta.marketdata.replay"
    display_name = "Historical Market Replay"
    category = CAT
    time_domain = "virtual"
    run_in_thread = False
    outputs = {**CANDLE_OUTPUTS, "progress": Output("core.float")}
    event_inputs = {"pause": EventInput(), "resume": EventInput(), "set_speed": EventInput("payload: speed")}
    event_outputs = {"emitted": EventOutput("payload: symbol, time, index"), "end": EventOutput("payload: candle count")}
    parameters = {"path": Parameter("string", default=""),
                  "speed": Parameter("float", default=0.0, minimum=0.0, runtime_mutable=True,
                                     description="1 = real time, 1000 = 1000x, 0 = as fast as possible"),
                  "sort": Parameter("bool", default=False, description="reorder unsorted input by time (explicit)"),
                  "max_candles": Parameter("int", default=0, minimum=0, description="stop after this many candles; 0 = all"),
                  **source_params()}

    def setup(self, ctx):
        self._wake = None

    def process(self, inputs, ctx):
        if self._wake is None:
            self._wake = asyncio.Event()
            self._running, self._speed = True, self.parameters["speed"]
        port = ctx.event.port if ctx.event else ""
        if port == "pause":
            self._running = False
        elif port == "resume":
            self._running = True
        elif port == "set_speed":
            v = ctx.event.payload
            v = v.get("speed") if isinstance(v, dict) else v
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise NodeError("set_speed: expected a speed of 0 or more")
            self._speed = float(v)
        self._wake.set()
        return {}

    async def generate(self, ctx):
        if self._wake is None:
            self._wake = asyncio.Event()
            self._running, self._speed = True, self.parameters["speed"]
        p = self.parameters
        table = await asyncio.to_thread(_read_local, p, ctx)
        order = _sorted_rows(table, p["sort"])
        n = len(order) if not p["max_candles"] else min(len(order), p["max_candles"])
        ts = timestamps_ns(table)
        t0 = int(ts[order[0]]) if n else 0
        vt = 0.0
        prev, wall = None, None
        for i in range(n):
            if ctx.cancelled:
                return
            while not self._running and not ctx.cancelled:
                self._wake.clear()
                await ctx.wait_for(self._wake, None)
            c = row_candle(table, int(order[i]))
            gap = 0.0 if prev is None else max(0.0, (c.timestamp - prev).total_seconds())
            if self._speed > 0 and wall is not None and gap > 0:
                delay = wall + gap / self._speed - _time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
            prev = c.timestamp
            vt = (int(ts[order[i]]) - t0) / 1e9
            ctx.count("candles")
            await ctx.emit({"candle": c, "ohlc": ohlc_dict(c, c.end), "key": c.key, "index": i, "progress": (i + 1) / n},
                           {"emitted": {"symbol": c.symbol, "time": c.timestamp.isoformat(), "index": i}}, time=vt)
            wall = _time.monotonic()
        await ctx.emit({}, {"end": n}, time=vt)


class CandleBatchPlayer(Node):
    """Plays a candle batch one candle per ``next`` event (for example a clock's tick): the same Candle values a live
    feed would deliver, but driven by the workflow, so a validated and filtered batch can be replayed. Candles come
    in time order (an error unless ``sort``). ``restart`` begins again; a new batch on the input does too. ``end`` fires
    after the last candle."""
    identifier = "quanta.marketdata.player"
    display_name = "Candle Batch Player"
    category = CAT
    stateful = True
    inputs = {"candles": Input(CANDLES)}
    outputs = {**CANDLE_OUTPUTS, "remaining": Output("core.int")}
    event_inputs = {"next": EventInput("payload: number of candles to play (default 1)"), "restart": EventInput()}
    event_outputs = {"emitted": EventOutput("payload: symbol, time, index"), "end": EventOutput("payload: candle count")}
    parameters = {"sort": Parameter("bool", default=False, description="reorder unsorted input by time (explicit)")}

    def setup(self, ctx):
        self._t, self._order, self._i = None, None, 0

    def reset(self):
        self._t, self._order, self._i = None, None, 0

    def process(self, inputs, ctx):
        t = require_candles(inputs["candles"])
        if t is not self._t:
            self._t, self._order, self._i = t, _sorted_rows(t, self.parameters["sort"]), 0
        if ctx.event and ctx.event.port == "restart":
            self._i = 0
            return {}
        if self._i >= len(self._order):
            return {}
        c = row_candle(t, int(self._order[self._i]))
        i, self._i = self._i, self._i + 1
        ctx.fire("emitted", {"symbol": c.symbol, "time": c.timestamp.isoformat(), "index": i})
        if self._i == len(self._order):
            ctx.fire("end", self._i)
        return {"candle": c, "ohlc": ohlc_dict(c, c.end), "key": c.key, "index": i, "remaining": len(self._order) - self._i}


class CandleStream(Node):
    """Stream guard: takes Candle values from any source, historical or live, and passes on only those that keep the
    stream valid: per instrument, timestamps must be strictly increasing (older or repeated candles are rejected with a
    reason, counted, and reported on ``rejected``), and with ``only_complete`` a candle whose ``complete`` flag is false
    is held back. Accepted candles leave unchanged (nothing is altered or filled in). ``window`` is the last ``size``
    accepted candles of that instrument as a candle batch."""
    identifier = "quanta.marketdata.stream"
    display_name = "Candle Stream"
    category = CAT
    stateful = True
    inputs = {"candle": Input(CANDLE)}
    outputs = {**CANDLE_OUTPUTS, "window": Output(CANDLES, "the last `size` accepted candles of this instrument"),
               "accepted": Output("core.int"), "rejected_count": Output("core.int")}
    event_outputs = {"rejected": EventOutput("payload: reason, symbol, time")}
    parameters = {"size": Parameter("int", default=256, minimum=1, description="candles kept per instrument for window"),
                  "only_complete": Parameter("bool", default=True, description="hold back candles flagged incomplete"),
                  "reject_older": Parameter("bool", default=True, description="reject candles not newer than the last one of their instrument")}

    def setup(self, ctx):
        self._last, self._win, self._n, self._bad, self._seen = {}, {}, 0, 0, 0

    def reset(self):
        self._last, self._win, self._n, self._bad, self._seen = {}, {}, 0, 0, 0

    def _reject(self, ctx, c, why):
        self._bad += 1
        ctx.count("rejected")
        ctx.fire("rejected", {"reason": why, "symbol": c.symbol, "time": c.timestamp.isoformat()})
        return {"rejected_count": self._bad}

    def process(self, inputs, ctx):
        c: Candle = inputs["candle"]
        p = self.parameters
        if p["only_complete"] and c.complete is False:
            return self._reject(ctx, c, "incomplete candle")
        last = self._last.get(c.key)
        if p["reject_older"] and last is not None and c.timestamp <= last:
            return self._reject(ctx, c, "duplicate timestamp" if c.timestamp == last else "out of order")
        self._last[c.key] = c.timestamp
        w = self._win.setdefault(c.key, [])
        w.append(c)
        if len(w) > p["size"]:
            del w[0]
        self._n += 1
        return {"candle": c, "ohlc": ohlc_dict(c, c.end), "key": c.key, "index": self._n - 1,
                "window": batch_from_candles(list(w)), "accepted": self._n, "rejected_count": self._bad}
