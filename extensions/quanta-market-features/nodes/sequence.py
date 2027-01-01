"""Sequence nodes: windows of features, prediction targets, chronological splitting, batches, validation, preview."""
from __future__ import annotations

from collections import deque

import numpy as np
import pyarrow as pa

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from . import engine as E
from .model import ARRAY, CAT, FEATURES, SAMPLES, FeatureSeries, SampleSet, iso

CANDLES = "quanta.marketdata.candles"
CHUNK = 50_000


def _policy_params() -> dict:
    return {
        "break_at_gap": Parameter("bool", default=True, description="a window never spans a gap longer than max_gap"),
        "max_gap": Parameter("string", default="", description="longest step that is not a gap (for example 1m); empty = one interval"),
        "break_at_session": Parameter("bool", default=False, description="a window never spans a local date change"),
        "session_timezone": Parameter("string", default="UTC"),
    }


def _policy(p, interval_ns, fr) -> tuple[int | None, str | None]:
    """(gap_ns, session_tz) of a node's parameters; ``fr`` is anything with ts / inst used to infer the interval."""
    gap = None
    if p["break_at_gap"]:
        gap = E.parse_interval(p["max_gap"]) or interval_ns
        if gap is None and fr is not None and len(fr.ts) > 1:
            o = np.lexsort((fr.ts, fr.inst))
            gap = E.infer_interval(fr.ts[o], fr.inst[o])
        if gap is None:
            raise NodeError("break_at_gap needs max_gap or a known candle interval (at least two candles of one instrument)")
    return gap, (p["session_timezone"] if p["break_at_session"] else None)


class HistoricalSequenceBuilder(Node):
    """Windows of ``context_length`` consecutive feature rows ending at every ``stride``-th candle, per instrument. A window
    never crosses an instrument change, a gap longer than ``max_gap`` or (optionally) a session boundary. With
    ``require_valid`` a window containing any invalid feature value (warm-up, bad prices) is skipped and counted. Windows are
    stored lazily (start offsets into one feature matrix), never materialized together. The sample's observation time is the
    END of its last candle."""
    identifier = "quanta.features.sequences"
    display_name = "Historical Sequence Builder"
    category = CAT
    inputs = {"features": Input(FEATURES)}
    outputs = {"samples": Output(SAMPLES), "count": Output("core.int"), "shape": Output("core.list"), "stats": Output("core.dict")}
    parameters = {"context_length": Parameter("int", default=64, minimum=1, description="candles per window (time dimension)"),
                  "stride": Parameter("int", default=1, minimum=1, description="candles between window ends"),
                  "require_valid": Parameter("bool", default=True), **_policy_params()}

    def process(self, inputs, ctx):
        p = self.parameters
        fs: FeatureSeries = inputs["features"]
        L, stride = p["context_length"], p["stride"]
        if fs.f == 0:
            raise NodeError("the feature series has no features")
        gap, tz = _policy(p, fs.interval_ns, fs)
        segs = E.segments(fs, gap_ns=gap, session_tz=tz)
        order = np.concatenate(segs) if segs else np.zeros(0, np.int64)
        same_order = bool(np.array_equal(order, np.arange(fs.n)))
        src = fs.values if same_order else fs.values[order]
        sv = fs.valid if same_order else fs.valid[order]
        sts, sinst = (fs.ts, fs.inst) if same_order else (fs.ts[order], fs.inst[order])
        rv = sv.all(axis=1)
        cs = np.concatenate([[0], np.cumsum(~rv)])
        starts, off, possible, short = [], 0, 0, 0
        for s in segs:
            m = len(s)
            if m >= L:
                st = off + np.arange(0, m - L + 1, stride)
                starts.append(st)
                possible += len(st)
            else:
                short += 1
            off += m
        starts = np.concatenate(starts) if starts else np.zeros(0, np.int64)
        skipped = 0
        if p["require_valid"] and len(starts):
            bad = (cs[starts + L] - cs[starts]) > 0
            skipped = int(bad.sum())
            starts = starts[~bad]
        iv = fs.interval_ns or E.infer_interval(sts, sinst)
        cfg = {"context_length": L, "stride": stride, "require_valid": p["require_valid"], "gap_ns": gap, "session_tz": tz,
               "feature_config": fs.config}
        ss = SampleSet(src, sv, sts, sinst, order.astype(np.int64), fs.names, fs.keys, L, starts, iv, config=cfg)
        stats = {"rows": fs.n, "segments": len(segs), "segments_shorter_than_context": short, "windows_possible": possible,
                 "windows_skipped_invalid": skipped, "windows": int(len(starts)), "rows_reordered": not same_order}
        ctx.count("windows", len(starts))
        return {"samples": ss, "count": int(len(starts)), "shape": list(ss.shape), "stats": stats}


