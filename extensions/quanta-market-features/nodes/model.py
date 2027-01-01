"""Registered types: Feature Series and Sample Set. Plain NumPy arrays, shared between nodes without copies."""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import numpy as np
import pyarrow as pa

from quanta.sdk import NodeError, TypeDef

FEATURES = "quanta.features.series"
SAMPLES = "quanta.features.samples"
ARRAY = "quanta.numpy.ndarray"
CAT = "Market / Features"


def iso(ns) -> str:
    return datetime.fromtimestamp(int(ns) / 1e9, timezone.utc).isoformat().replace("+00:00", "Z")


class FeatureSeries:
    """Feature rows aligned with candle rows: ``values`` float32 [N, F] (NaN where invalid), ``valid`` bool [N, F],
    ordered ``names`` (deterministic: the order features were added), ``ts`` (candle START, ns UTC), ``inst`` instrument
    codes into ``keys`` and the configuration of every feature (``config``). The row order is that of the candle batch the
    features were computed from. ``gap_ns`` and ``session_tz`` record the segment policy used."""

    def __init__(self, values, valid, names, ts, inst, keys, config=None, interval_ns=None, gap_ns=None, session_tz=None):
        values = np.asarray(values, np.float32)
        if values.ndim != 2 or values.shape != np.shape(valid) or values.shape[1] != len(names):
            raise NodeError(f"feature series: values {values.shape}, valid {np.shape(valid)} and {len(names)} names do not agree")
        if len(set(names)) != len(names):
            dup = sorted({n for n in names if list(names).count(n) > 1})
            raise NodeError(f"duplicate feature names: {dup}")
        if len(ts) != len(values) or len(inst) != len(values):
            raise NodeError("feature series: timestamps and instruments must have one entry per row")
        self.values, self.valid, self.names = values, np.asarray(valid, bool), tuple(names)
        self.ts, self.inst, self.keys = np.asarray(ts, np.int64), np.asarray(inst, np.int32), tuple(keys)
        self.config, self.interval_ns, self.gap_ns, self.session_tz = dict(config or {}), interval_ns, gap_ns, session_tz

    @property
    def n(self) -> int:
        return self.values.shape[0]

    @property
    def f(self) -> int:
        return self.values.shape[1]

    def row_valid(self) -> np.ndarray:
        return self.valid.all(axis=1) if self.f else np.ones(self.n, bool)

    def select(self, names) -> "FeatureSeries":
        idx = []
        for n in names:
            if n not in self.names:
                raise NodeError(f"no feature '{n}'; available: {list(self.names)}")
            idx.append(self.names.index(n))
        return FeatureSeries(self.values[:, idx], self.valid[:, idx], [self.names[i] for i in idx], self.ts, self.inst, self.keys,
                             {self.names[i]: self.config.get(self.names[i], {}) for i in idx}, self.interval_ns, self.gap_ns,
                             self.session_tz)

    def to_table(self) -> pa.Table:
        cols = {"timestamp": pa.array(self.ts, pa.timestamp("ns", "UTC")),
                "key": pa.array(np.asarray(self.keys, dtype=object)[self.inst].tolist() if self.n else [], pa.string())}
        for i, nm in enumerate(self.names):
            cols[nm] = pa.array(self.values[:, i], pa.float32(), mask=~self.valid[:, i])
        return pa.table(cols)


