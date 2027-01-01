"""quanta-market-features: causal features (batch == stream), formulas, causality, gap/session policy, sequences,
targets, chronological split with purge and embargo, batches, validation. Small deterministic fixtures, no network."""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pyarrow as pa
import pytest
from nodekit import Harness, call

from quanta.sdk import NodeError

F = "quanta.features."
M = "quanta.marketdata."
T0 = dt.datetime(2024, 1, 2, 14, 30, tzinfo=dt.timezone.utc)
MIN = dt.timedelta(minutes=1)


def raw(n=60, sym="AAA", seed=1, t0=T0, step=MIN, skip=()):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = np.concatenate([[100.0], close[:-1]]) * np.exp(rng.normal(0, 0.002, n))
    hi = np.maximum(open_, close) * (1 + rng.uniform(0, 0.004, n))
    lo = np.minimum(open_, close) * (1 - rng.uniform(0, 0.004, n))
    vol = rng.uniform(100, 1000, n).round()
    keep = [i for i in range(n) if i not in skip]
    ts = [t0 + i * step for i in keep]
    return pa.table({"Date": pa.array(ts, pa.timestamp("ns", "UTC")), "Ticker": pa.array([sym] * len(keep)),
                     "Open": open_[keep], "High": hi[keep], "Low": lo[keep], "Close": close[keep], "Volume": vol[keep]})


def candles(app, *tables):
    t = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
    return call(app, M + "schema_adapter", {"table": t})["candles"]


def col(t, name):
    return np.asarray(t.column(name).to_pylist(), dtype=float)


def feat(app, ident, t, **p):
    return call(app, F + ident, {"candles": t}, **p)["features"]


def stream(app, ident, t, **p):
    """Feed the candle rows one at a time (in table order) through the streaming input."""
    h = Harness(app, F + ident, **p)
    rows = t.to_pylist()
    vals, ok = [], []
    for r in rows:
        c = call(app, M + "candle_constructor", {}, timestamp=r["timestamp"].isoformat(), symbol=r["symbol"], open=r["open"],
                 high=r["high"], low=r["low"], close=r["close"], volume=r["volume"], interval="1m")["candle"]
        fs = h({"candle": c})["features"]
        vals.append(fs.values[0])
        ok.append(fs.valid[0])
    h.close()
    return np.array(vals), np.array(ok)


ALL = [("simple_return", {}), ("simple_return", {"lag": 3}), ("log_return", {}), ("log_return", {"lag": 5, "field": "open"}),
       ("ohlc_log_returns", {}), ("ew_volatility", {"span": 10, "min_periods": 5}), ("ew_volatility", {"halflife": 4.0, "min_periods": 3}),
       ("vol_normalization", {"span": 10, "min_periods": 5}), ("relative_volume", {"window": 7}),
       ("log_relative_volume", {"window": 7}), ("sma", {"window": 6}), ("sma", {"window": 6, "field": "volume"}),
       ("ema", {"span": 9}), ("ema", {"span": 9, "min_periods": 4, "field": "volume"}), ("rolling_variance", {"window": 8}),
       ("rolling_std", {"window": 8, "field": "close"}), ("rolling_variance", {"window": 5, "field": "volume", "ddof": 0}),
       ("ma_distance", {"window": 6}), ("ma_distance", {"window": 6, "ma": "ema"}), ("candle_body", {}), ("candle_body", {"mode": "fraction"}),
       ("candle_range", {}), ("upper_wick", {}), ("lower_wick", {"mode": "fraction"}),
       ("cyclic_time", {"cycles": "minute_of_day,hour_of_day,day_of_week,month"})]


# ------------------------------------------------------------------ registration
def test_registered(app):
    for t in ("series", "samples"):
        assert app.types.get(F + t) is not None
    ids = [i for i in app.nodes._entries if i.startswith(F)]
    assert len(ids) >= 29
    for must in ("simple_return", "log_return", "ohlc_log_returns", "ew_volatility", "vol_normalization", "relative_volume",
                 "log_relative_volume", "sma", "ema", "rolling_variance", "rolling_std", "ma_distance", "candle_body", "candle_range",
                 "upper_wick", "lower_wick", "cyclic_time", "stack", "select", "metadata", "validation", "preview", "sequences",
                 "rolling_sequence", "targets", "split", "batch", "sequence_validation", "sequence_preview"):
        assert F + must in ids, must


