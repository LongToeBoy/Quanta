"""Parquet file information, readers and writer.

Memory model: the batch reader keeps at most one row group (plus one output batch) in memory,
so a dataset far larger than RAM can be consumed. Readers use Arrow's native scanner: columns
and predicates are pushed down (partition pruning, then row-group statistics, then row filters).
Reading decodes Parquet pages into Arrow buffers (decompression and decoding always allocate);
what is shared afterwards is the Arrow memory: slices, selections and concatenations of the
result never copy.
"""
from __future__ import annotations

import asyncio
import glob as globmod
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from quanta.sdk import EventInput, EventOutput, Input, Node, NodeError, Output, Parameter

from .expr import compile_filter
from .types import (BATCH, COLUMNS, SCHEMA, TABLE, as_table, check_columns, name_list, resolve_path)

CAT = "Data/Parquet"
COMPRESSION = ("snappy", "zstd", "gzip", "lz4", "brotli", "none")
PARTITIONING = ("hive", "directory", "none")
MB = 1024 * 1024


@contextmanager
def arrow_errors(what: str = "parquet"):
    try:
        yield
    except NodeError:
        raise
    except FileNotFoundError as e:
        raise NodeError(f"{what}: file or folder not found: {e.filename or e}") from None
    except pa.ArrowException as e:
        raise NodeError(f"{what}: {e}") from None
    except OSError as e:
        raise NodeError(f"{what}: {e}") from None


def open_dataset(path, ctx, partitioning: str = "hive", partition_columns="", *, require_exists=True) -> ds.Dataset:
    """A Parquet dataset from a file, a directory (recursively) or a glob pattern."""
    text = str(path.path if hasattr(path, "path") else path or "").strip()
    resolved = resolve_path(text, ctx)
    source: object
    if any(ch in text for ch in "*?["):
        files = sorted(x for x in globmod.glob(str(resolved), recursive=True) if os.path.isfile(x))
        if not files and require_exists:
            raise NodeError(f"no files match '{text}'")
        source = files
    else:
        if require_exists and not resolved.exists():
            raise NodeError(f"not found: {resolved}")
        source = str(resolved)
    part = None
    if partitioning == "hive":
        part = "hive"
    elif partitioning == "directory":
        names = name_list(partition_columns)
        if not names:
            raise NodeError("partitioning 'directory' needs partition_columns (the folder levels, in order)")
        part = ds.partitioning(field_names=names)
    with arrow_errors("open dataset"):
        return ds.dataset(source, format="parquet", partitioning=part)


def plan_row_groups(dataset: ds.Dataset, flt, ) -> list[tuple[object, list]]:
    """[(fragment, [row groups that may match])]: partition values and row-group statistics
    prune what the filter cannot match; only file footers are read."""
    plan = []
    for frag in dataset.get_fragments(filter=flt):
        if isinstance(frag, ds.ParquetFileFragment):
            try:
                sub = frag.subset(filter=flt) if flt is not None else frag
            except (pa.ArrowInvalid, KeyError):
                sub = frag  # the filter names a partition column: folders are already pruned above
            groups = list(sub.row_groups)
            if groups:
                plan.append((frag, groups))
        else:
            plan.append((frag, []))
    return plan


def estimate_bytes(plan, ncols: int, total_cols: int) -> int:
    raw = sum(rg.total_byte_size for _, groups in plan for rg in groups if hasattr(rg, "total_byte_size"))
    return int(raw * (ncols / max(total_cols, 1)))


def _resolve_columns(dataset: ds.Dataset, columns) -> list[str] | None:
    names = name_list(columns)
    if not names:
        return None
    check_columns(dataset.schema, names)
    return names


def _flt(dataset, text):
    with arrow_errors("filter"):
        return compile_filter(text, dataset.schema)