class SampleSet:
    """Windows of features, stored lazily: ``source`` holds the feature rows once and each sample is the ``L`` rows
    starting at ``starts[i]``, so ``x`` [B, L, F] is built per batch and the windows never sit in memory all at once.
    A sample's ``obs_time`` is the END of its last candle (the first moment the window is known); ``window_start`` is the
    start of its first candle. Targets (optional) are per horizon ``h`` (in candles): ``raw_return`` = ln(C[t+h]/C[t]),
    ``y`` = the training target (normalized when configured), ``target_time`` = END of candle t+h, the moment the target
    is resolved, and ``y_valid`` says whether the target exists."""

    def __init__(self, source, source_valid, source_ts, source_inst, source_orig, names, keys, L, starts, interval_ns=None,
                 horizons=(), y=None, y_valid=None, raw_return=None, sigma=None, target_time=None, config=None, partition=""):
        self.source, self.source_valid = source, source_valid
        self.source_ts, self.source_inst, self.source_orig = source_ts, source_inst, source_orig
        self.names, self.keys, self.L = tuple(names), tuple(keys), int(L)
        self.starts = np.asarray(starts, np.int64)
        self.interval_ns, self.horizons = interval_ns, tuple(horizons)
        self.y, self.y_valid, self.raw_return, self.sigma, self.target_time = y, y_valid, raw_return, sigma, target_time
        self.config, self.partition = dict(config or {}), partition
        last = self.starts + (self.L - 1)
        self.rows = source_orig[last] if len(last) else np.zeros(0, np.int64)
        self.inst = source_inst[last] if len(last) else np.zeros(0, np.int32)
        self.window_start = source_ts[self.starts] if len(last) else np.zeros(0, np.int64)
        iv = interval_ns or 0
        self.obs_time = (source_ts[last] + iv) if len(last) else np.zeros(0, np.int64)

    @property
    def n(self) -> int:
        return len(self.starts)

    @property
    def f(self) -> int:
        return self.source.shape[1]

    @property
    def shape(self) -> tuple[int, int, int]:
        return (self.n, self.L, self.f)

    def x(self, sel=None) -> np.ndarray:
        """float32 [b, L, F] for the selected samples (all when None); NaN marks invalid feature values."""
        st = self.starts if sel is None else self.starts[sel]
        idx = st[:, None] + np.arange(self.L)[None, :]
        x = self.source[idx] if len(st) else np.zeros((0, self.L, self.f), np.float32)
        return x

    def x_valid(self, sel=None) -> np.ndarray:
        st = self.starts if sel is None else self.starts[sel]
        idx = st[:, None] + np.arange(self.L)[None, :]
        return self.source_valid[idx] if len(st) else np.zeros((0, self.L, self.f), bool)

    def subset(self, sel, partition: str | None = None) -> "SampleSet":
        sel = np.asarray(sel)
        pick = (lambda a: None if a is None else a[sel])
        return SampleSet(self.source, self.source_valid, self.source_ts, self.source_inst, self.source_orig, self.names,
                         self.keys, self.L, self.starts[sel], self.interval_ns, self.horizons, pick(self.y),
                         pick(self.y_valid), pick(self.raw_return), pick(self.sigma), pick(self.target_time), self.config,
                         self.partition if partition is None else partition)

    def with_targets(self, horizons, y, y_valid, raw_return, sigma, target_time, config) -> "SampleSet":
        return SampleSet(self.source, self.source_valid, self.source_ts, self.source_inst, self.source_orig, self.names,
                         self.keys, self.L, self.starts, self.interval_ns, horizons, y, y_valid, raw_return, sigma,
                         target_time, {**self.config, **config}, self.partition)

    def time_range(self) -> tuple[str, str] | None:
        if not self.n:
            return None
        return iso(self.window_start.min()), iso(self.obs_time.max())


# ------------------------------------------------------------------ type definitions
def _npz(d: dict) -> bytes:
    b = io.BytesIO()
    np.savez(b, **d)
    return b.getvalue()


def _ser_features(s: FeatureSeries) -> dict:
    meta = {"names": list(s.names), "keys": list(s.keys), "config": s.config, "interval_ns": s.interval_ns, "gap_ns": s.gap_ns,
            "session_tz": s.session_tz}
    return {"npz": _npz({"values": s.values, "valid": s.valid, "ts": s.ts, "inst": s.inst}), "meta": json.dumps(meta)}


def _des_features(d: dict) -> FeatureSeries:
    z = np.load(io.BytesIO(d["npz"]))
    m = json.loads(d["meta"])
    return FeatureSeries(z["values"], z["valid"], m["names"], z["ts"], z["inst"], m["keys"], m["config"], m["interval_ns"],
                         m["gap_ns"], m["session_tz"])