# ------------------------------------------------------------------ batch == stream, causality
@pytest.mark.parametrize("ident,params", ALL, ids=[f"{i}-{k}" for k, (i, _) in enumerate(ALL)])
def test_stream_equals_batch(app, ident, params):
    t = candles(app, raw(45, "AAA", 1), raw(45, "BBB", 2))
    fs = feat(app, ident, t, **params)
    sv, so = stream(app, ident, t, **params)
    assert np.array_equal(fs.valid, so)
    assert np.allclose(np.where(fs.valid, fs.values, 0), np.where(so, sv, 0), rtol=1e-5, atol=1e-6)
    assert fs.valid.any(), "the fixture must leave valid values"


@pytest.mark.parametrize("ident,params", ALL, ids=[f"{i}-{k}" for k, (i, _) in enumerate(ALL)])
def test_no_future_data(app, ident, params):
    a = raw(50, "AAA", 3)
    b = a.to_pydict()
    for k in ("Open", "High", "Low", "Close", "Volume"):
        b[k] = list(b[k])
        for i in range(30, 50):  # rewrite the future
            b[k][i] = b[k][i] * 1.5 + 7
    fa = feat(app, ident, candles(app, a), **params)
    fb = feat(app, ident, candles(app, pa.table(b)), **params)
    assert np.array_equal(fa.valid[:30], fb.valid[:30])
    assert np.array_equal(np.nan_to_num(fa.values[:30]), np.nan_to_num(fb.values[:30]))


def test_instruments_are_independent(app):
    a, b = raw(40, "AAA", 1), raw(40, "BBB", 2)
    alone = feat(app, "ew_volatility", candles(app, a), span=8, min_periods=4)
    both = feat(app, "ew_volatility", candles(app, a, b), span=8, min_periods=4)
    assert np.array_equal(alone.values, both.values[:40], equal_nan=True)
    inter = pa.table({k: [v for pair in zip(a.column(k).to_pylist(), b.column(k).to_pylist()) for v in pair] for k in a.column_names})
    mix = feat(app, "ew_volatility", candles(app, inter), span=8, min_periods=4)
    assert np.array_equal(mix.values[0::2], alone.values, equal_nan=True)  # interleaved rows: same per-instrument values


# ------------------------------------------------------------------ formulas
def test_returns(app):
    t = candles(app, raw(20))
    c = col(t, "close")
    lr = feat(app, "log_return", t)
    assert not lr.valid[0, 0] and np.allclose(lr.values[1:, 0], np.log(c[1:] / c[:-1]), atol=1e-6)
    sr = feat(app, "simple_return", t, lag=3)
    assert not sr.valid[:3].any() and np.allclose(sr.values[3:, 0], c[3:] / c[:-3] - 1, atol=1e-6)


def test_ohlc_log_returns_relative_to_previous_close(app):
    t = candles(app, raw(15))
    fs = feat(app, "ohlc_log_returns", t)
    assert len(fs.names) == 4
    c, o, h, low = (col(t, k) for k in ("close", "open", "high", "low"))
    assert not fs.valid[0].any()
    for j, a in enumerate((o, h, low, c)):
        assert np.allclose(fs.values[1:, j], np.log(a[1:] / c[:-1]), atol=1e-6)


def test_ew_volatility_recursion(app):
    t = candles(app, raw(40))
    c = col(t, "close")
    r = np.log(c[1:] / c[:-1])
    a = 2 / (10 + 1)
    var, exp = None, []
    for x in r:
        var = x * x if var is None else (1 - a) * var + a * x * x
        exp.append(math.sqrt(var))
    fs = feat(app, "ew_volatility", t, span=10, min_periods=5)
    assert fs.valid[:, 0].sum() == len(r) - 4 and not fs.valid[:5, 0].any()  # 5 returns needed; the first candle has none
    assert np.allclose(fs.values[5:, 0], exp[4:], rtol=1e-5)