def read_table(dataset: ds.Dataset, columns, filter_text, limit: int, max_mb: float, use_threads: bool):
    cols = _resolve_columns(dataset, columns)
    flt = _flt(dataset, filter_text)
    with arrow_errors("read"):
        if not limit and max_mb > 0:
            plan = plan_row_groups(dataset, flt)
            est = estimate_bytes(plan, len(cols) if cols else len(dataset.schema), len(dataset.schema))
            if est > max_mb * MB:
                raise NodeError(f"the selected data is about {est / MB:,.0f} MB, above max_mb={max_mb:g}; "
                                "select columns, add a filter or limit, use Parquet Batch Reader to stream it, "
                                "or raise max_mb")
        if limit:
            table = dataset.head(limit, columns=cols, filter=flt, use_threads=use_threads)
        else:
            table = dataset.to_table(columns=cols, filter=flt, use_threads=use_threads)
    return table


def _jsonable_stats(v):
    return v


def file_info(dataset: ds.Dataset, stats_cols: list[str]) -> dict:
    rows = groups = size = files = 0
    compression: set[str] = set()
    created = set()
    kv: dict = {}
    stats: dict[str, dict] = {c: {"min": None, "max": None, "null_count": 0, "complete": True} for c in stats_cols}
    for frag in dataset.get_fragments():
        if not isinstance(frag, ds.ParquetFileFragment):
            continue
        files += 1
        md = frag.metadata
        rows += md.num_rows
        groups += md.num_row_groups
        created.add(md.created_by)
        try:
            size += os.path.getsize(frag.path)
        except OSError:
            pass
        if md.metadata:
            kv.update({k.decode(): v.decode(errors="replace") for k, v in md.metadata.items()})
        names = [md.schema.column(i).path for i in range(md.num_columns)]
        for g in range(md.num_row_groups):
            rg = md.row_group(g)
            for i in range(rg.num_columns):
                c = rg.column(i)
                compression.add(str(c.compression).lower())
                if names[i] in stats:
                    s, entry = c.statistics, stats[names[i]]
                    if s is None or not s.has_min_max:
                        entry["complete"] = False
                        continue
                    entry["min"] = s.min if entry["min"] is None else min(entry["min"], s.min)
                    entry["max"] = s.max if entry["max"] is None else max(entry["max"], s.max)
                    entry["null_count"] += s.null_count if s.has_null_count else 0
    return {"files": files, "rows": rows, "row_groups": groups, "bytes_on_disk": size,
            "columns": list(dataset.schema.names), "types": {f.name: str(f.type) for f in dataset.schema},
            "compression": sorted(compression), "created_by": sorted(created), "metadata": kv,
            "statistics": stats, "partitioning": type(dataset.partitioning).__name__ if dataset.partitioning else None}


class ParquetInfo(Node):
    """Describes a Parquet file, a folder of files or a glob pattern from the file footers
    only: no data is read. Reports files, rows, row groups, columns and types, compression, size
    on disk, the writer and key-value metadata. ``statistics`` lists columns whose minimum and
    maximum (for example the first and last timestamp) are aggregated from the row-group
    statistics, so you can inspect the coverage of a huge dataset before reading it."""
    identifier = "quanta.parquet.info"
    display_name = "Parquet File Information"
    category = CAT
    inputs = {"path": Input("core.string", "overrides the path parameter", optional=True)}
    outputs = {"info": Output("core.dict"), "schema": Output(SCHEMA), "rows": Output("core.int"),
               "columns": Output("core.list"), "statistics": Output("core.dict", "column -> min, max, null_count"),
               "metadata": Output("core.dict", "key-value metadata of the file")}
    parameters = {
        "path": Parameter("string", default="", description="file, folder or glob pattern"),
        "statistics": Parameter("string", default="", description="comma-separated columns to aggregate min and max for"),
        "partitioning": Parameter("choice", default="hive", choices=PARTITIONING),
        "partition_columns": Parameter("string", default="", description="partitioning=directory: folder level names"),
    }

    def process(self, inputs, ctx):
        p = self.parameters
        d = open_dataset(inputs.get("path") or p["path"], ctx, p["partitioning"], p["partition_columns"])
        cols = name_list(p["statistics"])
        check_columns(d.schema, cols)
        with arrow_errors("info"):
            info = file_info(d, cols)
        return {"info": info, "schema": d.schema, "rows": info["rows"], "columns": info["columns"],
                "statistics": info["statistics"], "metadata": info["metadata"]}