class RollingSequenceBuilder(Node):
    """Streaming counterpart: keeps the last ``context_length`` feature rows of every instrument and outputs the current
    window as an array [1, L, F] once it is full and valid. State is independent per instrument, restarts after a gap longer
    than ``max_gap`` (or a session change) and the window never mixes instruments. Fed a multi-row feature series it
    consumes the rows in order and outputs the window at the last row. Identical values to the Historical builder's window
    ending at the same candle."""
    identifier = "quanta.features.rolling_sequence"
    display_name = "Rolling Sequence Builder"
    category = CAT
    stateful = True
    inputs = {"features": Input(FEATURES)}
    outputs = {"sequence": Output(ARRAY, "[1, L, F] float32, only when ready"), "ready": Output("core.bool"),
               "filled": Output("core.int", "rows in the window"), "key": Output("core.string")}
    parameters = {"context_length": Parameter("int", default=64, minimum=1),
                  "require_valid": Parameter("bool", default=True, description="not ready while the window holds an invalid value"),
                  **_policy_params()}

    def setup(self, ctx):
        self._st = {}

    def reset(self):
        self._st = {}

    def process(self, inputs, ctx):
        p = self.parameters
        fs: FeatureSeries = inputs["features"]
        L = p["context_length"]
        gap, tz = _policy(p, fs.interval_ns, fs if fs.n > 1 else None)
        if fs.n == 0:
            return {"ready": False, "filled": 0}
        last_key, last = None, None
        for i in range(fs.n):
            key = fs.keys[int(fs.inst[i])]
            t = int(fs.ts[i])
            st = self._st.get(key)
            day = int(E.local_parts(np.array([t]), tz)["day"][0]) if tz else 0
            if st is not None:
                if t <= st["ts"]:
                    raise NodeError(f"instrument '{key}': timestamp {t} is not after the previous one; rows must arrive in order")
                if (gap is not None and t - st["ts"] > gap) or (tz and day != st["day"]):
                    st = None
            if st is None:
                st = self._st[key] = {"rows": deque(maxlen=L), "ok": deque(maxlen=L), "ts": t, "day": day}
            st["ts"], st["day"] = t, day
            st["rows"].append(fs.values[i])
            st["ok"].append(bool(fs.valid[i].all()))
            last_key, last = key, st
        full = len(last["rows"]) == L
        good = full and (all(last["ok"]) or not p["require_valid"])
        out = {"ready": bool(good), "filled": len(last["rows"]), "key": last_key}
        if good:
            out["sequence"] = np.stack(list(last["rows"]))[None, :, :].astype(np.float32, copy=False)
        ctx.count("ready" if good else "warming")
        return out


