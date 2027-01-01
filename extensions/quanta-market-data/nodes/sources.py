"""Candle sources: local Parquet, local CSV and Hugging Face datasets. Every source returns the same canonical
candle batch; nothing is downloaded or read beyond what the parameters select, and the source data is never modified."""
from __future__ import annotations

import os
from pathlib import Path

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from quanta.sdk import Node, NodeError, Output, Parameter, Input

from . import hub
from .adapt import adapt_table, detect_mapping
from .core import CAT
from .model import CANDLES, OPTIONAL, REQUIRED, batch_meta, stamp
from .scan import MB, mapping_of, post_filter, scan_dataset, source_params, utc_now_iso


def local_path(value, ctx) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise NodeError("path is empty")
    text = value.strip()
    if "://" in text and not text.lower().startswith("file://"):
        raise NodeError("only local paths are supported here; use the Hugging Face source for Hub datasets")
    p = Path(os.path.expanduser(text[7:] if text.lower().startswith("file://") else text))
    if not p.is_absolute():
        base = ((getattr(ctx, "settings", None) or {}).get("files") or {}).get("base_directory")
        p = (Path(os.path.expanduser(base)).resolve() if base else Path.cwd()) / p
    return p


def _progress(ctx):
    def cb(d):
        ctx.progress(d["files_done"] / max(1, d["files"]), f"{d['rows_read']:,} rows")
    return cb


OUT = {"candles": Output(CANDLES), "info": Output("core.dict", "provenance, mapping, assumptions, counts"),
       "rows": Output("core.int")}


class ParquetCandleSource(Node):
    """Reads candles from a local Parquet file, a directory of files or a Hive-partitioned dataset.
    Only the needed columns and the row groups the symbol and date filters can match are read.
    Timestamps are read as the START of the interval unless ``timestamp_refers_to = end``, and are
    never guessed silently: the assumptions taken are listed in ``info``."""
    identifier = "quanta.marketdata.parquet_source"
    display_name = "Candle Parquet Source"
    category = CAT
    outputs = OUT
    parameters = {"path": Parameter("string", default="", description="file, directory or glob-free dataset root"),
                  **source_params()}

    def process(self, inputs, ctx):
        p = self.parameters
        path = local_path(p["path"], ctx)
        if not path.exists():
            raise NodeError(f"path does not exist: {path}")
        try:
            dataset = ds.dataset(str(path), format="parquet", partitioning="hive")
        except (pa.ArrowInvalid, OSError) as e:
            raise NodeError(f"cannot open '{path}' as Parquet: {e}") from None
        table, info = scan_dataset(dataset, p, ctx, progress=_progress(ctx))
        info.update(source="parquet", path=str(path), read_at=utc_now_iso())
        return {"candles": table, "info": info, "rows": table.num_rows}