class ParquetReader(Node):
    """Reads one Parquet file (or a glob pattern of files) into an Arrow table. Only the
    selected ``columns`` are decoded and the ``filter`` (see the README for the syntax) is
    pushed into row-group statistics, so non-matching row groups are skipped unread. ``limit``
    stops after that many matching rows. The result must fit in memory: the estimate of the
    selected data is compared with ``max_mb`` first; use Parquet Batch Reader for larger data."""
    identifier = "quanta.parquet.read"
    display_name = "Parquet Reader"
    category = CAT
    inputs = {"path": Input("core.string", "overrides the path parameter", optional=True)}
    outputs = {"table": Output(TABLE), "rows": Output("core.int"), "columns": Output("core.list"),
               "schema": Output(SCHEMA)}
    parameters = {
        "path": Parameter("string", default="", description="file or glob pattern"),
        "columns": COLUMNS,
        "filter": Parameter("string", default="", description="e.g. close > 10 and symbol in ['AAPL', 'MSFT']"),
        "limit": Parameter("int", default=0, minimum=0, description="maximum rows; 0 = all"),
        "max_mb": Parameter("float", default=4096.0, minimum=0.0, unit="MB",
                            description="refuse to load more than this (estimate); 0 = no check"),
        "use_threads": Parameter("bool", default=True),
    }

    def process(self, inputs, ctx):
        p = self.parameters
        d = open_dataset(inputs.get("path") or p["path"], ctx, "none")
        t = read_table(d, p["columns"], p["filter"], p["limit"], p["max_mb"], p["use_threads"])
        ctx.count("rows", t.num_rows)
        return {"table": t, "rows": t.num_rows, "columns": t.schema.names, "schema": t.schema}


class ParquetDatasetReader(Node):
    """Reads a folder of Parquet files, recursively, as one Arrow table: the files may be
    partitioned in Hive style (``symbol=AAPL/year=2024/part-0.parquet``) or by plain folder
    levels (``partitioning = directory`` with ``partition_columns``). Partition values become
    columns and a filter on them skips whole folders; a filter on other columns skips row groups
    by statistics. Like Parquet Reader, the result must fit in memory (``max_mb``)."""
    identifier = "quanta.parquet.read_dataset"
    display_name = "Parquet Dataset Reader"
    category = CAT
    inputs = {"path": Input("core.string", "overrides the path parameter", optional=True)}
    outputs = {"table": Output(TABLE), "rows": Output("core.int"), "files": Output("core.int"),
               "columns": Output("core.list"), "schema": Output(SCHEMA),
               "partitions": Output("core.list", "partition column names")}
    parameters = {
        "path": Parameter("string", default="", description="folder or glob pattern"),
        "partitioning": Parameter("choice", default="hive", choices=PARTITIONING),
        "partition_columns": Parameter("string", default="", description="partitioning=directory: folder level names"),
        "columns": COLUMNS,
        "filter": Parameter("string", default=""),
        "limit": Parameter("int", default=0, minimum=0),
        "max_mb": Parameter("float", default=4096.0, minimum=0.0, unit="MB"),
        "use_threads": Parameter("bool", default=True),
    }

    def process(self, inputs, ctx):
        p = self.parameters
        d = open_dataset(inputs.get("path") or p["path"], ctx, p["partitioning"], p["partition_columns"])
        t = read_table(d, p["columns"], p["filter"], p["limit"], p["max_mb"], p["use_threads"])
        files = sum(1 for _ in d.get_fragments())
        parts = list(d.partitioning.schema.names) if d.partitioning is not None else []
        ctx.count("rows", t.num_rows)
        return {"table": t, "rows": t.num_rows, "files": files, "columns": t.schema.names,
                "schema": t.schema, "partitions": parts}


