"""The process handle: a ``Resource`` around ``subprocess.Popen`` with broadcast pipe readers."""
from __future__ import annotations

import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any

from quanta.sdk import NodeError, Resource, resource_type

EOF_MARK = None
CHUNK = 65536
BACKLOG_LIMIT = 4 * 1024 * 1024  # bytes kept per pipe until the first reader subscribes
SUBSCRIBER_LIMIT = 4096          # chunks queued per reader before the oldest are dropped
STOP_POLICIES = ("terminate", "kill", "detach")


class _Pipe:
    """Reads one pipe in a daemon thread and hands every chunk to all subscribers.

    Chunks read before the first subscriber are kept (up to ``BACKLOG_LIMIT``) and replayed to
    it, so output written right after start is not lost. A subscriber that falls more than
    ``SUBSCRIBER_LIMIT`` chunks behind loses the oldest ones; they are counted in ``dropped``."""

    def __init__(self, stream, name: str) -> None:
        self.name = name
        self._stream = stream
        self._lock = threading.Lock()
        self._subs: list[queue.Queue] = []
        self._backlog: list[bytes] = []
        self._backlog_size = 0
        self.eof = False
        self.total = 0
        self.dropped = 0
        self._thread = threading.Thread(target=self._run, name=f"quanta-process-{name}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        read = getattr(self._stream, "read1", self._stream.read)
        try:
            while True:
                data = read(CHUNK)
                if not data:
                    break
                self._push(data)
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self.eof = True
                for q in self._subs:
                    self._put(q, EOF_MARK)

    def _put(self, q: queue.Queue, item) -> None:
        while True:
            try:
                q.put_nowait(item)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                    self.dropped += 1
                except queue.Empty:
                    pass

    def _push(self, data: bytes) -> None:
        with self._lock:
            self.total += len(data)
            # Kept for readers that subscribe later (bounded): each reader gets all output that
            # is still in the backlog, not only what arrives after it subscribed.
            self._backlog.append(data)
            self._backlog_size += len(data)
            while self._backlog_size > BACKLOG_LIMIT and len(self._backlog) > 1:
                self._backlog_size -= len(self._backlog.pop(0))
                if not self._subs:
                    self.dropped += 1
            for q in self._subs:
                self._put(q, data)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(SUBSCRIBER_LIMIT)
        with self._lock:
            for data in self._backlog:
                self._put(q, data)
            if self.eof:
                self._put(q, EOF_MARK)
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)


class ProcessHandle(Resource):
    kind = "process"

    def __init__(self, popen: subprocess.Popen, label: str, on_stop: str = "terminate",
                 stop_timeout: float = 2.0) -> None:
        super().__init__(label)
        self.popen = popen
        self.pid = popen.pid
        self.on_stop = on_stop
        self.stop_timeout = stop_timeout
        self.started = time.monotonic()
        self.stdout = _Pipe(popen.stdout, "stdout") if popen.stdout else None
        self.stderr = _Pipe(popen.stderr, "stderr") if popen.stderr else None
        self._stdin_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.popen.poll() is None

    @property
    def exit_code(self) -> int | None:
        return self.popen.poll()

    def write(self, data: bytes, close: bool = False) -> None:
        self.check()
        stdin = self.popen.stdin
        if stdin is None or stdin.closed:
            raise NodeError(f"{self} has no open stdin")
        with self._stdin_lock:
            try:
                if data:
                    stdin.write(data)
                    stdin.flush()
                if close:
                    stdin.close()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise NodeError(f"writing to {self} failed: {exc}") from None

    def stop(self, mode: str = "terminate", timeout: float = 2.0) -> int | None:
        """Terminate (then kill after ``timeout``) or kill the process; returns its exit code.
        Kill ends the whole process tree (children of a shell too)."""
        p = self.popen
        if p.poll() is None:
            try:
                kill_tree(p) if mode == "kill" else p.terminate()
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                kill_tree(p)
                try:
                    p.wait(timeout)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
        return p.poll()

    def _release(self) -> None:
        if self.on_stop != "detach":
            self.stop("kill" if self.on_stop == "kill" else "terminate", self.stop_timeout)
        for f in (self.popen.stdin,):
            try:
                if f:
                    f.close()
            except OSError:
                pass

    def info(self) -> dict[str, Any]:
        return {"pid": self.pid, "running": self.running, "exit_code": self.exit_code, "on_stop": self.on_stop}


PROCESS_TYPE = resource_type("quanta.process.handle", ProcessHandle, "Process", color="#78909c",
                             description="A running (or finished) subprocess started by Start Process.")


# ----- command line -----
def to_bytes(value, encoding: str) -> bytes:
    if value is None:
        return b""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode(encoding)
    raise NodeError(f"expected a string or bytes, got {type(value).__name__}")


def build_command(params: dict, args_input) -> tuple[list[str] | str, bool]:
    """(command, shell). Direct mode: [executable, *arguments]; shell mode: one command string."""
    if params["shell"]:
        cmd = params["command"] or params["executable"]
        if not cmd:
            raise NodeError("shell mode needs a command")
        if args_input:
            raise NodeError("arguments from an input are not allowed in shell mode (use direct mode)")
        return cmd, True
    exe = params["executable"]
    if not exe:
        raise NodeError("executable is empty")
    args = args_input if args_input is not None else params["arguments"]
    if not isinstance(args, (list, tuple)):
        raise NodeError("arguments must be a list")
    resolved = shutil.which(exe) or exe
    return [resolved, *(str(a) for a in args)], False


def build_env(params: dict, env_input) -> dict | None:
    overrides = env_input if env_input is not None else params["environment"]
    if not isinstance(overrides, dict):
        raise NodeError("environment must be a dictionary")
    if not overrides and params["inherit_environment"]:
        return None
    env = dict(os.environ) if params["inherit_environment"] else {}
    if sys.platform == "win32" and not params["inherit_environment"]:
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")  # needed by many programs
    for k, v in overrides.items():
        if v is None:
            env.pop(str(k), None)
        else:
            env[str(k)] = str(v)
    return env


def build_cwd(params: dict, cwd_input) -> str | None:
    cwd = cwd_input if cwd_input is not None else params["working_directory"]
    if not cwd:
        return None
    if not os.path.isdir(cwd):
        raise NodeError(f"working directory '{cwd}' does not exist")
    return cwd


def kill_tree(p: subprocess.Popen) -> None:
    """Kill the process and its descendants (a shell's children keep pipes open otherwise)."""
    if p.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(p.pid, signal.SIGKILL)  # popen() starts each process in its own group
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass


def popen(cmd, shell: bool, cwd, env, stdin: bool, capture: bool = True) -> subprocess.Popen:
    flags, posix = 0, {}
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        posix = {"start_new_session": True}
    try:
        return subprocess.Popen(cmd, shell=shell, cwd=cwd, env=env,
                                stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
                                creationflags=flags, bufsize=0, **posix)
    except FileNotFoundError:
        raise NodeError(f"executable not found: {cmd if shell else cmd[0]}") from None
    except OSError as exc:
        raise NodeError(f"could not start the process: {exc}") from None
