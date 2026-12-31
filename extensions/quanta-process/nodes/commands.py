"""Process nodes. Commands come from parameters only, so the trust fingerprint covers them;
arguments may come from data only in direct (argv) mode, where they cannot inject commands."""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time

from quanta.sdk import EventInput, EventOutput, Input, Node, NodeError, Output, Parameter

from .handle import (EOF_MARK, STOP_POLICIES, ProcessHandle, build_command, build_cwd, build_env, kill_tree,
                     popen, to_bytes)

CAT = "System/Processes"
HANDLE = "quanta.process.handle"


def _command_params():
    return {
        "executable": Parameter("string", default="", description="program name (searched on PATH) or path"),
        "arguments": Parameter("json", default=[], description="list of arguments (direct mode)"),
        "shell": Parameter("bool", default=False,
                           description="run 'command' through the system shell (cmd.exe or /bin/sh)"),
        "command": Parameter("text", default="", description="shell command line (shell mode only)"),
        "working_directory": Parameter("directory", default="",
                                       description="empty = the QUANTA working directory"),
        "environment": Parameter("json", default={}, description="variables to set (null value = remove)"),
        "inherit_environment": Parameter("bool", default=True),
        "encoding": Parameter("string", default="utf-8", description="for text stdin/stdout/stderr"),
    }


def _command_inputs():
    return {
        "arguments": Input("core.list", optional=True, description="overrides the parameter (direct mode)"),
        "working_directory": Input("core.string", optional=True),
        "environment": Input("core.dict", optional=True),
    }


def _decode(data: bytes, encoding: str) -> str:
    return data.decode(encoding or "utf-8", errors="replace")


class ExecuteCommand(Node):
    """Runs a program to completion and publishes its output, exit code and duration. Direct
    mode passes ``executable`` and ``arguments`` to the program without a shell; shell mode runs
    ``command`` through the system shell. ``timeout`` (seconds, 0 = none) kills the process.
    With ``check`` a non-zero exit code fails the node."""
    identifier = "quanta.process.execute"
    display_name = "Execute Command"
    category = CAT
    inputs = {**_command_inputs(), "stdin": Input("core.any", optional=True, description="string or bytes")}
    outputs = {"stdout": Output("core.string"), "stderr": Output("core.string"),
               "stdout_bytes": Output("core.bytes"), "exit_code": Output("core.int"),
               "duration": Output("core.float", description="seconds"), "timed_out": Output("core.bool")}
    parameters = {**_command_params(),
                  "timeout": Parameter("float", default=0.0, minimum=0.0, unit="s", runtime_mutable=True),
                  "check": Parameter("bool", default=False, description="fail on a non-zero exit code")}
    side_effects = True
    executes_code = True

    def setup(self, ctx):
        self._proc = None
        self._lock = threading.Lock()

    def cancel(self):
        with self._lock:
            p = self._proc
        if p is not None and p.poll() is None:
            kill_tree(p)

    def process(self, inputs, ctx):
        p = self.parameters
        cmd, shell = build_command(p, inputs.get("arguments"))
        env = build_env(p, inputs.get("environment"))
        cwd = build_cwd(p, inputs.get("working_directory"))
        data = to_bytes(inputs.get("stdin"), p["encoding"])
        t0 = time.perf_counter()
        proc = popen(cmd, shell, cwd, env, stdin=True)
        with self._lock:
            self._proc = proc
        if ctx.cancelled:  # cancel() ran before _proc was set
            kill_tree(proc)
        timeout = p["timeout"] or None
        timed_out = False
        try:
            out, err = proc.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:  # a stray grandchild still holds the pipes
                out, err = b"", b""
        finally:
            with self._lock:
                self._proc = None
        dur = time.perf_counter() - t0
        ctx.count("runs")
        if ctx.cancelled:
            return None
        if timed_out:
            ctx.count("timeouts")
            if p["check"]:
                raise NodeError(f"command timed out after {timeout:g} s")
        elif p["check"] and proc.returncode != 0:
            msg = _decode(err, p["encoding"]).strip().splitlines()
            raise NodeError(f"command exited with code {proc.returncode}" + (f": {msg[-1]}" if msg else ""))
        return {"stdout": _decode(out, p["encoding"]), "stderr": _decode(err, p["encoding"]),
                "stdout_bytes": out, "exit_code": proc.returncode, "duration": dur, "timed_out": timed_out}