class PredictionTargetBuilder(Node):
    """Adds targets to a sample set. For every horizon ``h`` (candles): raw_return = ln(C_{t+h} / C_t), t the last candle of
    the window and t+h the h-th next candle of the same instrument within the same segment (same gap / session policy as the
    windows, so the target never spans a gap or other instrument). Optional normalization: y = raw / (max(sigma_t, eps) *
    sqrt(h)) with sigma_t the exponentially weighted volatility at t (it includes r_t, which is known when the window is
    complete). ``target_time`` is the END of candle t+h, the moment the target is resolved, and is kept apart from the
    observation time (END of candle t). A sample whose target does not exist is dropped when ``require_all_horizons``."""
    identifier = "quanta.features.targets"
    display_name = "Prediction Target Builder"
    category = CAT
    inputs = {"samples": Input(SAMPLES), "candles": Input(CANDLES, "the candle batch the features were computed from")}
    outputs = {"samples": Output(SAMPLES), "count": Output("core.int"), "stats": Output("core.dict")}
    parameters = {"horizons": Parameter("string", default="5,30,120", description="comma-separated, in candles"),
                  "normalize": Parameter("bool", default=False),
                  "epsilon": Parameter("float", default=1e-8, minimum=0.0),
                  "vol_span": Parameter("float", default=30.0, minimum=0.0), "vol_halflife": Parameter("float", default=0.0, minimum=0.0),
                  "vol_alpha": Parameter("float", default=0.0, minimum=0.0, maximum=1.0),
                  "vol_min_periods": Parameter("int", default=20, minimum=1),
                  "require_all_horizons": Parameter("bool", default=True)}

    def process(self, inputs, ctx):
        p = self.parameters
        ss: SampleSet = inputs["samples"]
        try:
            hs = [int(x) for x in p["horizons"].replace(";", ",").split(",") if x.strip()]
        except ValueError:
            raise NodeError(f"horizons '{p['horizons']}' is not a list of integers") from None
        if not hs or min(hs) < 1 or len(set(hs)) != len(hs):
            raise NodeError("horizons must be distinct positive integers (candles)")
        fr = E.read_frame(inputs["candles"], "")
        if ss.n and (int(ss.source_orig.max()) >= fr.n or not np.array_equal(fr.ts[ss.source_orig], ss.source_ts)):
            raise NodeError("the candles are not the batch the features were computed from (row count or timestamps differ)")
        iv = ss.interval_ns or fr.interval_ns
        if iv is None:
            raise NodeError("the candle interval is unknown")
        gap, tz = ss.config.get("gap_ns"), ss.config.get("session_tz")
        segs = E.segments(fr, gap_ns=gap, session_tz=tz)
        close = fr.close
        rows = ss.rows
        H = len(hs)
        raw = np.full((ss.n, H), np.nan)
        ok = np.zeros((ss.n, H), bool)
        tt = np.zeros((ss.n, H), np.int64)
        for j, h in enumerate(hs):
            nxt = np.full(fr.n, -1, np.int64)
            for s in segs:
                if len(s) > h:
                    nxt[s[:-h]] = s[h:]
            n_r = nxt[rows]
            has = n_r >= 0
            a, b = close[rows[has]], close[n_r[has]]
            good = (a > 0) & (b > 0) & np.isfinite(a) & np.isfinite(b)
            r = np.full(len(a), np.nan)
            r[good] = np.log(b[good] / a[good])
            idx = np.nonzero(has)[0]
            raw[idx, j], ok[idx, j] = r, good
            tt[idx[good], j] = fr.ts[n_r[has]][good] + iv
        sigma = None
        y = raw.copy()
        if p["normalize"]:
            ew = E.EwVolatility(p["vol_alpha"], p["vol_halflife"], p["vol_span"], p["vol_min_periods"])
            sv, sok = E.run_batch(ew, fr, segs)
            sigma = np.where(sok[rows, 0], sv[rows, 0], np.nan)
            den = np.maximum(sigma, p["epsilon"])[:, None] * np.sqrt(np.array(hs, float))[None, :]
            with np.errstate(invalid="ignore", divide="ignore"):
                y = raw / den
            ok &= np.isfinite(sigma)[:, None]
        ok &= np.isfinite(y)
        y = np.where(ok, y, np.nan)
        cfg = {"horizons": hs, "normalize": p["normalize"], "epsilon": p["epsilon"],
               "target": "ln(C[t+h]/C[t])" + (" / (max(sigma_t, eps) * sqrt(h))" if p["normalize"] else "")}
        out = ss.with_targets(hs, y.astype(np.float32), ok, raw, sigma, tt, cfg)
        dropped = 0
        if p["require_all_horizons"] and out.n:
            keep = np.nonzero(ok.all(axis=1))[0]
            dropped = out.n - len(keep)
            out = out.subset(keep)
        stats = {"samples_in": ss.n, "samples_out": out.n, "dropped_missing_target": dropped, "horizons": hs,
                 "valid_per_horizon": ok.sum(axis=0).tolist()}
        return {"samples": out, "count": out.n, "stats": stats}


