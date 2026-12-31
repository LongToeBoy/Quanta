"""Reading, writing and appending text and binary files."""
from __future__ import annotations

import os
import tempfile

from quanta.sdk import Input, Node, NodeError, Output, Parameter

from .common import CAT, MAX_READ, os_error, path_input, path_param, resolve


class _Read(Node):
    category = CAT
    inputs = {"path": path_input()}
    parameters = {"path": path_param(),
                  "max_size": Parameter("int", default=64 * 1024 * 1024, minimum=0, maximum=MAX_READ, unit="B",
                                        description="larger files fail instead of being read")}
    binary = False

    def _read(self, inputs, ctx) -> bytes:
        p = resolve(inputs, self.parameters, ctx)
        try:
            size = p.stat().st_size
            if size > self.parameters["max_size"]:
                raise NodeError(f"{p} is {size} bytes, more than max_size ({self.parameters['max_size']})")
            data = p.read_bytes()
        except OSError as exc:
            raise os_error(exc, p) from None
        ctx.count("bytes", len(data))
        return data


class ReadText(_Read):
    """Reads a whole text file. ``newline`` translation is universal (\\r\\n becomes \\n)."""
    identifier = "quanta.files.read_text"
    display_name = "Read Text File"
    outputs = {"text": Output("core.string")}
    parameters = {**_Read.parameters, "encoding": Parameter("string", default="utf-8"),
                  "errors": Parameter("choice", default="strict", choices=["strict", "replace", "ignore"])}

    def process(self, inputs, ctx):
        data = self._read(inputs, ctx)
        try:
            text = data.decode(self.parameters["encoding"], self.parameters["errors"])
        except (UnicodeDecodeError, LookupError) as exc:
            raise NodeError(f"cannot decode: {exc}") from None
        return {"text": text.replace("\r\n", "\n").replace("\r", "\n")}


class ReadBinary(_Read):
    """Reads a whole file as bytes."""
    identifier = "quanta.files.read_binary"
    display_name = "Read Binary File"
    outputs = {"data": Output("core.bytes")}

    def process(self, inputs, ctx):
        return {"data": self._read(inputs, ctx)}


class _Write(Node):
    category = CAT
    outputs = {"path": Output("core.string", description="the absolute path written"),
               "size": Output("core.int", description="file size afterwards")}
    side_effects = True
    append = False
    binary = False

    def _write(self, inputs, ctx, data: bytes):
        p = resolve(inputs, self.parameters, ctx)
        mode = "ab" if self.append else "wb"
        try:
            if self.parameters["create_directories"]:
                p.parent.mkdir(parents=True, exist_ok=True)
            if not self.append and self.parameters["if_exists"] == "error" and p.exists():
                raise NodeError(f"{p} already exists (if_exists = error)")
            if self.append or self.parameters["if_exists"] == "replace":
                with open(p, mode) as f:
                    f.write(data)
            else:  # atomic: write a temporary file next to it, then replace
                fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=".quanta-tmp")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                    os.replace(tmp, p)
                except BaseException:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                    raise
            size = p.stat().st_size
        except OSError as exc:
            raise os_error(exc, p) from None
        ctx.count("bytes", len(data))
        return {"path": str(p.resolve()), "size": size}


def _write_params(append: bool, text: bool):
    p = {"path": path_param(),
         "create_directories": Parameter("bool", default=False, description="create missing parent folders")}
    if not append:
        p["if_exists"] = Parameter("choice", default="replace", choices=["replace", "atomic", "error"],
                                   description="replace: overwrite in place; atomic: write a temporary "
                                               "file then rename; error: refuse to overwrite")
    if text:
        p["encoding"] = Parameter("string", default="utf-8")
        p["newline"] = Parameter("choice", default="keep", choices=["keep", "lf", "crlf"])
        if append:
            p["line_break"] = Parameter("bool", default=True, description="add a newline after each append")
    return p


def _text_bytes(node, text) -> bytes:
    if not isinstance(text, str):
        raise NodeError(f"expected a string, got {type(text).__name__}")
    p = node.parameters
    if node.append and p["line_break"] and not text.endswith("\n"):
        text += "\n"
    if p["newline"] == "lf":
        text = text.replace("\r\n", "\n")
    elif p["newline"] == "crlf":
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    try:
        return text.encode(p["encoding"])
    except (UnicodeEncodeError, LookupError) as exc:
        raise NodeError(f"cannot encode: {exc}") from None


def _as_bytes(v) -> bytes:
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v)
    raise NodeError(f"expected bytes, got {type(v).__name__}")


class WriteText(_Write):
    """Writes text to a file, replacing its content (see ``if_exists``)."""
    identifier = "quanta.files.write_text"
    display_name = "Write Text File"
    inputs = {"text": Input("core.string"), "path": path_input()}
    parameters = _write_params(False, True)

    def process(self, inputs, ctx):
        return self._write(inputs, ctx, _text_bytes(self, inputs["text"]))


class AppendText(_Write):
    """Appends text to a file, creating it when missing."""
    identifier = "quanta.files.append_text"
    display_name = "Append Text File"
    inputs = {"text": Input("core.string"), "path": path_input()}
    parameters = _write_params(True, True)
    append = True

    def process(self, inputs, ctx):
        return self._write(inputs, ctx, _text_bytes(self, inputs["text"]))


class WriteBinary(_Write):
    """Writes bytes to a file, replacing its content (see ``if_exists``)."""
    identifier = "quanta.files.write_binary"
    display_name = "Write Binary File"
    inputs = {"data": Input("core.bytes"), "path": path_input()}
    parameters = _write_params(False, False)

    def process(self, inputs, ctx):
        return self._write(inputs, ctx, _as_bytes(inputs["data"]))


class AppendBinary(_Write):
    """Appends bytes to a file, creating it when missing."""
    identifier = "quanta.files.append_binary"
    display_name = "Append Binary File"
    inputs = {"data": Input("core.bytes"), "path": path_input()}
    parameters = _write_params(True, False)
    append = True

    def process(self, inputs, ctx):
        return self._write(inputs, ctx, _as_bytes(inputs["data"]))


IO_NODES = [ReadText, WriteText, AppendText, ReadBinary, WriteBinary, AppendBinary]