class CsvCandleSource(Node):
    """Reads candles from a local CSV file (header required). The whole file is parsed in blocks and
    adapted like any other source; ``max_rows`` and ``max_mb`` bound what is kept."""
    identifier = "quanta.marketdata.csv_source"
    display_name = "Candle CSV Source"
    category = CAT
    outputs = OUT
    parameters = {"path": Parameter("file", default=""),
                  "delimiter": Parameter("string", default=","),
                  **source_params()}

    def process(self, inputs, ctx):
        p = self.parameters
        path = local_path(p["path"], ctx)
        if not path.is_file():
            raise NodeError(f"file does not exist: {path}")
        delim = p["delimiter"] or ","
        try:
            reader = pacsv.open_csv(str(path), parse_options=pacsv.ParseOptions(delimiter=delim),
                                    convert_options=pacsv.ConvertOptions(strings_can_be_null=True),
                                    read_options=pacsv.ReadOptions(block_size=4 * MB))
        except (pa.ArrowInvalid, OSError) as e:
            raise NodeError(f"cannot read CSV '{path}': {e}") from None
        batches, rows, size, truncated = [], 0, 0, False
        for b in reader:
            if ctx.cancelled:
                raise NodeError("cancelled")
            batches.append(b)
            rows += b.num_rows
            size += b.nbytes
            if size > p["max_mb"] * MB:
                raise NodeError(f"more than max_mb={p['max_mb']:g} MB read after {rows:,} rows; raise max_mb or split the file")
            if rows >= p["max_rows"]:
                truncated = True
                break
        raw = pa.Table.from_batches(batches, schema=reader.schema) if batches else reader.schema.empty_table()
        if rows > p["max_rows"]:
            raw = raw.slice(0, p["max_rows"])
        found = {**detect_mapping(raw.schema.names), **{k: v for k, v in mapping_of(p).items() if v}}
        miss = [c for c in REQUIRED if c not in found and not (c == "symbol" and p["symbol"])]
        if miss:
            raise NodeError(f"cannot find source columns for {miss}; the file has {raw.schema.names}; set mapping")
        out, info = adapt_table(raw, mapping=found, timestamp_unit=p["timestamp_unit"], naive_timezone=p["naive_timezone"],
                                refers_to=p["timestamp_refers_to"], interval=p["interval"], symbol=p["symbol"],
                                constants={k: p[k] for k in OPTIONAL if k in p and p[k] not in ("", None)})
        kept = post_filter(out, p)
        info.update(source="csv", path=str(path), rows_read=raw.num_rows, rows_kept=kept.num_rows, truncated=truncated,
                    max_rows=p["max_rows"], read_at=utc_now_iso())
        ctx.count("rows", kept.num_rows)
        return {"candles": kept, "info": info, "rows": kept.num_rows}


# ------------------------------------------------------------------ Hugging Face
def _token(p) -> str | None:
    t = p.get("token")
    return t.strip() if isinstance(t, str) and t.strip() else None


HF_COMMON = {
    "repo": Parameter("string", default="", description="dataset repository id, for example 'owner/name'"),
    "revision": Parameter("string", default="main", description="branch, tag or commit; resolved to a commit SHA and reported"),
    "token": Parameter("secret", default="", description="Hub access token (needed for private and gated datasets); "
                                                       "empty = anonymous"),
}


def _info(repo: str, revision: str, token):
    if not repo.strip():
        raise NodeError("repo is empty: set the dataset repository id")
    return hub.client().info(repo.strip(), (revision or "main").strip(), token)


class HubDatasetInspect(Node):
    """Describes a Hugging Face dataset WITHOUT downloading data: the pinned commit SHA, license, gating, the Parquet
    files with their sizes, the configs and splits found in the file layout, and (``read_schema``) the column names and
    types from the footer of the first selected Parquet file (a few kilobytes read by range request)."""
    identifier = "quanta.marketdata.hf_inspect"
    display_name = "Hugging Face Dataset Inspect"
    category = CAT
    outputs = {"info": Output("core.dict"), "sha": Output("core.string"), "files": Output("core.list"),
               "configs": Output("core.list"), "splits": Output("core.list"), "schema": Output("core.dict", "column -> type"),
               "mapping": Output("core.dict", "candle field -> source column suggested by name")}
    parameters = {**HF_COMMON,
                  "config": Parameter("string", default=""), "split": Parameter("string", default=""),
                  "path_glob": Parameter("string", default="", description="restrict the files, for example 'data/*.parquet'"),
                  "read_schema": Parameter("bool", default=True, description="read the Parquet footer of the first selected file")}

    def process(self, inputs, ctx):
        p = self.parameters
        tok = _token(p)
        info = _info(p["repo"], p["revision"], tok)
        layout = hub.detect_layout(info.files)
        pqf = hub.parquet_files(info.files)
        schema, mapping, err = {}, {}, None
        if p["read_schema"] and pqf:
            sel = hub.select_files(info.files, p["config"], p["split"], p["path_glob"])
            fs, prefix = hub.client().filesystem(p["repo"].strip(), info.sha, tok)
            try:
                s = pq.read_schema(prefix + sel[0][0], filesystem=fs)
                schema = {f.name: str(f.type) for f in s}
                mapping = detect_mapping(s.names)
            except Exception as e:  # network or access errors are reported, not hidden
                err = f"{type(e).__name__}: {e}"
        out = {"repo": info.repo, "sha": info.sha, "revision": p["revision"], "private": info.private, "gated": info.gated,
               "license": info.license, "parquet_files": len(pqf), "parquet_bytes": sum(s or 0 for _, s in pqf),
               "configs": layout["configs"], "splits": layout["splits"], "schema_error": err,
               "downloaded": False}
        return {"info": out, "sha": info.sha, "files": [{"path": f, "size": s} for f, s in pqf],
                "configs": layout["configs"], "splits": layout["splits"], "schema": schema, "mapping": mapping}


