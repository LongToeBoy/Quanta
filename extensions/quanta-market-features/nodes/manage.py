"""Feature management: stack, select, metadata, validation and preview."""
from __future__ import annotations

import numpy as np

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .model import CAT, FEATURES, FeatureSeries


def _names(text) -> list[str]:
    return [t.strip() for t in str(text or "").split(",") if t.strip()]


class FeatureStack(Node):
    """Joins feature series column-wise, in port order a, b, c, ... and column order within each: the feature order is
    the order you wired, always. The series must describe the same candles (same rows, timestamps and instruments); a
    duplicate feature name is an error, never silently renamed."""
    identifier = "quanta.features.stack"
    display_name = "Feature Stack"
    category = CAT
    inputs = {c: Input(FEATURES, optional=True) for c in "abcdefgh"}
    outputs = {"features": Output(FEATURES), "names": Output("core.list"), "count": Output("core.int")}

    def process(self, inputs, ctx):
        parts = [inputs[c] for c in "abcdefgh" if inputs.get(c) is not None]
        if not parts:
            raise NodeError("connect at least one feature series")
        base = parts[0]
        for i, s in enumerate(parts[1:], 2):
            if s.n != base.n or not np.array_equal(s.ts, base.ts) or s.keys != base.keys or not np.array_equal(s.inst, base.inst):
                raise NodeError(f"input {i} does not describe the same candles as input 1 ({s.n} vs {base.n} rows, or different "
                                "timestamps or instruments); compute all features from the same candle batch")
        names = [n for s in parts for n in s.names]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise NodeError(f"duplicate feature names {dup}; set the 'name' parameter of one of the features")
        out = FeatureSeries(np.concatenate([s.values for s in parts], axis=1), np.concatenate([s.valid for s in parts], axis=1), names,
                            base.ts, base.inst, base.keys, {k: v for s in parts for k, v in s.config.items()},
                            base.interval_ns, base.gap_ns, base.session_tz)
        return {"features": out, "names": names, "count": len(names)}


class FeatureSelect(Node):
    """Keeps (``names``, in the order given) or drops (``exclude``) features. Unknown names are an error."""
    identifier = "quanta.features.select"
    display_name = "Feature Select"
    category = CAT
    inputs = {"features": Input(FEATURES)}
    outputs = {"features": Output(FEATURES), "names": Output("core.list")}
    parameters = {"names": Parameter("string", default="", description="comma-separated, in the wanted order; empty = all"),
                  "exclude": Parameter("string", default="", description="comma-separated names to drop")}

    def process(self, inputs, ctx):
        s: FeatureSeries = inputs["features"]
        keep = _names(self.parameters["names"]) or list(s.names)
        drop = _names(self.parameters["exclude"])
        unknown = [n for n in drop if n not in s.names]
        if unknown:
            raise NodeError(f"exclude: no feature {unknown}; available: {list(s.names)}")
        out = s.select([n for n in keep if n not in drop])
        return {"features": out, "names": list(out.names)}


class FeatureMetadata(Node):
    """Describes a feature series: names, configuration and warm-up per feature, valid counts, first valid row and the
    segment policy. The data itself is untouched."""
    identifier = "quanta.features.metadata"
    display_name = "Feature Metadata"
    category = CAT
    inputs = {"features": Input(FEATURES)}
    outputs = {"metadata": Output("core.dict"), "names": Output("core.list"), "count": Output("core.int"),
               "config": Output("core.dict")}

    def process(self, inputs, ctx):
        s: FeatureSeries = inputs["features"]
        per = {}
        for i, n in enumerate(s.names):
            v = s.valid[:, i]
            per[n] = {"valid": int(v.sum()), "invalid": int(s.n - v.sum()), "first_valid_row": int(np.argmax(v)) if v.any() else None,
                      "warmup": s.config.get(n, {}).get("warmup")}
        md = {"rows": s.n, "features": list(s.names), "instruments": list(s.keys), "dtype": str(s.values.dtype),
              "interval_ns": s.interval_ns, "gap_ns": s.gap_ns, "session_timezone": s.session_tz, "per_feature": per,
              "rows_all_valid": int(s.row_valid().sum())}
        return {"metadata": md, "names": list(s.names), "count": s.f, "config": s.config}