class StartProcess(Node):
    """Starts a persistent subprocess and publishes its handle. Its stdout and stderr are read
    from the start, so nothing is lost before Process Output subscribes. ``on_stop`` decides
    what happens when the run ends: terminate (then kill after ``stop_timeout``), kill, or
    detach (leave it running). Each activation starts another process."""
    identifier = "quanta.process.start"
    display_name = "Start Process"
    category = CAT
    inputs = _command_inputs()
    outputs = {"process": Output(HANDLE), "pid": Output("core.int")}
    parameters = {**_command_params(),
                  "stdin": Parameter("bool", default=True, description="open a pipe for Process Input"),
                  "on_stop": Parameter("choice", default="terminate", choices=list(STOP_POLICIES)),
                  "stop_timeout": Parameter("float", default=2.0, minimum=0.0, unit="s")}
    side_effects = True
    executes_code = True

    def process(self, inputs, ctx):
        p = self.parameters
        cmd, shell = build_command(p, inputs.get("arguments"))
        proc = popen(cmd, shell, build_cwd(p, inputs.get("working_directory")),
                     build_env(p, inputs.get("environment")), stdin=p["stdin"])
        label = os.path.basename(cmd if shell else cmd[0])
        h = ctx.own(ProcessHandle(proc, f"{label} pid {proc.pid}", p["on_stop"], p["stop_timeout"]))
        ctx.count("started")
        return {"process": h, "pid": proc.pid}


class ProcessInput(Node):
    """Writes a string or bytes to the process's stdin. ``newline`` appends a line break;
    ``close`` closes stdin afterwards (end of input)."""
    identifier = "quanta.process.write"
    display_name = "Process Input"
    category = CAT
    inputs = {"process": Input(HANDLE), "data": Input("core.any", optional=True, description="string or bytes")}
    parameters = {"newline": Parameter("bool", default=False),
                  "close": Parameter("bool", default=False, description="close stdin after writing"),
                  "encoding": Parameter("string", default="utf-8")}
    side_effects = True

    def process(self, inputs, ctx):
        p = self.parameters
        data = to_bytes(inputs.get("data"), p["encoding"])
        if p["newline"]:
            data += b"\n"
        inputs["process"].write(data, close=p["close"])
        ctx.count("bytes", len(data))


class _PipeReader(Node):
    pipe = "stdout"
    inputs = {"process": Input(HANDLE)}
    outputs = {"text": Output("core.string"), "data": Output("core.bytes")}
    event_outputs = {"received": EventOutput(description="payload: the text (or bytes when encoding is empty)"),
                     "closed": EventOutput(description="end of the stream")}
    parameters = {"mode": Parameter("choice", default="lines", choices=["lines", "chunks"],
                                    description="lines: one emission per line; chunks: as read"),
                  "encoding": Parameter("string", default="utf-8", description="empty = bytes only")}
    streaming = True
    run_in_thread = False

    def setup(self, ctx):
        self._stream = None

    def cancel(self):
        if self._stream is not None:
            self._stream.cancel()

    def process(self, inputs, ctx):
        h: ProcessHandle = inputs["process"]
        pipe = getattr(h, self.pipe)
        if pipe is None:
            raise NodeError(f"{h} has no {self.pipe} pipe")
        if self._stream is not None:
            self._stream.cancel()
        lines, enc = self.parameters["mode"] == "lines", self.parameters["encoding"]

        async def emit(stream, data: bytes):
            text = data.decode(enc, errors="replace") if enc else ""
            await stream.emit({"text": text, "data": data}, {"received": text if enc else data})

        async def body(stream):
            buf = b""
            q = pipe.subscribe()  # here, so a stream that never starts subscribes nothing
            try:
                while True:
                    try:
                        item = await stream.run_blocking(q.get, True, 0.2)
                    except queue.Empty:
                        continue
                    if item is EOF_MARK:
                        break
                    if not lines:
                        await emit(stream, item)
                        continue
                    buf += item
                    *done, buf = buf.split(b"\n")
                    for line in done:
                        await emit(stream, line.rstrip(b"\r"))
                if buf:
                    await emit(stream, buf.rstrip(b"\r"))
                await stream.emit({}, {"closed": None})
            finally:
                pipe.unsubscribe(q)
                if pipe.dropped:
                    stream.count("dropped_chunks", pipe.dropped)
        self._stream = ctx.stream(body)