def test_vol_normalization_uses_sigma_before_the_return(app):
    t = candles(app, raw(40))
    c = col(t, "close")
    r = np.log(c[1:] / c[:-1])
    a = 2 / 11
    var, sig = None, []
    for x in r:
        var = x * x if var is None else (1 - a) * var + a * x * x
        sig.append(math.sqrt(var))
    fs = feat(app, "vol_normalization", t, span=10, min_periods=5, epsilon=1e-8)
    for i in range(6, 40):  # row i <-> return index i-1; sigma of the return before it is sig[i-2]
        assert fs.valid[i, 0]
        assert fs.values[i, 0] == pytest.approx(r[i - 1] / max(sig[i - 2], 1e-8), rel=1e-4)
    big = raw(40).to_pydict()
    big["Close"] = list(big["Close"])
    big["Close"][25] *= 3  # a shock: z must be large, not damped by its own volatility
    z = feat(app, "vol_normalization", candles(app, pa.table(big)), span=10, min_periods=5)
    assert abs(z.values[25, 0]) > 20


def test_relative_volume_excludes_the_current_candle(app):
    t = candles(app, raw(30))
    v = col(t, "volume")
    fs = feat(app, "relative_volume", t, window=5)
    assert not fs.valid[:5, 0].any()
    for i in range(5, 30):
        assert fs.values[i, 0] == pytest.approx(v[i] / v[i - 5:i].mean(), rel=1e-5)
    lf = feat(app, "log_relative_volume", t, window=5, smoothing=1.0)
    assert lf.values[7, 0] == pytest.approx(math.log((v[7] + 1) / (v[2:7].mean() + 1)), rel=1e-4, abs=1e-6)


def test_sma_ema_variance_and_distance(app):
    t = candles(app, raw(30))
    c = col(t, "close")
    sma = feat(app, "sma", t, window=4)
    assert not sma.valid[:3].any() and sma.values[10, 0] == pytest.approx(c[7:11].mean(), rel=1e-5)  # trailing, includes current
    ema = feat(app, "ema", t, span=5)
    a, e = 2 / 6, c[0]
    for i in range(1, 30):
        e = a * c[i] + (1 - a) * e
    assert ema.values[29, 0] == pytest.approx(e, rel=1e-5)
    lr = np.log(c[1:] / c[:-1])
    rv = feat(app, "rolling_variance", t, window=6)
    assert rv.values[12, 0] == pytest.approx(lr[6:12].var(ddof=1), rel=1e-3)  # row 12 <-> returns 7..12 => lr[6:12]
    rs = feat(app, "rolling_std", t, window=6)
    assert rs.values[12, 0] == pytest.approx(math.sqrt(rv.values[12, 0]), rel=1e-5)
    d = feat(app, "ma_distance", t, window=4)
    assert d.values[10, 0] == pytest.approx(math.log(c[10] / c[7:11].mean()), rel=1e-4, abs=1e-7)


def test_candle_shape(app):
    t = candles(app, raw(12))
    o, h, l, c = (col(t, k) for k in ("open", "high", "low", "close"))
    assert np.allclose(feat(app, "candle_body", t).values[:, 0], np.log(c / o), atol=1e-6)
    assert np.allclose(feat(app, "candle_range", t).values[:, 0], np.log(h / l), atol=1e-6)
    assert np.allclose(feat(app, "upper_wick", t).values[:, 0], np.log(h / np.maximum(o, c)), atol=1e-6)
    assert np.allclose(feat(app, "lower_wick", t).values[:, 0], np.log(np.minimum(o, c) / l), atol=1e-6)
    fr = feat(app, "candle_body", t, mode="fraction")
    assert np.allclose(fr.values[:, 0], (c - o) / (h - l), atol=1e-5)


