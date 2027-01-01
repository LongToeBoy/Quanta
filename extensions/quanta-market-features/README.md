# quanta-market-features

Causal market features and training-sequence construction on top of `quanta-market-data`. The core stays domain-agnostic: this extension
only uses the public SDK, exchanges native NumPy arrays and the `quanta.marketdata.candles` Arrow table, and declares its dependencies in
`quanta.toml` (`quanta.marketdata`, `quanta.numpy`; Python packages `numpy`, `pyarrow`).

No Guesser, Evaluator, Trader, strategy or broker logic lives here.

## Types

| Type | Content |
| --- | --- |
| `quanta.features.series` | float32 matrix `[rows, features]` aligned with the rows of the candle batch, ordered feature names, candle START timestamps (ns UTC), instrument codes, a validity mask per value (`NaN` where invalid) and every feature's configuration. |
| `quanta.features.samples` | Sample set: lazy windows `[samples, time, features]` over one feature matrix, with start offsets, observation times and optional targets per horizon (value, validity, resolution time, raw return, volatility). Windows are materialized per batch only. |

Both serialize losslessly (`.npz` + JSON metadata) so they survive checkpointing and caching.

## Nodes (category Market / Features)

Feature nodes: Simple Return, Log Return, OHLC Log Returns, Exponentially Weighted Volatility, Volatility Normalization, Relative Volume,
Log Relative Volume, Simple Moving Average, Exponential Moving Average, Rolling Variance, Rolling Standard Deviation, Moving Average
Distance, Candle Body, Candle Range, Upper Wick, Lower Wick, Cyclic Time Encoding.
Management: Feature Stack, Feature Select, Feature Metadata, Feature Validation, Feature Preview.
Sequences: Historical Sequence Builder, Rolling Sequence Builder, Prediction Target Builder, Chronological Dataset Split, Batch Builder,
Sequence Validation, Sequence Preview.

Every feature node has two inputs, of which exactly one is connected: `candles` (a batch, vectorized per instrument segment) or `candle`
(streaming, one candle at a time, independent state per instrument). The same feature definition runs on both paths, so **streaming and
batch give the same values** (covered by tests for every feature).

## Indexing, warm-up and validity

* Row `i` of a feature series belongs to candle row `i` of the batch it was computed from; its timestamp is that candle's START. A feature
  value at row `i` uses candles `<= i` of the same instrument only.
* A value is either valid or masked (`valid == False`, stored as `NaN`). There is no silent zero filling. The first *warm-up* values of every
  segment are invalid (`warmup` output; `Feature Metadata` reports it per feature):
  `lag` for returns, `window` for SMA / relative volume (which excludes the current candle), `window` for rolling variance over returns (one
  candle more than the window, since the first return needs a previous close), `min_periods` returns for volatility, 0 for candle shapes and
  cyclic time.
* Non-positive or non-finite prices make the values that depend on them invalid and also the next value, whose base they would be. A bad
  price never produces `inf`.

## Mathematics

* Simple return `C_t / C_{t-lag} - 1`; log return `ln(C_t / C_{t-lag})`.
* OHLC log returns: `ln(X_t / C_{t-1})` for X in O, H, L, C; the previous close is the common base so an overnight jump stays in the open.
* EW volatility: `sigma^2_t = (1 - a) sigma^2_{t-1} + a r_t^2`, `r_t = ln(C_t/C_{t-1})`, seeded with the first return squared, with
  `a = alpha`, `1 - 0.5^(1/halflife)` or `2/(span+1)` (precedence alpha, halflife, span). The output includes `r_t`.
* Volatility normalization: `z_t = r_t / max(sigma_{t-1}, eps)`, using the volatility **before** observing `r_t`.
* Relative volume `V_t / mean(V_{t-w..t-1})`; log form `ln((V_t + s) / (mean + s))`. Denominator floored at `eps`.
* SMA (trailing, includes the current value, never centered); EMA `a x_t + (1-a) EMA_{t-1}` seeded with the first value; rolling variance
  with `ddof` 1 (default) or 0 over a trailing window; MA distance `ln(C_t / MA_t)`.
* Candle shape: body `ln(C/O)`, range `ln(H/L)`, upper wick `ln(H / max(O,C))`, lower wick `ln(min(O,C) / L)`; `fraction` mode divides by `H - L`
  (invalid when the range is 0).
* Cyclic time: `sin` and `cos` of `2 pi * phase / period` for minute/hour of day, day of week, day of month, day of year or month, from
  the candle START in a chosen time zone.

## Causality rules

1. No feature reads a later candle; tests rewrite the future and require identical past features for every feature.
2. No centered windows; no statistic is fitted on validation or test data (no node here fits anything).
3. The candle being built is never used: features are computed from closed candles in the batch, and the stream input expects closed
   candles (the Candle Stream guard of `quanta-market-data` rejects partial ones).
4. State is independent per instrument (key = `instrument_id` else `symbol`).
5. Gaps and instrument changes are explicit: `gap_policy = continue` lets state run across a gap; `reset` restarts state and warm-up after a
   step longer than `max_gap` (default one interval); `reset_at_session` restarts at every local date change. Duplicate or out-of-order
   timestamps are an error.

## Sequences and targets

* Tensor shape is `[batch, time, features]`; `context_length` is a parameter (no default of 256; the default is 64).
* Windows never cross an instrument, a gap longer than `max_gap`, or (option) a session boundary; with `require_valid` a window containing
  any invalid value is skipped and counted (`stats.windows_skipped_invalid`).
* Observation time of a sample = END of its last candle. Target for horizon `h` (candles) = `ln(C_{t+h} / C_t)` with `t+h` the h-th next candle
  of the same segment; resolution time = END of candle `t+h`. Optional normalized target `raw / (max(sigma_t, eps) * sqrt(h))`, with `sigma_t`
  the EW volatility at `t` (it includes `r_t`, which is known when the window is complete).
* **Split** is chronological only. Cuts are timestamps shared by all instruments. *Purge* removes a train/val sample whose target resolves after
  the next partition starts; *embargo* removes the first `embargo` candles of observations after each cut; *strict windows* also removes
  windows that start before their partition. Counts of each removal are in the report. Normalization statistics must be computed from the
  training partition only.
* **Batch Builder** shuffles whole samples (never inside a window) with a seed and epoch.
* **Sequence Validation** checks instrument/gap/session crossing, chronology, NaN in valid values, targets resolving after observation and
  cross-partition leakage.

## Limitations

* Features are computed from the whole candle table in memory (float64 working columns); large inputs should be processed per symbol chunk.
* `Rolling Sequence Builder` keeps `context_length` rows per instrument in memory.
* Split fractions are by sample count, not by calendar time; pass `val_start` / `test_start` for calendar cuts.
* No corporate-action adjustment or session calendars: exchange holidays look like gaps.