class ProcessOutput(_PipeReader):
    """Streams the process's stdout: one emission per line, or per chunk as read. Fires
    ``closed`` at end of stream. Several readers each receive all output."""
    identifier = "quanta.process.stdout"
    display_name = "Process Output"
    category = CAT
    pipe = "stdout"


class ProcessError(_PipeReader):
    """Streams the process's stderr, like Process Output."""
    identifier = "quanta.process.stderr"
    display_name = "Process Error"
    category = CAT
    pipe = "stderr"


class ProcessStatus(Node):
    """Whether the process is running, its pid, and its exit code (-1 while running)."""
    identifier = "quanta.process.status"
    display_name = "Process Status"
    category = CAT
    inputs = {"process": Input(HANDLE)}
    outputs = {"running": Output("core.bool"), "exit_code": Output("core.int"), "pid": Output("core.int"),
               "uptime": Output("core.float", description="seconds since start")}
    run_in_thread = False

    def process(self, inputs, ctx):
        h: ProcessHandle = inputs["process"]
        code = h.exit_code
        return {"running": code is None, "exit_code": -1 if code is None else code, "pid": h.pid,
                "uptime": time.monotonic() - h.started}


class WaitForProcess(Node):
    """Waits until the process exits and publishes its exit code. ``timeout`` (0 = none) fails
    the node when the process is still running; it keeps running."""
    identifier = "quanta.process.wait"
    display_name = "Wait for Process"
    category = CAT
    inputs = {"process": Input(HANDLE)}
    outputs = {"exit_code": Output("core.int"), "duration": Output("core.float", description="seconds since start")}
    event_outputs = {"exited": EventOutput(description="payload: the exit code")}
    parameters = {"timeout": Parameter("float", default=0.0, minimum=0.0, unit="s")}

    def process(self, inputs, ctx):
        h: ProcessHandle = inputs["process"]
        limit = self.parameters["timeout"]
        t0 = time.monotonic()
        while True:
            try:
                code = h.popen.wait(0.1)
                break
            except subprocess.TimeoutExpired:
                if ctx.cancelled:
                    return None
                if limit and time.monotonic() - t0 >= limit:
                    raise NodeError(f"{h} still running after {limit:g} s") from None
        ctx.fire("exited", code)
        return {"exit_code": code, "duration": time.monotonic() - h.started}


class StopProcess(Node):
    """Stops the process: terminate (kill after ``timeout``) or kill. On Windows both end the
    process immediately (TerminateProcess). Publishes the exit code; a process that already
    exited is left alone."""
    identifier = "quanta.process.stop"
    display_name = "Stop Process"
    category = CAT
    inputs = {"process": Input(HANDLE)}
    outputs = {"exit_code": Output("core.int")}
    parameters = {"mode": Parameter("choice", default="terminate", choices=["terminate", "kill"]),
                  "timeout": Parameter("float", default=2.0, minimum=0.0, unit="s")}
    side_effects = True

    def process(self, inputs, ctx):
        h: ProcessHandle = inputs["process"]
        code = h.stop(self.parameters["mode"], self.parameters["timeout"])
        if code is None:
            raise NodeError(f"{h} did not exit")
        return {"exit_code": code}


class EnvironmentVariable(Node):
    """Reads an environment variable of the QUANTA process. ``value`` is ``default`` when it is
    not set."""
    identifier = "quanta.process.env"
    display_name = "Environment Variable"
    category = CAT
    inputs = {"name": Input("core.string", optional=True)}
    outputs = {"value": Output("core.string"), "exists": Output("core.bool")}
    parameters = {"name": Parameter("string", default=""), "default": Parameter("string", default="")}
    run_in_thread = False

    def process(self, inputs, ctx):
        name = inputs.get("name") or self.parameters["name"]
        if not name:
            raise NodeError("variable name is empty")
        v = os.environ.get(name)
        return {"value": self.parameters["default"] if v is None else v, "exists": v is not None}


PROCESS_NODES = [ExecuteCommand, StartProcess, ProcessInput, ProcessOutput, ProcessError, ProcessStatus,
                 WaitForProcess, StopProcess, EnvironmentVariable]