class _Rebatcher:
    """Re-chunks record batches to exactly ``size`` rows. A batch taken from inside one source
    batch is a zero-copy slice; one that spans a boundary is combined (a copy of at most
    ``size`` rows)."""

    def __init__(self, size: int):
        self.size, self.parts, self.rows = size, [], 0

    def push(self, b: pa.RecordBatch) -> list[pa.RecordBatch]:
        out = []
        if self.size <= 0:
            return [b] if b.num_rows else []
        self.parts.append(b)
        self.rows += b.num_rows
        while self.rows >= self.size:
            out.append(self._take(self.size))
        return out

    def flush(self) -> list[pa.RecordBatch]:
        return [self._take(self.rows)] if self.rows else []

    def _take(self, n: int) -> pa.RecordBatch:
        need, taken, rest = n, [], []
        for part in self.parts:
            if need <= 0:
                rest.append(part)
            elif part.num_rows <= need:
                taken.append(part)
                need -= part.num_rows
            else:
                taken.append(part.slice(0, need))
                rest.append(part.slice(need))
                need = 0
        self.parts, self.rows = rest, self.rows - n
        if len(taken) == 1:
            return taken[0]
        t = pa.Table.from_batches(taken).combine_chunks()
        return t.to_batches(max_chunksize=n)[0] if t.num_rows else pa.RecordBatch.from_pylist([], schema=t.schema)


def iter_batches(dataset, plan, cols, flt, batch_size, limit, use_threads, state):
    """Yields record batches row group by row group (bounded memory); ``state`` is updated
    with progress (row groups done, source rows scanned)."""
    schema = dataset.schema
    rb = _Rebatcher(batch_size)
    emitted = 0
    for frag, groups in plan:
        units = [[g] for g in groups] if groups else [None]
        for unit in units:
            piece = frag.subset(row_group_ids=[g.id for g in unit]) if unit else frag
            for b in piece.to_batches(schema=schema, columns=cols, filter=flt, batch_size=batch_size or 131072,
                                      use_threads=use_threads):
                for out in rb.push(b):
                    if limit and emitted + out.num_rows >= limit:
                        yield out.slice(0, limit - emitted)
                        return
                    emitted += out.num_rows
                    yield out
            if unit:
                state["groups_done"] += 1
                state["rows_scanned"] += sum(g.num_rows for g in unit)
    for out in rb.flush():
        if limit and emitted + out.num_rows >= limit:
            yield out.slice(0, limit - emitted)
            return
        emitted += out.num_rows
        yield out


