"""quanta.process: one-shot commands, persistent processes, streaming, ownership, cancellation."""
import asyncio
import os
import sys
import time

import pytest

from nodekit import Harness, call
from conftest import wf

PY = sys.executable


def run(app, w, **kw):
    return app.run_sync(w, retain_all=True, trust_code=True, **kw)


def test_execute_command_outputs(app):
    out = call(app, "quanta.process.execute", {"stdin": "hello"}, executable=PY,
               arguments=["-c", "import sys; d=sys.stdin.read(); print(d.upper()); sys.stderr.write('e'); sys.exit(3)"])
    assert out["stdout"].strip() == "HELLO" and out["stderr"] == "e"
    assert out["stdout_bytes"].strip() == b"HELLO"
    assert out["exit_code"] == 3 and not out["timed_out"] and out["duration"] > 0


def test_execute_arguments_input_and_env(app, tmp_path):
    out = call(app, "quanta.process.execute",
               {"arguments": ["-c", "import os; print(os.getcwd()); print(os.environ['QX'])"],
                "working_directory": str(tmp_path), "environment": {"QX": "42"}}, executable=PY)
    lines = out["stdout"].splitlines()
    assert os.path.samefile(lines[0], tmp_path) and lines[1] == "42"


def test_execute_check_and_timeout(app):
    from quanta.sdk import NodeError
    with pytest.raises(NodeError, match="exited with code 2"):
        call(app, "quanta.process.execute", executable=PY, arguments=["-c", "import sys; sys.exit(2)"], check=True)
    out = call(app, "quanta.process.execute", executable=PY, arguments=["-c", "import time; time.sleep(10)"],
               timeout=0.3)
    assert out["timed_out"] is True
    with pytest.raises(NodeError, match="not found"):
        call(app, "quanta.process.execute", executable="definitely-not-a-program-xyz")


def test_shell_mode_is_opt_in(app):
    from quanta.sdk import NodeError
    out = call(app, "quanta.process.execute", shell=True, command="echo shell-ok")
    assert "shell-ok" in out["stdout"]
    with pytest.raises(NodeError, match="not allowed in shell mode"):
        call(app, "quanta.process.execute", {"arguments": ["x"]}, shell=True, command="echo")


def test_commands_need_trust(app):
    from quanta.engine import UntrustedCode
    w = wf([("x", "quanta.process.execute", {"executable": PY, "arguments": ["-c", "pass"]})], [])
    with pytest.raises(UntrustedCode):
        app.run_sync(w)


SCRIPT = "import sys\nfor line in sys.stdin:\n    print('echo:' + line.strip(), flush=True)\n    print('err', file=sys.stderr, flush=True)\n"


def test_persistent_process_stream_and_stdin(app):
    w = wf([("p", "quanta.process.start", {"executable": PY, "arguments": ["-u", "-c", SCRIPT]}),
            ("data", "quanta.string.constant", {"value": "a\nb\n"}),
            ("in", "quanta.process.write", {"close": True}),
            ("out", "quanta.process.stdout", {}), ("err", "quanta.process.stderr", {}),
            ("wait", "quanta.process.wait", {"timeout": 10}),
            ("lines", "quanta.state.rolling_buffer", {"capacity": 10})],
           [("p.process", "in.process"), ("data.value", "in.data"), ("p.process", "out.process"),
            ("p.process", "err.process"), ("p.process", "wait.process"), ("out.text", "lines.value")])
    rep = app.validate(w)
    assert rep.ok, rep.issues
    res = run(app, w)
    assert res.status == "completed", (res.reason, {k: v.error for k, v in res.nodes.items() if v.error})
    assert res.mode == "realtime"
    assert list(res.output("lines", "window")) == ["echo:a", "echo:b"]
    assert res.output("wait", "exit_code") == 0
    assert res.nodes["err"].executions >= 2


def test_process_terminated_when_run_ends(app):
    w = wf([("p", "quanta.process.start", {"executable": PY, "arguments": ["-c", "import time; time.sleep(60)"]}),
            ("st", "quanta.process.status", {})], [("p.process", "st.process")])
    res = run(app, w)
    assert res.status == "completed"
    h = res.output("p", "process")
    assert res.output("st", "running") is True
    assert h.closed and not h.running  # owner cleanup terminated it


def test_detach_leaves_process_running(app):
    w = wf([("p", "quanta.process.start", {"executable": PY, "arguments": ["-c", "import time; time.sleep(30)"],
                                           "on_stop": "detach"})], [])
    res = run(app, w)
    h = res.output("p", "process")
    try:
        assert h.closed and h.running
    finally:
        h.stop("kill")


def test_stop_process(app):
    w = wf([("p", "quanta.process.start", {"executable": PY, "arguments": ["-c", "import time; time.sleep(60)"]}),
            ("stop", "quanta.process.stop", {"mode": "kill"})], [("p.process", "stop.process")])
    res = run(app, w)
    assert res.nodes["stop"].state == "completed"
    assert isinstance(res.output("stop", "exit_code"), int)


def test_cancel_kills_running_command(app):
    w = wf([("x", "quanta.process.execute", {"executable": PY, "arguments": ["-c", "import time; time.sleep(30)"]})], [])

    async def scenario():
        r = app.prepare(w, trust_code=True)
        task = asyncio.create_task(r.execute())
        await asyncio.sleep(0.5)
        t0 = time.monotonic()
        r.cancel()
        res = await asyncio.wait_for(task, 10)
        await r.close()
        return res, time.monotonic() - t0

    res, waited = asyncio.run(scenario())
    assert res.status == "cancelled" and waited < 5


def test_environment_variable(app, monkeypatch):
    monkeypatch.setenv("QUANTA_TEST_VAR", "v1")
    assert call(app, "quanta.process.env", name="QUANTA_TEST_VAR") == {"value": "v1", "exists": True}
    assert call(app, "quanta.process.env", name="QUANTA_TEST_MISSING", default="d") == {"value": "d", "exists": False}