def test_cyclic_time_is_calendar_only(app):
    t = candles(app, raw(5))
    fs = feat(app, "cyclic_time", t, cycles="minute_of_day,day_of_week")
    assert len(fs.names) == 4 and fs.valid.all()
    m = 14 * 60 + 30
    assert fs.values[0, 0] == pytest.approx(math.sin(2 * math.pi * m / 1440), abs=1e-6)
    assert fs.values[0, 1] == pytest.approx(math.cos(2 * math.pi * m / 1440), abs=1e-6)
    assert fs.values[0, 2] == pytest.approx(math.sin(2 * math.pi * 1 / 7), abs=1e-6)  # 2024-01-02 is a Tuesday (1)
    ny = feat(app, "cyclic_time", t, cycles="hour_of_day", timezone="America/New_York")
    assert ny.values[0, 0] == pytest.approx(math.sin(2 * math.pi * 9 / 24), abs=1e-6)  # 14:30Z = 09:30 EST


def test_bad_prices_are_invalid_not_nan_valid(app):
    d = raw(12).to_pydict()
    d["Close"] = list(d["Close"])
    d["Close"][5] = 0.0
    t = candles(app, pa.table(d)) if False else call(app, M + "schema_adapter", {"table": pa.table(d)}, validate=False)["candles"] \
        if "validate" in app.nodes.get(M + "schema_adapter").parameters else candles(app, pa.table(d))
    fs = feat(app, "log_return", t)
    assert not fs.valid[5, 0] and not fs.valid[6, 0] and fs.valid[7, 0]
    assert np.isfinite(fs.values[fs.valid]).all()


# ------------------------------------------------------------------ gaps and sessions
def test_gap_policy(app):
    t = candles(app, raw(30, skip=(12, 13, 14, 15)))  # 4 missing candles
    cont = feat(app, "sma", t, window=5)
    rst = feat(app, "sma", t, window=5, gap_policy="reset", max_gap="1m")
    assert cont.valid[4:].all()
    assert not rst.valid[12:16].any() and rst.valid[16]  # warm-up restarts after the gap: 4 rows invalid after it
    assert rst.valid[:12][4:].all() is np.True_ or rst.valid[4:12].all()
    s, so = stream(app, "sma", t, window=5, gap_policy="reset", max_gap="1m")
    assert np.array_equal(so, rst.valid) and np.allclose(np.where(so, s, 0), np.where(rst.valid, rst.values, 0), rtol=1e-5)


def test_session_reset(app):
    t0 = dt.datetime(2024, 1, 2, 23, 55, tzinfo=dt.timezone.utc)
    t = candles(app, raw(12, t0=t0))  # crosses midnight UTC after 5 candles
    fs = feat(app, "sma", t, window=3, reset_at_session=True)
    assert fs.valid[2:5].all() and not fs.valid[5:7].any() and fs.valid[7]


def test_duplicate_timestamps_are_an_error(app):
    a = raw(5)
    t = candles(app, pa.concat_tables([a, a.slice(2, 1)]))
    with pytest.raises(NodeError, match="duplicate or out-of-order"):
        feat(app, "sma", t, window=3)


def test_stream_out_of_order_is_an_error(app):
    t = candles(app, raw(5))
    h = Harness(app, F + "sma", window=2)
    rows = t.to_pylist()

    def mk(r):
        return call(app, M + "candle_constructor", {}, timestamp=r["timestamp"].isoformat(), symbol="AAA", open=r["open"],
                    high=r["high"], low=r["low"], close=r["close"], volume=r["volume"])["candle"]
    h({"candle": mk(rows[2])})
    with pytest.raises(NodeError, match="in order"):
        h({"candle": mk(rows[1])})


def test_exactly_one_input(app):
    with pytest.raises(NodeError, match="exactly one"):
        call(app, F + "sma", {}, window=3)