class ParquetBatchReader(Node):
    """Streams a Parquet file, folder (partitioned or not) or glob pattern as record batches,
    one row group at a time, so the dataset can be far larger than memory.

    ``mode = events`` (default) publishes one batch for each activation of the ``next`` event
    (payload: a number of batches, default 1), for example wired to a downstream node's
    ``@done``; the run ends at the end of the data. ``mode = free`` publishes continuously and
    waits for consumers (backpressure). ``restart`` starts over, ``stop`` ends the stream.

    Batches have exactly ``batch_size`` rows (the last may be shorter) when ``rebatch`` is on; a
    batch that spans two source batches is combined, which copies at most ``batch_size`` rows.
    Off, batches are whatever the scanner yields, at most ``batch_size`` rows and never spanning
    a row group. ``progress`` is the fraction of the selected row groups scanned; ``total_rows``
    counts source rows in those row groups (before the row filter). ``end`` fires once with
    the totals; ``error`` fires with the message before the node fails.

    Virtual time: in deterministic mode each batch is one step of ``interval`` virtual seconds."""
    identifier = "quanta.parquet.read_batches"
    display_name = "Parquet Batch Reader"
    category = CAT
    time_domain = "virtual"
    run_in_thread = False
    outputs = {"batch": Output(BATCH), "rows": Output("core.int", "rows in this batch"),
               "rows_read": Output("core.int", "rows published so far"), "batches": Output("core.int"),
               "progress": Output("core.float", "0..1 of the selected row groups"),
               "total_rows": Output("core.int")}
    event_inputs = {"next": EventInput("publish the next batch (payload: how many)"),
                    "restart": EventInput("start again from the first batch"),
                    "stop": EventInput("end the stream")}
    event_outputs = {"published": EventOutput("a batch was published (payload: sequence, rows, progress)"),
                     "end": EventOutput("payload: rows, batches"),
                     "error": EventOutput("payload: message")}
    parameters = {
        "path": Parameter("string", default="", description="file, folder or glob pattern"),
        "columns": COLUMNS,
        "filter": Parameter("string", default=""),
        "batch_size": Parameter("int", default=65536, minimum=1, maximum=50_000_000, unit="rows"),
        "rebatch": Parameter("bool", default=True, description="exact batch_size rows per batch"),
        "limit": Parameter("int", default=0, minimum=0, description="stop after this many rows; 0 = all"),
        "mode": Parameter("choice", default="events", choices=("events", "free")),
        "autostart": Parameter("bool", default=False, description="events: publish the first batch without an event"),
        "partitioning": Parameter("choice", default="hive", choices=PARTITIONING),
        "partition_columns": Parameter("string", default=""),
        "use_threads": Parameter("bool", default=True),
        "interval": Parameter("float", default=0.0, minimum=0.0, unit="s", description="virtual seconds per batch"),
    }

    def _init(self):
        self._credit = 1 if self.parameters["mode"] == "events" and self.parameters["autostart"] else 0
        self._restart, self._stop = False, False
        self._wake = asyncio.Event()

    def process(self, inputs, ctx):
        if getattr(self, "_wake", None) is None:
            self._init()
        port = ctx.event.port if ctx.event is not None else None
        payload = ctx.event.payload if ctx.event is not None else None
        if port == "next":
            n = payload.get("count", payload.get("value", 1)) if isinstance(payload, dict) else payload
            self._credit += int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0 else 1
        elif port == "restart":
            self._restart = True
            self._credit = 1 if self.parameters["mode"] == "events" and self.parameters["autostart"] else self._credit
        elif port == "stop":
            self._stop = True
        self._wake.set()
        return {}

    def _open(self, ctx, path):
        p = self.parameters
        d = open_dataset(path, ctx, p["partitioning"], p["partition_columns"])
        cols = _resolve_columns(d, p["columns"])
        flt = _flt(d, p["filter"])
        with arrow_errors("batch reader"):
            plan = plan_row_groups(d, flt)
        total = sum(rg.num_rows for _, groups in plan for rg in groups)
        state = {"groups_done": 0, "rows_scanned": 0, "groups": sum(len(g) for _, g in plan), "total_rows": total}
        it = iter_batches(d, plan, cols, flt, p["batch_size"] if p["rebatch"] else 0, p["limit"],
                          p["use_threads"], state)
        return it, state

    async def generate(self, ctx):
        if getattr(self, "_wake", None) is None:
            self._init()
        p = self.parameters
        path = p["path"]
        try:
            it, state = await asyncio.to_thread(self._open, ctx, path)
        except NodeError as e:
            await ctx.emit({}, {"error": str(e)})
            raise
        vt, rows_read, batches = 0.0, 0, 0
        ctx.count("row_groups", state["groups"])
        while not ctx.cancelled and not self._stop:
            if self._restart:
                self._restart = False
                it, state = await asyncio.to_thread(self._open, ctx, path)
                vt, rows_read, batches = 0.0, 0, 0
            if p["mode"] == "events" and self._credit <= 0:
                self._wake.clear()
                await ctx.wait_for(self._wake, None)
                continue
            try:
                b = await asyncio.to_thread(next, it, None)
            except (pa.ArrowException, OSError) as e:
                await ctx.emit({}, {"error": str(e)}, time=vt)
                raise NodeError(f"batch reader: {e}") from None
            if b is None:
                break
            if p["mode"] == "events":
                self._credit -= 1
            rows_read += b.num_rows
            batches += 1
            total = state["total_rows"]
            progress = (state["rows_scanned"] / total) if total else 1.0
            ctx.count("batches")
            ctx.count("rows", b.num_rows)
            vt += p["interval"]
            await ctx.emit({"batch": b, "rows": b.num_rows, "rows_read": rows_read, "batches": batches,
                            "progress": min(progress, 1.0), "total_rows": total},
                           {"published": {"sequence": batches, "rows": b.num_rows, "progress": progress}}, time=vt)
        if not ctx.cancelled:
            await ctx.emit({"progress": 1.0 if not self._stop else None},
                           {"end": {"rows": rows_read, "batches": batches, "stopped": self._stop}}, time=vt)