class HubCandleSource(Node):
    """Reads candles from a Hugging Face dataset stored as Parquet. The revision is pinned to a commit SHA first and the
    SHA is reported in ``info``. ``stream`` reads only the needed columns and row groups by range request, so nothing is
    stored; ``download`` fetches just the selected files into ``cache_dir`` (a cache you choose). Neither mode fetches a
    whole dataset unless its files are within ``max_files`` and ``max_download_mb``: larger selections fail with the size,
    and you narrow them with config, split, ``path_glob``, symbols and dates."""
    identifier = "quanta.marketdata.hf_source"
    display_name = "Hugging Face Candle Source"
    category = CAT
    outputs = {**OUT, "sha": Output("core.string", "the commit the data came from")}
    parameters = {**HF_COMMON,
                  "config": Parameter("string", default=""), "split": Parameter("string", default=""),
                  "path_glob": Parameter("string", default=""),
                  "mode": Parameter("choice", default="stream", choices=("stream", "download")),
                  "cache_dir": Parameter("directory", default="", description="download mode: where files are cached; empty = the Hub default cache"),
                  "max_files": Parameter("int", default=8, minimum=1, description="most Parquet files one run may read"),
                  "max_download_mb": Parameter("float", default=512.0, minimum=1e-6, unit="MB",
                                               description="most file bytes one run may read or download"),
                  **source_params()}

    def process(self, inputs, ctx):
        p = self.parameters
        tok = _token(p)
        repo = p["repo"].strip()
        info = _info(repo, p["revision"], tok)
        sel = hub.select_files(info.files, p["config"], p["split"], p["path_glob"])
        if len(sel) > p["max_files"]:
            raise NodeError(f"{len(sel)} files selected, max_files is {p['max_files']}; narrow config/split/path_glob or raise max_files")
        total = sum(s or 0 for _, s in sel)
        if total > p["max_download_mb"] * MB:
            raise NodeError(f"the selected files are {total / MB:,.0f} MB, above max_download_mb={p['max_download_mb']:g}; "
                            "narrow the selection or raise the limit")
        client = hub.client()
        if p["mode"] == "download":
            cache = str(local_path(p["cache_dir"], ctx)) if p["cache_dir"].strip() else None
            paths = []
            for i, (f, _) in enumerate(sel):
                if ctx.cancelled:
                    raise NodeError("cancelled")
                paths.append(client.download(repo, info.sha, f, cache, tok))
                ctx.progress((i + 1) / len(sel), f"downloaded {f}")
            dataset = ds.dataset(paths, format="parquet")
        else:
            fs, prefix = client.filesystem(repo, info.sha, tok)
            dataset = ds.dataset([prefix + f for f, _ in sel], filesystem=fs, format="parquet")
        table, meta = scan_dataset(dataset, p, ctx, progress=_progress(ctx))
        meta.update(source="huggingface", repo=repo, revision=p["revision"], sha=info.sha, config=p["config"], split=p["split"],
                    mode=p["mode"], files_selected=[f for f, _ in sel], bytes_selected=total, license=info.license,
                    gated=info.gated, read_at=utc_now_iso())
        return {"candles": table, "info": meta, "rows": table.num_rows, "sha": info.sha}