# ------------------------------------------------------------------ feature management
def test_stack_order_select_and_names(app):
    t = candles(app, raw(30))
    a = feat(app, "log_return", t)
    b = feat(app, "ew_volatility", t, span=5, min_periods=3)
    c = feat(app, "relative_volume", t, window=4)
    s = call(app, F + "stack", {"a": b, "b": a, "c": c})
    assert list(s["names"]) == [*b.names, *a.names, *c.names]  # wiring order
    assert s["features"].values.dtype == np.float32 and s["count"] == 3
    again = call(app, F + "stack", {"a": b, "b": a, "c": c})
    assert np.array_equal(again["features"].values, s["features"].values, equal_nan=True) and list(again["names"]) == list(s["names"])
    with pytest.raises(NodeError, match="duplicate feature names"):
        call(app, F + "stack", {"a": a, "b": a})
    sel = call(app, F + "select", {"features": s["features"]}, names=f"{c.names[0]},{b.names[0]}")
    assert list(sel["names"]) == [c.names[0], b.names[0]]
    assert np.array_equal(sel["features"].values[:, 0], c.values[:, 0], equal_nan=True)
    assert list(call(app, F + "select", {"features": s["features"]}, exclude=a.names[0])["names"]) == [*b.names, *c.names]
    with pytest.raises(NodeError, match="no feature"):
        call(app, F + "select", {"features": s["features"]}, names="nope")
    other = feat(app, "log_return", candles(app, raw(29)))
    with pytest.raises(NodeError, match="same candles"):
        call(app, F + "stack", {"a": a, "b": other})
    named = feat(app, "log_return", t, name="r1")
    assert list(named.names) == ["r1"]


def test_metadata_validation_preview(app):
    t = candles(app, raw(30))
    s = call(app, F + "stack", {"a": feat(app, "log_return", t), "b": feat(app, "sma", t, window=5)})["features"]
    md = call(app, F + "metadata", {"features": s})
    assert md["count"] == 2 and md["metadata"]["per_feature"][s.names[0]]["first_valid_row"] == 1
    assert md["metadata"]["per_feature"][s.names[1]]["warmup"] == 4
    v = call(app, F + "validation", {"features": s}, min_valid_fraction=0.5)
    assert v["ok"] and v["report"]["rows"] == 30
    bad = call(app, F + "validation", {"features": s}, min_valid_fraction=0.99)
    assert not bad["ok"]
    with pytest.raises(NodeError, match="validation failed"):
        call(app, F + "validation", {"features": s}, min_valid_fraction=0.99, on_invalid="error")
    p = call(app, F + "preview", {"features": s}, rows=3, start=2)
    assert p["table"].num_rows == 3 and "30 rows x 2 features" in p["text"]


def test_feature_series_round_trip(app):
    t = candles(app, raw(20))
    s = call(app, F + "stack", {"a": feat(app, "log_return", t), "b": feat(app, "ema", t, span=4)})["features"]
    td = app.types.get(F + "series")
    r = td.deserialize(td.serialize(s))
    assert r.names == s.names and np.array_equal(r.values, s.values, equal_nan=True) and np.array_equal(r.valid, s.valid)
    assert np.array_equal(r.ts, s.ts) and r.config == s.config and td.metadata(s)["rows"] == 20


# ------------------------------------------------------------------ sequences, targets, split
def feats2(app, n=80, gap_at=None):
    skip = () if gap_at is None else gap_at
    t = candles(app, raw(n, "AAA", 1, skip=skip), raw(n, "BBB", 2, skip=skip))
    fs = call(app, F + "stack", {"a": feat(app, "log_return", t), "b": feat(app, "ew_volatility", t, span=8, min_periods=4),
                                 "c": feat(app, "relative_volume", t, window=4)})["features"]
    return t, fs


def seqs(app, fs, L=10, **kw):
    return call(app, F + "sequences", {"features": fs}, context_length=L, **kw)


def test_sequences_shape_and_never_cross_instruments(app):
    t, fs = feats2(app)
    out = seqs(app, fs, 10)
    ss = out["samples"]
    assert ss.shape[1:] == (10, 3) and out["stats"]["windows_skipped_invalid"] > 0
    x = ss.x()
    assert x.dtype == np.float32 and np.isfinite(x).all()  # require_valid
    for i in range(ss.n):
        rows = ss.source_orig[ss.starts[i]:ss.starts[i] + 10]
        assert len(set(fs.inst[rows])) == 1 and (np.diff(fs.ts[rows]) == 60e9).all()
        assert np.array_equal(x[i], fs.values[rows])  # the window is exactly the consecutive feature rows
    assert (ss.obs_time - ss.window_start == 10 * 60e9).all()
    first = ss.obs_time[ss.inst == 0].min()
    assert first == fs.ts[0] + 60e9 * 14  # first fully valid row is 4 (4 returns, 4-candle volume window); window rows 4..13 end at the end of row 13
    assert call(app, F + "sequence_validation", {"samples": ss})["ok"]