def _features_preview(s: FeatureSeries) -> dict:
    lines = [f"Feature series: {s.n:,} rows x {s.f} features, {len(s.keys)} instrument(s)", "features: " + ", ".join(s.names)]
    for i, nm in enumerate(s.names):
        v = s.values[:, i][s.valid[:, i]]
        lines.append(f"  {nm}: valid {len(v):,}/{s.n:,}" + (f", mean {v.mean():.6g}, std {v.std():.6g}" if len(v) else ""))
    return {"kind": "text", "text": "\n".join(lines[:40])}


def _features_meta(s: FeatureSeries) -> dict:
    return {"rows": s.n, "features": list(s.names), "instruments": len(s.keys),
            "first": iso(s.ts.min()) if s.n else None, "last": iso(s.ts.max()) if s.n else None,
            "valid_rows": int(s.row_valid().sum())}


def _ser_samples(s: SampleSet) -> dict:
    arrays = {"source": s.source, "source_valid": s.source_valid, "source_ts": s.source_ts, "source_inst": s.source_inst,
              "source_orig": s.source_orig, "starts": s.starts}
    for k in ("y", "y_valid", "raw_return", "sigma", "target_time"):
        if getattr(s, k) is not None:
            arrays[k] = getattr(s, k)
    meta = {"names": list(s.names), "keys": list(s.keys), "L": s.L, "interval_ns": s.interval_ns, "horizons": list(s.horizons),
            "config": s.config, "partition": s.partition}
    return {"npz": _npz(arrays), "meta": json.dumps(meta)}


def _des_samples(d: dict) -> SampleSet:
    z = np.load(io.BytesIO(d["npz"]))
    m = json.loads(d["meta"])
    g = lambda k: z[k] if k in z.files else None  # noqa: E731
    return SampleSet(z["source"], z["source_valid"], z["source_ts"], z["source_inst"], z["source_orig"], m["names"], m["keys"],
                     m["L"], z["starts"], m["interval_ns"], m["horizons"], g("y"), g("y_valid"), g("raw_return"), g("sigma"),
                     g("target_time"), m["config"], m["partition"])


def _samples_meta(s: SampleSet) -> dict:
    return {"samples": s.n, "shape": list(s.shape), "features": list(s.names), "horizons": list(s.horizons),
            "partition": s.partition, "range": s.time_range(), "has_targets": s.y is not None}


def _samples_preview(s: SampleSet) -> dict:
    tr = s.time_range()
    t = f"Sample set{' ' + s.partition if s.partition else ''}: x shape {s.shape}, {len(s.keys)} instrument(s)"
    t += f"\nfeatures: {', '.join(s.names)}"
    if tr:
        t += f"\nobserved {tr[0]} .. {tr[1]}"
    if s.y is not None:
        t += f"\nhorizons (candles): {list(s.horizons)}; targets valid: {s.y_valid.sum(axis=0).tolist()}"
    return {"kind": "text", "text": t}


FEATURES_TYPE = TypeDef(
    FEATURES, "Feature series", "#8e24aa",
    "Float32 feature matrix [rows, features] aligned with the rows of a candle batch, with ordered feature names, candle start "
    "timestamps, instrument codes, a validity mask per value and the configuration of every feature. NaN where a value is not valid.",
    validator=lambda v: isinstance(v, FeatureSeries), metadata=_features_meta, preview=_features_preview,
    serialize=_ser_features, deserialize=_des_features)

SAMPLES_TYPE = TypeDef(
    SAMPLES, "Sample set", "#6a1b9a",
    "Windows [samples, time, features] of a feature series, built lazily; a window never crosses an instrument, gap or session "
    "boundary configured for it. With targets: one column per horizon, with the time each target resolves.",
    validator=lambda v: isinstance(v, SampleSet), metadata=_samples_meta, preview=_samples_preview,
    serialize=_ser_samples, deserialize=_des_samples)