class ParquetWriter(Node):
    """Writes Arrow tables or record batches to Parquet.

    ``mode = file``: each table is written to ``path`` at once (to a temporary file that
    replaces the target when complete, so a failure never leaves a half-written file).
    ``incremental``: batches are appended to one file as they arrive (row groups of the incoming
    sizes, or ``row_group_size``), for data larger than memory; the file is finished by the
    ``finish`` event, at the end of the run or on cancel, and every batch must have the same
    schema. ``dataset``: ``path`` is a folder and each table is added as new files, split into
    Hive-style partition folders by ``partition_columns``; existing files are never replaced.
    ``existing`` decides what happens when a single target file is already there. ``metadata``
    (a JSON object) is stored as key-value metadata in the file footer."""
    identifier = "quanta.parquet.write"
    display_name = "Parquet Writer"
    category = CAT
    side_effects = True
    stateful = True
    inputs = {"table": Input(TABLE, "a table or record batch"), "path": Input("core.string", "overrides the path parameter", optional=True)}
    outputs = {"info": Output("core.dict", "path, rows, files, bytes"), "path": Output("core.string")}
    event_inputs = {"finish": EventInput("close the file (incremental mode)")}
    event_outputs = {"done": EventOutput("payload: the info dict")}
    parameters = {
        "path": Parameter("string", default="output.parquet", description="file (file, incremental) or folder (dataset)"),
        "mode": Parameter("choice", default="file", choices=("file", "incremental", "dataset")),
        "existing": Parameter("choice", default="error", choices=("error", "overwrite"), description="file modes: target exists"),
        "compression": Parameter("choice", default="zstd", choices=COMPRESSION),
        "compression_level": Parameter("int", default=0, minimum=0, maximum=22, description="0 = the codec's default"),
        "row_group_size": Parameter("int", default=1_048_576, minimum=1, unit="rows"),
        "partition_columns": Parameter("string", default="", description="dataset mode: columns to partition folders by"),
        "statistics": Parameter("bool", default=True, description="write min/max statistics (enables row-group pruning)"),
        "metadata": Parameter("json", default={}, description="key-value metadata stored in the file"),
    }

    def reset(self):
        self._writer = None
        self._tmp = self._target = None
        self._rows = 0
        self._files = 0

    def _kw(self):
        p = self.parameters
        kw = {"compression": None if p["compression"] == "none" else p["compression"],
              "write_statistics": p["statistics"]}
        if p["compression_level"] and p["compression"] in ("zstd", "gzip", "brotli"):
            kw["compression_level"] = p["compression_level"]
        return kw

    def _meta(self, table):
        md = self.parameters["metadata"]
        if not md:
            return table
        if not isinstance(md, dict):
            raise NodeError("metadata must be a JSON object")
        merged = {**(table.schema.metadata or {}), **{str(k).encode(): str(v).encode() for k, v in md.items()}}
        return table.replace_schema_metadata(merged)

    def _path(self, inputs, ctx) -> Path:
        return resolve_path(inputs.get("path") or self.parameters["path"], ctx)

    def _info(self):
        size = 0
        try:
            size = os.path.getsize(self._target) if self._target and os.path.isfile(self._target) else 0
        except OSError:
            pass
        return {"path": str(self._target), "rows": self._rows, "files": self._files, "bytes": size}

    def _close(self, ctx):
        if self._writer is None:
            return None
        w, tmp, target = self._writer, self._tmp, self._target
        self._writer = None
        try:
            w.close()
            os.replace(tmp, target)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return self._info()

    def process(self, inputs, ctx):
        p = self.parameters
        if ctx.event is not None and ctx.event.port == "finish":
            info = self._close(ctx)
            if info is None:
                raise NodeError("finish: nothing was written")
            ctx.fire("done", info)
            return {"info": info, "path": info["path"]}
        table = self._meta(as_table(inputs["table"]))
        path = self._path(inputs, ctx)
        kw = self._kw()
        with arrow_errors("write"):
            if p["mode"] == "dataset":
                cols = name_list(p["partition_columns"])
                check_columns(table.schema, cols, "partition column")
                path.mkdir(parents=True, exist_ok=True)
                opts = ds.ParquetFileFormat().make_write_options(**kw)
                ds.write_dataset(table, str(path), format="parquet", file_options=opts,
                                 partitioning=ds.partitioning(table.select(cols).schema, flavor="hive") if cols else None,
                                 basename_template=f"part-{uuid.uuid4().hex[:12]}-{{i}}.parquet",
                                 existing_data_behavior="overwrite_or_ignore",
                                 max_rows_per_group=p["row_group_size"])
                self._rows += table.num_rows
                self._files = sum(1 for _ in path.rglob("*.parquet"))
                self._target = path
                ctx.count("rows", table.num_rows)
                info = {"path": str(path), "rows": self._rows, "files": self._files, "bytes": sum(
                    f.stat().st_size for f in path.rglob("*.parquet"))}
                return {"info": info, "path": str(path)}
            if p["mode"] == "file":
                if path.exists() and p["existing"] == "error":
                    raise NodeError(f"{path} exists; set existing = overwrite to replace it")
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
                try:
                    pq.write_table(table, tmp, row_group_size=p["row_group_size"], **kw)
                    os.replace(tmp, path)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                self._rows, self._files, self._target = table.num_rows, 1, path
                ctx.count("rows", table.num_rows)
                return {"info": self._info(), "path": str(path)}
            # incremental
            if self._writer is None:
                if path.exists() and p["existing"] == "error":
                    raise NodeError(f"{path} exists; set existing = overwrite to replace it")
                path.parent.mkdir(parents=True, exist_ok=True)
                self._target = path
                self._tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
                self._writer = pq.ParquetWriter(self._tmp, table.schema, **kw)
                self._files = 1
            elif not table.schema.equals(self._writer.schema, check_metadata=False):
                raise NodeError("incremental write: the table's schema differs from the first one written")
            self._writer.write_table(table, row_group_size=p["row_group_size"])
            self._rows += table.num_rows
            ctx.count("rows", table.num_rows)
        return {"info": {"path": str(self._target), "rows": self._rows, "files": 1, "bytes": 0},
                "path": str(self._target)}

    def teardown(self, ctx):
        if getattr(self, "_writer", None) is not None:
            info = self._close(ctx)
            if info:
                ctx.log(f"parquet writer closed {info['path']} ({info['rows']} rows)")

    def cancel(self):
        pass


IO_NODES = [ParquetInfo, ParquetReader, ParquetDatasetReader, ParquetBatchReader, ParquetWriter]