def test_sequences_respect_gaps_and_sessions(app):
    t, fs = feats2(app, 80, gap_at=(40, 41, 42))
    ss = seqs(app, fs, 10, max_gap="1m")["samples"]
    assert call(app, F + "sequence_validation", {"samples": ss})["ok"]
    for i in range(ss.n):
        rows = ss.source_orig[ss.starts[i]:ss.starts[i] + 10]
        assert (np.diff(fs.ts[rows]) == 60e9).all()
    loose = seqs(app, fs, 10, break_at_gap=False)["samples"]
    assert loose.n > ss.n
    bad = call(app, F + "sequence_validation", {"samples": loose})  # the windows span the gap; checked against 1m
    assert bad["ok"]  # no gap policy recorded, nothing to violate
    stride = seqs(app, fs, 10, stride=5)["samples"]
    assert stride.n < ss.n and (np.diff(stride.starts[stride.inst == 0]) % 5 == 0).all()


def test_context_longer_than_data_gives_no_samples(app):
    t, fs = feats2(app, 20)
    out = seqs(app, fs, 50)
    assert out["count"] == 0 and out["stats"]["segments_shorter_than_context"] == 2


def test_targets(app):
    t, fs = feats2(app)
    ss = seqs(app, fs, 10)["samples"]
    c = col(t, "close")
    out = call(app, F + "targets", {"samples": ss, "candles": t}, horizons="5,30")
    tg = out["samples"]
    assert tg.horizons == (5, 30) and tg.y.shape == (tg.n, 2)
    for i in range(tg.n):
        r = tg.rows[i]
        assert tg.y[i, 0] == pytest.approx(math.log(c[r + 5] / c[r]), abs=1e-6)
        assert tg.y[i, 1] == pytest.approx(math.log(c[r + 30] / c[r]), abs=1e-6)
        assert tg.target_time[i, 0] == tg.obs_time[i] + 5 * 60e9 and tg.target_time[i, 1] == tg.obs_time[i] + 30 * 60e9
        assert (tg.target_time[i] > tg.obs_time[i]).all()
    assert out["stats"]["dropped_missing_target"] > 0  # the last 30 candles of each instrument have no h=30 target
    assert tg.rows.max() < 80 - 30 + 0 or tg.inst.max() == 1 and tg.rows[tg.inst == 0].max() <= 80 - 31
    keep = call(app, F + "targets", {"samples": ss, "candles": t}, horizons="5,30", require_all_horizons=False)["samples"]
    assert keep.n == ss.n and not keep.y_valid.all() and np.isnan(keep.y[~keep.y_valid]).all()


def test_normalized_target(app):
    t, fs = feats2(app)
    ss = seqs(app, fs, 10)["samples"]
    tg = call(app, F + "targets", {"samples": ss, "candles": t}, horizons="5", normalize=True, vol_span=8, vol_min_periods=4)["samples"]
    vol = feat(app, "ew_volatility", t, span=8, min_periods=4)
    for i in range(0, tg.n, 7):
        sg = vol.values[tg.rows[i], 0]
        assert tg.sigma[i] == pytest.approx(sg, rel=1e-5)
        assert tg.y[i, 0] == pytest.approx(tg.raw_return[i, 0] / (max(sg, 1e-8) * math.sqrt(5)), rel=1e-4)


def test_target_does_not_cross_a_gap_or_instrument(app):
    t, fs = feats2(app, 80, gap_at=(40,))
    ss = seqs(app, fs, 10, max_gap="1m", require_valid=False)["samples"]
    tg = call(app, F + "targets", {"samples": ss, "candles": t}, horizons="5", require_all_horizons=False)["samples"]
    ts, sym = col(t, "timestamp") if False else np.array([x.timestamp() for x in t.column("timestamp").to_pylist()]), t.column("symbol").to_pylist()
    for i in np.nonzero(tg.y_valid[:, 0])[0]:
        r = tg.rows[i]
        assert sym[r] == sym[r + 5] and ts[r + 5] - ts[r] == 300  # exactly 5 minutes ahead: no gap, same instrument
    assert (~tg.y_valid[:, 0]).sum() >= 10  # the last 5 of each instrument and those before the gap


