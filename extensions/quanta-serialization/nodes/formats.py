"""JSON, CSV and MessagePack nodes."""
from __future__ import annotations

import csv
import io
import json
import math

from quanta.sdk import Input, Node, NodeError, Output, Parameter, TypeVar

T = {"T": TypeVar(parameter="value_type",
                  description="the decoded value's type: set it, or leave auto to take it from the consumer")}
VALUE_TYPE = Parameter("type", default="", display_name="Value type",
                       description="type of the decoded value; empty = from the connected input")
MAX_TEXT = 100_000_000  # characters / bytes accepted by a decoder
DELIMS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|", "space": " "}


def _text(v, name: str = "text") -> str:
    if isinstance(v, (bytes, bytearray)):
        try:
            v = bytes(v).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise NodeError(f"'{name}' is not valid UTF-8: {exc}") from None
    if not isinstance(v, str):
        raise NodeError(f"'{name}' must be a string, got {type(v).__name__}")
    if len(v) > MAX_TEXT:
        raise NodeError(f"'{name}' is too large ({len(v)} characters)")
    return v


def _reject_constant(name: str):
    raise ValueError(f"{name} is not valid JSON")


class JsonParse(Node):
    """Parses JSON text (a string, or UTF-8 bytes) into plain values. NaN and Infinity are
    rejected unless ``allow_nan`` is set."""
    identifier = "quanta.serialization.json_parse"
    display_name = "JSON Parse"
    category = "Serialization/JSON"
    type_vars = T
    inputs = {"text": Input("core.any", "a string or UTF-8 bytes")}
    outputs = {"value": Output("$T")}
    parameters = {"allow_nan": Parameter("bool", default=False), "value_type": VALUE_TYPE}
    run_in_thread = False

    def process(self, inputs, ctx):
        s = _text(inputs["text"])
        try:
            if self.parameters["allow_nan"]:
                return {"value": json.loads(s)}
            return {"value": json.loads(s, parse_constant=_reject_constant)}
        except json.JSONDecodeError as exc:
            raise NodeError(f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
        except ValueError as exc:
            raise NodeError(str(exc)) from None


class JsonSerialize(Node):
    """Serializes a plain value to JSON text. Tuples become arrays; dict keys must be strings,
    numbers or booleans. Other objects fail, unless ``fallback`` is ``string`` (their str())."""
    identifier = "quanta.serialization.json_serialize"
    display_name = "JSON Serialize"
    category = "Serialization/JSON"
    inputs = {"value": Input("core.any")}
    outputs = {"text": Output("core.string")}
    parameters = {"indent": Parameter("int", default=0, minimum=0, maximum=8, description="0 = compact, one line"),
                  "sort_keys": Parameter("bool", default=False),
                  "ascii": Parameter("bool", default=False, description="escape non-ASCII characters"),
                  "fallback": Parameter("choice", default="error", choices=["error", "string"])}
    run_in_thread = False

    def process(self, inputs, ctx):
        p = self.parameters
        default = (lambda o: str(o)) if p["fallback"] == "string" else None
        try:
            text = json.dumps(inputs["value"], indent=p["indent"] or None, sort_keys=p["sort_keys"],
                              ensure_ascii=p["ascii"], allow_nan=False, default=default,
                              separators=None if p["indent"] else (",", ":"))
        except (TypeError, ValueError) as exc:
            raise NodeError(f"cannot serialize to JSON: {exc}") from None
        return {"text": text}


def _convert(cell: str):
    """'12' -> 12, '1.5' -> 1.5, '' -> None; anything else stays a string."""
    if cell == "":
        return None
    try:
        return int(cell)
    except ValueError:
        pass
    try:
        f = float(cell)
    except ValueError:
        return cell
    return f if math.isfinite(f) else cell


class CsvParse(Node):
    """Parses CSV text into rows. With ``header``, each row is a dict keyed by the first line's
    columns (``columns`` lists them); otherwise each row is a list. ``convert`` turns numeric
    cells into numbers and empty cells into null. Rows with a different number of cells than the
    header fail when ``strict``."""
    identifier = "quanta.serialization.csv_parse"
    display_name = "CSV Parse"
    category = "Serialization/CSV"
    inputs = {"text": Input("core.any", "a string or UTF-8 bytes")}
    outputs = {"rows": Output("core.list"), "columns": Output("core.list")}
    parameters = {"header": Parameter("bool", default=True),
                  "delimiter": Parameter("choice", default="comma", choices=list(DELIMS)),
                  "convert": Parameter("bool", default=True, description="numbers -> int/float, empty -> null"),
                  "skip_blank": Parameter("bool", default=True),
                  "strict": Parameter("bool", default=False)}
    run_in_thread = False

    def process(self, inputs, ctx):
        p = self.parameters
        reader = csv.reader(io.StringIO(_text(inputs["text"]), newline=""), delimiter=DELIMS[p["delimiter"]])
        try:
            rows = [r for r in reader if r or not p["skip_blank"]]
        except csv.Error as exc:
            raise NodeError(f"invalid CSV at line {reader.line_num}: {exc}") from None
        conv = _convert if p["convert"] else (lambda c: c)
        if not p["header"]:
            return {"rows": [[conv(c) for c in r] for r in rows], "columns": []}
        if not rows:
            return {"rows": [], "columns": []}
        cols, out = rows[0], []
        for n, r in enumerate(rows[1:], start=2):
            if len(r) != len(cols):
                if p["strict"]:
                    raise NodeError(f"row {n} has {len(r)} cells, the header has {len(cols)}")
                r = (r + [""] * len(cols))[:len(cols)]
            out.append({c: conv(v) for c, v in zip(cols, r)})
        return {"rows": out, "columns": list(cols)}


class CsvSerialize(Node):
    """Writes rows as CSV text. Rows may be lists, or dicts (written under a header line; the
    columns are ``columns`` when set, else the keys in first-seen order). null becomes an empty
    cell."""
    identifier = "quanta.serialization.csv_serialize"
    display_name = "CSV Serialize"
    category = "Serialization/CSV"
    inputs = {"rows": Input("core.list")}
    outputs = {"text": Output("core.string")}
    parameters = {"delimiter": Parameter("choice", default="comma", choices=list(DELIMS)),
                  "header": Parameter("bool", default=True, description="write a header line for dict rows"),
                  "columns": Parameter("string", default="", description="comma-separated column order for dict rows"),
                  "line_ending": Parameter("choice", default="lf", choices=["lf", "crlf"])}
    run_in_thread = False

    def process(self, inputs, ctx):
        p = self.parameters
        rows = inputs["rows"]
        if not isinstance(rows, (list, tuple)):
            raise NodeError("rows must be a list")
        buf = io.StringIO()
        kw = {"delimiter": DELIMS[p["delimiter"]], "lineterminator": "\r\n" if p["line_ending"] == "crlf" else "\n"}
        cell = lambda v: "" if v is None else v  # noqa: E731
        if rows and all(isinstance(r, dict) for r in rows):
            cols = [c.strip() for c in p["columns"].split(",") if c.strip()]
            if not cols:
                for r in rows:
                    cols.extend(k for k in r if k not in cols)
            w = csv.writer(buf, **kw)
            if p["header"]:
                w.writerow(cols)
            for r in rows:
                w.writerow([cell(r.get(c)) for c in cols])
        else:
            w = csv.writer(buf, **kw)
            for i, r in enumerate(rows):
                if not isinstance(r, (list, tuple)):
                    raise NodeError(f"row {i} must be a list or a dict (all rows the same kind)")
                w.writerow([cell(v) for v in r])
        return {"text": buf.getvalue()}


class MsgpackEncode(Node):
    """Encodes a plain value as MessagePack bytes (strings as str, bytes as bin)."""
    identifier = "quanta.serialization.msgpack_encode"
    display_name = "MessagePack Encode"
    category = "Serialization/MessagePack"
    inputs = {"value": Input("core.any")}
    outputs = {"data": Output("core.bytes")}
    run_in_thread = False

    def process(self, inputs, ctx):
        import msgpack
        try:
            return {"data": msgpack.packb(inputs["value"], use_bin_type=True)}
        except (TypeError, ValueError, OverflowError) as exc:
            raise NodeError(f"cannot encode as MessagePack: {exc}") from None


class MsgpackDecode(Node):
    """Decodes MessagePack bytes into plain values. Extension types are rejected (timestamps decode to float seconds); map keys must be
    strings or bytes."""
    identifier = "quanta.serialization.msgpack_decode"
    display_name = "MessagePack Decode"
    category = "Serialization/MessagePack"
    type_vars = T
    inputs = {"data": Input("core.bytes")}
    outputs = {"value": Output("$T")}
    parameters = {"value_type": VALUE_TYPE}
    run_in_thread = False

    def process(self, inputs, ctx):
        import msgpack
        data = inputs["data"]
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise NodeError(f"data must be bytes, got {type(data).__name__}")
        if len(data) > MAX_TEXT:
            raise NodeError(f"data is too large ({len(data)} bytes)")

        def no_ext(code, payload):
            raise ValueError(f"MessagePack extension type {code} is not supported")
        try:
            return {"value": msgpack.unpackb(bytes(data), raw=False, strict_map_key=True, ext_hook=no_ext,
                                             use_list=True, timestamp=1)}
        except Exception as exc:  # msgpack raises several unrelated exception types
            raise NodeError(f"invalid MessagePack data: {exc}") from None


SERIALIZATION_NODES = [JsonParse, JsonSerialize, CsvParse, CsvSerialize, MsgpackEncode, MsgpackDecode]