def _when(text: str) -> int:
    import datetime as dt
    try:
        d = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        raise NodeError(f"'{text}' is not an ISO timestamp (for example 2024-03-01T00:00:00Z)") from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1e6) * 1000


def _span(ss: SampleSet) -> dict:
    r = ss.time_range()
    return {"samples": ss.n, "first_observation": iso(ss.obs_time.min()) if ss.n else None,
            "last_observation": iso(ss.obs_time.max()) if ss.n else None, "window_range": list(r) if r else None}


class ChronologicalSplit(Node):
    """Splits by time only (never at random): train before ``val`` before ``test``, cut at shared timestamps across all
    instruments. A sample belongs to the partition of its observation time (END of its last candle). Overlapping windows and
    targets make a plain cut leak, so: purge drops a training (validation) sample whose target resolves after the next
    partition begins, embargo drops the first ``embargo`` candles of observations after each cut, and strict_windows also
    drops samples whose window starts before their partition does. Cuts come from the fractions (by sample count) or from
    explicit ``val_start`` / ``test_start``. Nothing is fitted here; normalization statistics must come from the train
    partition only."""
    identifier = "quanta.features.split"
    display_name = "Chronological Dataset Split"
    category = CAT
    inputs = {"samples": Input(SAMPLES)}
    outputs = {"train": Output(SAMPLES), "val": Output(SAMPLES), "test": Output(SAMPLES), "report": Output("core.dict")}
    parameters = {"train": Parameter("float", default=0.7, minimum=0.0, maximum=1.0),
                  "val": Parameter("float", default=0.15, minimum=0.0, maximum=1.0),
                  "test": Parameter("float", default=0.15, minimum=0.0, maximum=1.0),
                  "val_start": Parameter("string", default="", description="ISO time; with test_start overrides the fractions"),
                  "test_start": Parameter("string", default=""),
                  "purge": Parameter("bool", default=True), "embargo": Parameter("int", default=0, minimum=0, description="candles"),
                  "strict_windows": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        p = self.parameters
        ss: SampleSet = inputs["samples"]
        if p["purge"] and ss.n and ss.y is None:
            raise NodeError("purge needs targets (it compares target resolution time with the next partition's start); "
                            "add a Prediction Target Builder or set purge = false")
        obs = ss.obs_time
        if p["val_start"].strip() and p["test_start"].strip():
            b1, b2 = _when(p["val_start"]), _when(p["test_start"])
            if b1 > b2:
                raise NodeError("val_start must not be after test_start")
        else:
            if p["val_start"].strip() or p["test_start"].strip():
                raise NodeError("set both val_start and test_start, or neither")
            tot = p["train"] + p["val"] + p["test"]
            if tot <= 0:
                raise NodeError("the fractions sum to zero")
            srt = np.sort(obs)
            cut = lambda f: int(srt[min(int(ss.n * f / tot), ss.n - 1)]) if ss.n and int(ss.n * f / tot) < ss.n else \
                (int(srt[-1]) + 1 if ss.n else 0)  # noqa: E731
            b1, b2 = cut(p["train"]), cut(p["train"] + p["val"])
        part = np.where(obs < b1, 0, np.where(obs < b2, 1, 2))
        bound = np.array([0, b1, b2], np.int64)[part]
        nxt = np.array([b1, b2, np.iinfo(np.int64).max], np.int64)[part]
        iv = ss.interval_ns or 0
        emb = (part >= 1) & (obs < bound + p["embargo"] * iv)
        strict = (part >= 1) & (ss.window_start < bound) if p["strict_windows"] else np.zeros(ss.n, bool)
        purged = np.zeros(ss.n, bool)
        if p["purge"] and ss.y is not None and ss.n:
            last = np.where(ss.y_valid, ss.target_time, 0).max(axis=1)
            purged = (part <= 1) & (last > nxt)
        gone = emb | strict | purged
        outs, rep = {}, {"boundaries": {"val_start": iso(b1), "test_start": iso(b2)}, "purge": p["purge"], "embargo_candles": p["embargo"],
                         "strict_windows": p["strict_windows"], "samples_in": ss.n}
        for k, name in enumerate(("train", "val", "test")):
            m = part == k
            sub = ss.subset(np.nonzero(m & ~gone)[0], name)
            outs[name] = sub
            rep[name] = {**_span(sub), "purged": int((m & purged).sum()), "embargoed": int((m & emb & ~purged).sum()),
                         "straddling": int((m & strict & ~emb & ~purged).sum())}
        ctx.count("kept", sum(o.n for o in outs.values()))
        return {**outs, "report": rep}


class BatchBuilder(Node):
    """Turns a sample set into arrays: x [B, T, F] float32 (NaN where invalid, or 0 with ``fill_invalid``), y [B, H] float32 and
    the validity masks. ``batch_size`` 0 = everything at once. Batch number ``index`` (input or parameter) of an ordering that
    is chronological, or shuffled by whole samples with ``seed`` + ``epoch`` (only meaningful for training: never reorder
    inside a window)."""
    identifier = "quanta.features.batch"
    display_name = "Batch Builder"
    category = CAT
    inputs = {"samples": Input(SAMPLES), "index": Input("core.int", "batch number; overrides the parameter", optional=True)}
    outputs = {"x": Output(ARRAY, "[B, T, F] float32"), "y": Output(ARRAY, "[B, H] float32", ), "x_valid": Output(ARRAY, "bool [B, T, F]"),
               "y_valid": Output(ARRAY, "bool [B, H]"), "obs_time": Output(ARRAY, "int64 ns"), "batches": Output("core.int"),
               "shape": Output("core.list"), "features": Output("core.list"), "horizons": Output("core.list")}
    parameters = {"batch_size": Parameter("int", default=32, minimum=0), "index": Parameter("int", default=0, minimum=0),
                  "shuffle": Parameter("bool", default=False), "seed": Parameter("int", default=0), "epoch": Parameter("int", default=0, minimum=0),
                  "drop_last": Parameter("bool", default=False),
                  "fill_invalid": Parameter("bool", default=False, description="replace NaN by 0 (the masks still say which were invalid)")}

    def process(self, inputs, ctx):
        p = self.parameters
        ss: SampleSet = inputs["samples"]
        bs = p["batch_size"] or max(ss.n, 1)
        nb = ss.n // bs if p["drop_last"] else -(-ss.n // bs)
        i = int(inputs["index"]) if inputs.get("index") is not None else p["index"]
        if nb and i >= nb:
            raise NodeError(f"batch index {i} is out of range: {nb} batches of {bs} for {ss.n} samples")
        order = np.arange(ss.n)
        if p["shuffle"]:
            order = np.random.default_rng([p["seed"], p["epoch"]]).permutation(ss.n)
        sel = order[i * bs:(i + 1) * bs]
        x = ss.x(sel)
        xv = ss.x_valid(sel)
        if p["fill_invalid"]:
            x = np.where(xv, x, np.float32(0))
        out = {"x": np.ascontiguousarray(x, np.float32), "x_valid": xv, "obs_time": ss.obs_time[sel], "batches": nb,
               "shape": list(x.shape), "features": list(ss.names), "horizons": list(ss.horizons)}
        if ss.y is not None:
            out["y"] = np.where(ss.y_valid[sel], ss.y[sel], 0.0 if p["fill_invalid"] else np.nan).astype(np.float32)
            out["y_valid"] = ss.y_valid[sel]
        return out


def _boundaries(ss: SampleSet) -> dict:
    """Per-row break flags of the source: instrument change, non-increasing time, gap, session change."""
    s, inst = ss.source_ts, ss.source_inst
    gap, tz = ss.config.get("gap_ns"), ss.config.get("session_tz")
    n = len(s)
    z = np.zeros(max(n - 1, 0), bool)
    if n < 2:
        return {"instrument": z, "order": z, "gap": z, "session": z}
    d = np.diff(s)
    same = inst[1:] == inst[:-1]
    out = {"instrument": ~same, "order": same & (d <= 0), "gap": (same & (d > gap)) if gap is not None else z}
    out["session"] = (same & (E.local_parts(s, tz)["day"][1:] != E.local_parts(s, tz)["day"][:-1])) if tz else z
    return out


def _count_bad(ss: SampleSet) -> dict:
    res = {}
    for k, brk in _boundaries(ss).items():
        cs = np.concatenate([[0], np.cumsum(brk)])
        a = ss.starts
        res[k] = int(((cs[a + ss.L - 1] - cs[a]) > 0).sum()) if len(a) else 0
    return res


class SequenceValidation(Node):
    """Checks a sample set: shape, NaN inside values marked valid, windows crossing instruments / gaps / sessions,
    chronology inside windows, target resolution after observation, and (with ``train`` / ``val`` / ``test`` connected) the
    partitions: strictly chronological, no shared samples, and no training (validation) target that resolves after the next
    partition's first observation. ``fail_on_error`` raises instead of reporting."""
    identifier = "quanta.features.sequence_validation"
    display_name = "Sequence Validation"
    category = CAT
    inputs = {"samples": Input(SAMPLES, "samples to check", optional=True), "train": Input(SAMPLES, optional=True),
              "val": Input(SAMPLES, optional=True), "test": Input(SAMPLES, optional=True)}
    outputs = {"report": Output("core.dict"), "ok": Output("core.bool"), "errors": Output("core.list")}
    parameters = {"fail_on_error": Parameter("bool", default=False)}

    def process(self, inputs, ctx):
        named = {k: inputs[k] for k in ("samples", "train", "val", "test") if inputs.get(k) is not None}
        if not named:
            raise NodeError("connect a sample set")
        errors, per = [], {}
        for k, ss in named.items():
            bad = _count_bad(ss)
            nan = 0
            for a in range(0, ss.n, CHUNK):
                sel = np.arange(a, min(ss.n, a + CHUNK))
                x, v = ss.x(sel), ss.x_valid(sel)
                nan += int((~np.isfinite(x) & v).sum())
            tgt = 0
            if ss.y is not None and ss.n:
                tgt = int((ss.y_valid & (ss.target_time <= ss.obs_time[:, None])).sum())
                nan += int((ss.y_valid & ~np.isfinite(ss.y)).sum())
            per[k] = {"shape": list(ss.shape), "crossing_instrument": bad["instrument"], "non_chronological": bad["order"],
                      "crossing_gap": bad["gap"], "crossing_session": bad["session"], "non_finite_valid": nan,
                      "target_not_after_observation": tgt, "span": _span(ss)}
            for what, n in (("windows crossing an instrument", bad["instrument"]), ("non-chronological windows", bad["order"]),
                            ("windows crossing a gap", bad["gap"]), ("windows crossing a session", bad["session"]),
                            ("non-finite values marked valid", nan), ("targets resolved at or before observation", tgt)):
                if n:
                    errors.append(f"{k}: {n} {what}")
        parts = [(k, named[k]) for k in ("train", "val", "test") if k in named and named[k].n]
        for (ka, a), (kb, b) in zip(parts, parts[1:]):
            if a.obs_time.max() >= b.obs_time.min():
                errors.append(f"{ka} observations reach {iso(a.obs_time.max())}, not before {kb} starting {iso(b.obs_time.min())}")
            if a.y is not None:
                last = np.where(a.y_valid, a.target_time, 0).max(axis=1)
                n = int((last > b.obs_time.min()).sum())
                if n:
                    errors.append(f"{ka}: {n} targets resolve after the first {kb} observation (leakage; purge)")
        for i, (ka, a) in enumerate(parts):
            for kb, b in parts[i + 1:]:
                ident = np.intersect1d(a.rows * len(a.keys) + a.inst, b.rows * len(b.keys) + b.inst).size
                if ident:
                    errors.append(f"{ka} and {kb} share {ident} samples")
        report = {"partitions": per, "errors": errors, "ok": not errors}
        if errors and self.parameters["fail_on_error"]:
            raise NodeError("sequence validation failed: " + "; ".join(errors[:5]))
        return {"report": report, "ok": not errors, "errors": errors}


class SequencePreview(Node):
    """Shows a sample set: shape, features, horizons, counts, ranges and the first samples (observation time, instrument,
    target time and targets per horizon). Statistics per feature over the valid values of the first ``sample_limit``
    samples."""
    identifier = "quanta.features.sequence_preview"
    display_name = "Sequence Preview"
    category = CAT
    inputs = {"samples": Input(SAMPLES)}
    outputs = {"text": Output("core.string"), "table": Output("quanta.parquet.table"), "summary": Output("core.dict")}
    parameters = {"rows": Parameter("int", default=8, minimum=1, maximum=200),
                  "sample_limit": Parameter("int", default=2000, minimum=1)}

    def process(self, inputs, ctx):
        p = self.parameters
        ss: SampleSet = inputs["samples"]
        m = min(ss.n, p["rows"])
        cols = {"index": pa.array(np.arange(m), pa.int64()),
                "observed_at": pa.array(ss.obs_time[:m], pa.timestamp("ns", "UTC")),
                "window_start": pa.array(ss.window_start[:m], pa.timestamp("ns", "UTC")),
                "key": pa.array([ss.keys[int(i)] for i in ss.inst[:m]], pa.string())}
        for j, h in enumerate(ss.horizons):
            if ss.y is not None:
                cols[f"y_h{h}"] = pa.array(ss.y[:m, j], pa.float32(), mask=~ss.y_valid[:m, j])
                cols[f"resolved_h{h}"] = pa.array(ss.target_time[:m, j], pa.timestamp("ns", "UTC"), mask=~ss.y_valid[:m, j])
        table = pa.table(cols)
        k = min(ss.n, p["sample_limit"])
        feat = {}
        if k:
            x, v = ss.x(np.arange(k)), ss.x_valid(np.arange(k))
            for i, nm in enumerate(ss.names):
                a = x[:, :, i][v[:, :, i]]
                feat[nm] = {"mean": float(a.mean()) if a.size else None, "std": float(a.std()) if a.size else None,
                            "invalid": int((~v[:, :, i]).sum())}
        tr = ss.time_range()
        summary = {"samples": ss.n, "shape": list(ss.shape), "features": list(ss.names), "horizons": list(ss.horizons),
                   "instruments": [ss.keys[int(i)] for i in np.unique(ss.inst)], "range": list(tr) if tr else None,
                   "partition": ss.partition, "targets_valid": ss.y_valid.sum(axis=0).tolist() if ss.y is not None else None,
                   "feature_stats_first_samples": feat}
        lines = [f"samples {ss.n:,}  x shape {list(ss.shape)} [samples, time, features]",
                 f"features: {', '.join(ss.names)}", f"horizons (candles): {list(ss.horizons)}",
                 f"range: {tr[0]} .. {tr[1]}" if tr else "range: (empty)"]
        for r in table.to_pylist():
            lines.append(", ".join(f"{a}={b:.5g}" if isinstance(b, float) else f"{a}={b}" for a, b in r.items()))
        text = "\n".join(lines)
        ctx.show("text", {"text": text})
        return {"text": text, "table": table, "summary": summary}


NODES = [HistoricalSequenceBuilder, RollingSequenceBuilder, PredictionTargetBuilder, ChronologicalSplit, BatchBuilder,
         SequenceValidation, SequencePreview]