class FeatureValidation(Node):
    """Checks a feature series: no infinite or NaN values where a value is marked valid, NaN where it is not, enough valid
    values per feature (``min_valid_fraction``), no constant features (warning), and optionally a bound on absolute values.
    ``on_invalid = error`` fails the node on any error; ``report`` only reports."""
    identifier = "quanta.features.validation"
    display_name = "Feature Validation"
    category = CAT
    inputs = {"features": Input(FEATURES)}
    outputs = {"report": Output("core.dict"), "ok": Output("core.bool"), "features": Output(FEATURES, "the input, unchanged")}
    parameters = {"min_valid_fraction": Parameter("float", default=0.0, minimum=0.0, maximum=1.0),
                  "max_abs": Parameter("float", default=0.0, minimum=0.0, description="largest allowed |value|; 0 = no bound"),
                  "on_invalid": Parameter("choice", default="report", choices=("report", "error"))}

    def process(self, inputs, ctx):
        s: FeatureSeries = inputs["features"]
        p = self.parameters
        errors, warnings, per = [], [], {}
        for i, n in enumerate(s.names):
            v, ok = s.values[:, i], s.valid[:, i]
            bad_valid = int((~np.isfinite(v) & ok).sum())
            stray = int((np.isfinite(v) & ~ok).sum())
            big = int((np.abs(v[ok]) > p["max_abs"]).sum()) if p["max_abs"] and ok.any() else 0
            frac = float(ok.mean()) if s.n else 0.0
            const = bool(ok.sum() > 1 and np.ptp(v[ok]) == 0)
            per[n] = {"valid_fraction": frac, "non_finite_valid": bad_valid, "values_outside_mask": stray, "above_max_abs": big,
                      "constant": const}
            if bad_valid:
                errors.append(f"{n}: {bad_valid} non-finite values marked valid")
            if stray:
                errors.append(f"{n}: {stray} finite values marked invalid")
            if big:
                errors.append(f"{n}: {big} values above max_abs")
            if frac < p["min_valid_fraction"]:
                errors.append(f"{n}: valid fraction {frac:.3f} below {p['min_valid_fraction']}")
            if const:
                warnings.append(f"{n}: constant over its valid values")
        report = {"rows": s.n, "features": list(s.names), "rows_all_valid": int(s.row_valid().sum()), "per_feature": per,
                  "errors": errors, "warnings": warnings, "ok": not errors}
        if errors and p["on_invalid"] == "error":
            raise NodeError("feature validation failed: " + "; ".join(errors[:5]))
        return {"report": report, "ok": not errors, "features": s}


class FeaturePreview(Node):
    """First rows of a feature series as text, a table (timestamp, key and one column per feature; invalid values are null)
    and per-feature statistics over the valid values."""
    identifier = "quanta.features.preview"
    display_name = "Feature Preview"
    category = CAT
    inputs = {"features": Input(FEATURES)}
    outputs = {"text": Output("core.string"), "table": Output("quanta.parquet.table"), "stats": Output("core.dict")}
    parameters = {"rows": Parameter("int", default=8, minimum=1, maximum=200), "start": Parameter("int", default=0, minimum=0)}

    def process(self, inputs, ctx):
        s: FeatureSeries = inputs["features"]
        p = self.parameters
        t = s.to_table()
        stats = {}
        for i, n in enumerate(s.names):
            v = s.values[:, i][s.valid[:, i]]
            stats[n] = {"count": int(len(v)), "mean": float(v.mean()) if len(v) else None, "std": float(v.std()) if len(v) else None,
                        "min": float(v.min()) if len(v) else None, "max": float(v.max()) if len(v) else None}
        head = t.slice(p["start"], p["rows"]).to_pylist()
        lines = [f"{s.n:,} rows x {s.f} features; showing {len(head)} from row {p['start']}"]
        for r in head:
            lines.append(", ".join(f"{k}={v:.5g}" if isinstance(v, float) else f"{k}={v}" for k, v in r.items()))
        text = "\n".join(lines)
        ctx.show("text", {"text": text})
        return {"text": text, "table": t.slice(p["start"], p["rows"]), "stats": stats}
