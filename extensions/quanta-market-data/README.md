# quanta-market-data

Candle types and the nodes around them: adapting a source's schema, validating, sorting, filtering, aggregating,
finding gaps and duplicates, reading Parquet, CSV and Hugging Face datasets, and replaying candles as a stream.
It contains no strategy, no model and no broker. The core knows nothing about candles; this extension registers its
own types.

- Extension id `quanta.marketdata`, category **Market / Data**, version 0.1.0.
- Requires `quanta.parquet` (the table type). Python: `pyarrow>=14`, `numpy>=1.24`, `huggingface_hub>=0.24`
  (the last is imported only when a Hugging Face node runs).
- Capabilities: `filesystem` (local sources), `network` (Hugging Face nodes only).

## Types

| Type id | Python value | Meaning |
|---|---|---|
| `quanta.marketdata.candle` | `Candle` (frozen dataclass) | one candle; the same object from a file, a replay or a live feed |
| `quanta.marketdata.candles` | `pyarrow.Table` | columnar batch: no per-row Python objects, passed by reference (no copy) |
| `quanta.marketdata.series` | `CandleSeries` | one instrument's batch, time ordered, with key and interval |

Candle fields: `timestamp` (UTC), `symbol`, `open`, `high`, `low`, `close`, `volume` (float64), and optional `interval`,
`exchange`, `currency`, `provider`, `trade_count`, `adjustment`, `instrument_id`, `session`, `complete`.
A batch has exactly these column names; the optional ones exist only when the data has them.

### Timestamp semantics (decision)

`timestamp` is the **start** of the candle's interval, in UTC, with a half-open interval `[start, start + interval)`.
A candle is known only at `start + interval`; a consumer reading it earlier would see the future. Sources that stamp
the END of the interval must be adapted with `timestamp_refers_to = end` (and an interval): the adapter shifts the
timestamps back by one interval and records that assumption in its `info`. Nothing is guessed silently, and the
semantics is stored in the table's schema metadata (`quanta.marketdata.timestamp_refers_to`).

### Instruments

A symbol is a label, not an identifier: tickers are reused, renamed and listed on several exchanges. The instrument key is
`instrument_id` when present, else `symbol`. Every per-instrument operation (sort, gaps, aggregation, later the feature
state) uses that key. If your data has a stable identifier, map it to `instrument_id`.

## Nodes

| Node | Purpose |
|---|---|
| Candle Constructor / Unpack | build a `Candle` (strict checks optional); fields plus an `ohlc` dict for generic plots |
| Candle Batch Constructor / Unpack | columns to batch and back; unpack is zero-copy (`copied` tells when it was not) |
| Schema Adapter | map any table to the canonical batch: aliases by name, explicit `mapping`, epoch units, naive time zones, END to START shift, constant symbol |
| Candle Validator | all data quality checks (below); `report`, `drop` or `error` |
| Candle Sort | by instrument then time (or time then instrument) |
| Symbol Filter, Date Range Filter | exact filters; date range is half-open on the interval start |
| Interval Aggregator | 1m to 5m etc. per instrument; incomplete buckets are marked, dropped or an error |
| Candle Statistics | counts, ranges, per instrument table |
| Missing Candle Detector | gaps per instrument, classified `missing`, `closure` or `misaligned`, with a calendar (`none`, `weekdays`, `session`) |
| Duplicate Detector | `report`, `keep_first`, `keep_last`, `drop_all` |
| Candle Series / Series Unpack / Preview | one instrument as a series; text preview |
| Candle Parquet Source, Candle CSV Source | local files with column mapping, symbol and date filters, row and memory limits |
| Hugging Face Dataset Inspect, Hugging Face Candle Source | see below |
| Historical Market Replay | reads a local file and emits `Candle` values in time order with virtual time (speed 0 = as fast as possible) |
| Candle Batch Player | plays a batch (for example after validation) one candle per `next` event, e.g. a clock tick |
| Candle Stream | guard for any candle source, live or historical: rejects duplicate, older and incomplete candles per instrument (with a reason event) and outputs a rolling window batch |

Historical and live sources share the `candle` type. Whatever produces `Candle` values can feed Candle Stream and the
same downstream graph; the extension has no provider-specific live API.

## Data quality checks

Errors: `missing_values` (null, NaN, infinite, missing symbol), `invalid_timestamp`, `duplicates`, `out_of_order`,
`negative_volume`, `nonpositive_price`, `high_low` (high < low), `range` (open or close outside [low, high]).
Warning: `unexpected_interval`. Zero volume is valid. Gaps are **not** a validator check: a missing candle may be a
market closure, so the Missing Candle Detector classifies them against a calendar you give it.

The validator never drops rows unless `on_invalid = drop`, and flagged rows with reasons are always on `rejected`.
No node forward-fills, interpolates or invents a candle. Every transformation is an explicit node and leaves the source
table unchanged.

## Hugging Face datasets

`Hugging Face Dataset Inspect` (no data download): pinned commit SHA, license, gating, Parquet files with sizes,
configs and splits detected from the file layout, and the column names and types from the footer of the first selected
Parquet file (a range request of a few kilobytes).

`Hugging Face Candle Source`:
- `repo`, `config`, `split`, `revision` (branch, tag or commit; resolved to a SHA, which is read from and reported as `sha`);
- `token`: a secret parameter; empty means anonymous. Required for private and gated datasets. Never stored in the workflow file;
- `mode = stream`: range reads of the needed columns and row groups, nothing stored. `mode = download`: the selected files only,
  into `cache_dir` (empty = the Hub's default cache);
- `mapping`, symbol and date filters (pushed down to row groups when the column types allow), `max_rows`, `max_mb`, progress and cancellation;
- hard limits `max_files` (8) and `max_download_mb` (512): a selection above them fails with its size instead of downloading;
- no dataset is hard-coded. Datasets stored without Parquet files are refused with an explanation; nothing is converted silently.

### Verified and not verified

Verified by automated tests: everything above with a fake Hub client (no network). Not verified: the real Hub client
against live datasets with a token. On the day of writing, `paperswithbacktest/Stocks-1Min-Price` is gated (manual approval,
license "other"), and `mito0o852/OHLCV-1m` returned an authentication error (private, renamed or gated), so **their real
schemas were not inspected** and are not claimed here. Point Inspect at a dataset you can access to see its actual schema,
then set `mapping` accordingly. Check a dataset's license before using it.

## Limits and caveats

- Prices are used as given. **Corporate actions** (splits, dividends, spin-offs), **delistings**, **symbol changes** and
  **survivorship bias** are properties of the dataset. Unadjusted series contain jumps at splits; adjusted series use
  information only known later. The `adjustment` column records what a source says; this extension does not adjust anything.
  Datasets that only hold currently listed symbols overstate past performance of anything built on them.
- Market sessions, holidays and early closes are not built in; the `session` calendar takes an explicit open and close time
  and the `closed_dates` list.
- A table is held in memory. `max_rows` and `max_mb` bound a read; larger histories should be read per symbol or per date range.
