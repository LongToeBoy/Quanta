# quanta-parquet

Apache Parquet and Arrow tables for Quanta (category **Data / Parquet**). Requires `pyarrow` (installed with `pip install pyarrow`; declared in `quanta.toml`). No other extension is needed.

## Types

| Id | Value | Notes |
|---|---|---|
| `quanta.parquet.table` | `pyarrow.Table` | metadata: rows, columns, schema, bytes; preview: first rows |
| `quanta.parquet.batch` | `pyarrow.RecordBatch` | connects to any Table input (a batch is a one-chunk table) |
| `quanta.parquet.schema` | `pyarrow.Schema` | metadata: field names, types, nullability, key-value metadata |

All three serialize to Arrow IPC streams (used by recordings and the HTTP API).

## Nodes

Info, Reader, Dataset Reader, Batch Reader, Writer; Column Select, Rename, Filter, Slice, Sort, Concatenate, Schema, Preview; Table to NumPy, NumPy to Table, Table to Records, Records to Table.

## Reading

* **Filters** (`filter` parameter) use a small expression language compiled to Arrow dataset expressions (never `eval`): `== != < <= > >= in, not in, between a and b, is null, is not null, and, or, not`, backtick-quoted column names, ISO timestamp literals cast to the column type. `symbol in ['AAPL','MSFT'] and timestamp >= '2024-01-02T09:30:00'`.
* Filters skip whole partition folders and row groups whose min/max statistics cannot match; only the file footers are read for that.
* **Larger than RAM**: the Batch Reader reads one row group at a time; memory stays near one row group plus one batch. Reader and Dataset Reader load everything into memory and refuse above `max_mb` (default 4096) with a message naming the alternatives.
* **Partitioning**: `hive` (`symbol=AAPL/year=2024/...`) or `directory` (folder levels named by `partition_columns`). Partition values become columns. Caveat: when a filter mixes partition columns and ordinary columns, folders are pruned but row-group statistics planning falls back to "all row groups of the surviving files" (results stay correct).
* **Batch Reader** modes: `events` (one batch per `next` event; `autostart` publishes the first; wire `published` to `next` to run to the end) and `free` (continuous, with back-pressure). Events `restart`, `stop`; outputs `progress`, `rows_read`, `total_rows`; events `end` and `error`.

## Copies

Zero-copy: reading into Arrow (memory-mapped buffers are not used; decoded buffers are owned by Arrow), Select, Rename, Slice, Concatenate (chunks are referenced), Table to NumPy for one null-free, single-chunk numeric column (`copied = false`), Batch to Table.
Copies: Filter and Sort (new buffers), Table to NumPy when columns are multiple, chunked, nullable (nulls become NaN) or of different types; Batch Reader rebatching when a batch spans two source batches (at most `batch_size` rows); NumPy to Table copies only if the array is not contiguous.

## Writing

`file` mode writes to a temporary file and renames it (atomic); `incremental` appends tables until the `finish` event (or teardown); `dataset` writes Hive-partitioned folders. Compression codec, level, row-group size and key-value metadata are parameters.

## Limits

Nested types are preserved but the preview shows them as text. Timestamps keep their unit and time zone. The extension never modifies source files.