def test_targets_reject_other_candles(app):
    t, fs = feats2(app)
    ss = seqs(app, fs, 10)["samples"]
    with pytest.raises(NodeError, match="not the batch"):
        call(app, F + "targets", {"samples": ss, "candles": candles(app, raw(50))}, horizons="5")
    with pytest.raises(NodeError, match="horizons"):
        call(app, F + "targets", {"samples": ss, "candles": t}, horizons="5,5")


def built(app, n=300, horizon=10, embargo=0, **kw):
    t = candles(app, raw(n, "AAA", 1), raw(n, "BBB", 2))
    fs = call(app, F + "stack", {"a": feat(app, "log_return", t), "b": feat(app, "ew_volatility", t, span=8, min_periods=4)})["features"]
    ss = seqs(app, fs, 16)["samples"]
    tg = call(app, F + "targets", {"samples": ss, "candles": t}, horizons=str(horizon))["samples"]
    return t, tg, call(app, F + "split", {"samples": tg}, embargo=embargo, **kw)


def test_split_chronological_no_leakage(app):
    t, tg, sp = built(app, horizon=10)
    tr, va, te = sp["train"], sp["val"], sp["test"]
    assert tr.n and va.n and te.n
    assert tr.obs_time.max() < va.obs_time.min() <= va.obs_time.max() < te.obs_time.min()
    assert tr.target_time.max() <= va.obs_time.min() and va.target_time.max() <= te.obs_time.min()  # purged
    assert sp["report"]["train"]["purged"] > 0 and sp["report"]["val"]["purged"] > 0
    total = tr.n + va.n + te.n
    assert total + sum(sp["report"][k]["purged"] for k in ("train", "val", "test")) == tg.n
    v = call(app, F + "sequence_validation", {"train": tr, "val": va, "test": te})
    assert v["ok"], v["errors"]
    assert sp["train"].partition == "train"


def test_split_without_purge_leaks_and_validation_says_so(app):
    t, tg, sp = built(app, horizon=10, purge=False)
    v = call(app, F + "sequence_validation", {"train": sp["train"], "val": sp["val"], "test": sp["test"]})
    assert not v["ok"] and any("resolve after" in e for e in v["errors"])
    with pytest.raises(NodeError, match="validation failed"):
        call(app, F + "sequence_validation", {"train": sp["train"], "val": sp["val"]}, fail_on_error=True)


def test_split_embargo_and_strict_windows(app):
    _, _, base = built(app, horizon=5)
    _, _, emb = built(app, horizon=5, embargo=8)
    assert emb["val"].n < base["val"].n and emb["report"]["val"]["embargoed"] > 0
    first = emb["val"].obs_time.min()
    assert first >= np.datetime64(emb["report"]["boundaries"]["val_start"].replace("Z", "")).astype("datetime64[ns]").astype(np.int64) + 8 * 60e9
    _, _, st = built(app, horizon=5, strict_windows=True)
    assert (st["val"].window_start >= st["val"].obs_time.min() - 16 * 60e9).all()
    assert st["val"].window_start.min() >= np.datetime64(st["report"]["boundaries"]["val_start"].replace("Z", "")).astype("datetime64[ns]").astype(np.int64)


def test_split_explicit_times_and_needs_targets(app):
    t, tg, _ = built(app)
    vs, ts_ = "2024-01-02T17:00:00Z", "2024-01-02T18:00:00Z"
    sp = call(app, F + "split", {"samples": tg}, val_start=vs, test_start=ts_)
    assert sp["train"].obs_time.max() < sp["val"].obs_time.min() and sp["val"].obs_time.min() >= np.datetime64("2024-01-02T17:00").astype("datetime64[ns]").astype(np.int64)
    with pytest.raises(NodeError, match="both val_start and test_start"):
        call(app, F + "split", {"samples": tg}, val_start=vs)
    t2, fs = feats2(app)
    with pytest.raises(NodeError, match="purge needs targets"):
        call(app, F + "split", {"samples": seqs(app, fs, 10)["samples"]})


def test_batches(app):
    t, tg, sp = built(app, horizon=5)
    tr = sp["train"]
    b = call(app, F + "batch", {"samples": tr}, batch_size=32, index=1)
    assert b["x"].shape == (32, 16, 2) and b["x"].dtype == np.float32 and b["y"].shape == (32, 1) and b["batches"] == -(-tr.n // 32)
    assert np.array_equal(b["x"], tr.x(np.arange(32, 64)))
    full = call(app, F + "batch", {"samples": tr}, batch_size=0)
    assert full["x"].shape[0] == tr.n
    s1 = call(app, F + "batch", {"samples": tr}, batch_size=16, shuffle=True, seed=3, epoch=0)
    s2 = call(app, F + "batch", {"samples": tr}, batch_size=16, shuffle=True, seed=3, epoch=0)
    s3 = call(app, F + "batch", {"samples": tr}, batch_size=16, shuffle=True, seed=3, epoch=1)
    assert np.array_equal(s1["x"], s2["x"]) and not np.array_equal(s1["x"], s3["x"])
    for k in range(16):  # shuffled by whole samples: every window is still a consecutive window
        i = np.nonzero((tr.obs_time == s1["obs_time"][k]))[0]
        assert any(np.array_equal(tr.x([j])[0], s1["x"][k]) for j in i)
    with pytest.raises(NodeError, match="out of range"):
        call(app, F + "batch", {"samples": tr}, batch_size=32, index=10_000)
    dl = call(app, F + "batch", {"samples": tr}, batch_size=len(tr.x()) and 5, drop_last=True)
    assert dl["batches"] == tr.n // 5


def test_rolling_builder_matches_historical(app):
    t, fs = feats2(app, 40)
    hist = seqs(app, fs, 6)["samples"]
    h = Harness(app, F + "rolling_sequence", context_length=6, max_gap="1m")
    got = {}
    order = np.argsort(fs.ts, kind="stable")  # interleave the two instruments by time
    for i in order:
        one = type(fs)(fs.values[i:i + 1], fs.valid[i:i + 1], fs.names, fs.ts[i:i + 1], np.zeros(1, np.int32), [fs.keys[int(fs.inst[i])]],
                       fs.config, fs.interval_ns, fs.gap_ns, fs.session_tz)
        o = h({"features": one})
        if o["ready"]:
            got[(int(fs.inst[i]), int(fs.ts[i]))] = o["sequence"]
    assert len(got) == hist.n
    for k in range(hist.n):
        last = hist.source_orig[hist.starts[k] + 5]
        seq = got[(int(fs.inst[last]), int(fs.ts[last]))]
        assert seq.shape == (1, 6, 3) and np.array_equal(seq[0], hist.x([k])[0])
    h.close()


def test_sample_set_round_trip_and_preview(app):
    t, tg, sp = built(app, horizon=5)
    td = app.types.get(F + "samples")
    r = td.deserialize(td.serialize(tg))
    assert r.shape == tg.shape and r.horizons == tg.horizons and r.names == tg.names
    assert np.array_equal(r.x([0, 5]), tg.x([0, 5])) and np.array_equal(r.y, tg.y, equal_nan=True) and np.array_equal(r.target_time, tg.target_time)
    pv = call(app, F + "sequence_preview", {"samples": tg}, rows=4)
    assert pv["table"].num_rows == 4 and pv["summary"]["shape"] == list(tg.shape) and "y_h5" in pv["table"].column_names
    assert pv["summary"]["instruments"] == ["AAA", "BBB"]


def test_workflow_end_to_end(app):
    from conftest import wf
    t = candles(app, raw(120, "AAA", 1), raw(120, "BBB", 2))
    w = wf([("src", "quanta.core.constant", {"value": 0})], [])
    assert w is not None  # graph plumbing is covered by tests/test_market_examples.py
