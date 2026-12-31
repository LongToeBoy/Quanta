"""The Python Code node.

The ``code`` parameter is compiled once per run (in setup) into a namespace owned by this node
instance. It must define ``process``; ``setup`` and ``teardown`` are optional::

    def setup(state, ctx): ...                 # once per run, before the first activation
    def process(ctx, state, *, a, b=None): ... # one activation; may be ``async def``
    def teardown(state, ctx): ...              # once per run, after the last activation

Inputs are passed as keyword arguments named after the input ports (Python keywords and
'ctx'/'state' get a trailing underscore; missing optional inputs are None; only parameters the function accepts are passed, unless it takes ``**inputs``).
``process`` returns a dict keyed by output port (or None). Values are validated against the
declared output types. ``state`` is a dict that persists across activations of one run and
starts empty in every run. Fire event outputs with ``ctx.fire("name", payload)``; for an event
activation, ``ctx.event.port`` names the event input that fired.

This is not a sandbox: the code can do anything the QUANTA process can.
"""
from __future__ import annotations

import builtins
import inspect
import keyword
import linecache
import traceback

from quanta.sdk import Input, Node, NodeError, Output, Parameter

DEFAULT_CODE = '''def process(ctx, state, *, x=None):
    """Called once per activation. Return a dict keyed by output port."""
    return {"result": x}
'''

MAX_CODE = 200_000


def _ident(name: str) -> str:
    """Python parameter name for a port (keywords and 'ctx'/'state' get a trailing underscore)."""
    return name + "_" if keyword.iskeyword(name) or name in ("ctx", "state") else name


def generate_template(ports) -> str:
    """Starter code whose ``process`` signature and return value match the interface."""
    ins = [p for p in ports if p.kind == "data" and p.direction == "in"]
    outs = [p for p in ports if p.kind == "data" and p.direction == "out"]
    ev_in = [p for p in ports if p.kind == "event" and p.direction == "in"]
    ev_out = [p for p in ports if p.kind == "event" and p.direction == "out"]
    params = [f"{_ident(p.name)}=None" if p.optional else _ident(p.name) for p in ins]
    params.sort(key=lambda s: "=" in s)  # required keyword-only first (cosmetic)
    sig = "ctx, state" + (", *, " + ", ".join(params) if params else "")
    lines = ["def setup(state, ctx):", '    """Once per run, before the first activation. Optional."""',
             "    state.clear()", "", "", f"def process({sig}):"]
    doc = ["Called once per activation."]
    for p in ins:
        doc.append(f"{p.name}: {p.type}{' (optional)' if p.optional else ''}{' - ' + p.description if p.description else ''}")
    if ev_in:
        doc.append("Event inputs: " + ", ".join(p.name for p in ev_in) + " (ctx.event.port tells which fired).")
    lines.append('    """' + "\n    ".join(doc) + '\n    """')
    for p in ev_out:
        lines.append(f"    # ctx.fire({p.name!r}, payload)")
    if outs:
        lines.append("    return {")
        for p in outs:
            lines.append(f"        {p.name!r}: None,  # {p.type}")
        lines.append("    }")
    else:
        lines.append("    return None")
    lines += ["", "", "def teardown(state, ctx):", '    """Once per run, after the last activation. Optional."""',
              "    pass", ""]
    return "\n".join(lines)


class PythonCode(Node):
    """Run your own Python for each activation. Define the ports, then write process().
    Not sandboxed: the code runs with the full permissions of QUANTA."""

    identifier = "quanta.code.python"
    display_name = "Python Code"
    category = "Programming"
    version = "0.1.0"
    inputs = {"x": Input("core.any", "Example input", optional=True)}
    outputs = {"result": Output("core.any", "Example output")}
    parameters = {
        "code": Parameter("text", DEFAULT_CODE, "Python source defining process() (and optional setup/teardown)",
                          control="code", language="python"),
    }
    dynamic_interface = {"inputs": True, "outputs": True, "event_inputs": True, "event_outputs": True}
    executes_code = True
    stateful = True
    deterministic = False
    side_effects = True
    run_in_thread = True  # sync user code runs in a worker thread; async code runs on the event loop

    def __init__(self, parameters=None, *, instance_id=None) -> None:
        super().__init__(parameters, instance_id=instance_id)
        self.state: dict = {}
        self._ns: dict | None = None
        self._process = None
        self._accepts: set[str] | None = None
        self._fresh = False
        self._filename = f"<quanta.code {instance_id or 'node'}>"

    @classmethod
    def template(cls, ports):
        return {"code": generate_template(ports)}

    # ----- lifecycle -----
    def setup(self, context):
        source = self.parameters["code"] or ""
        if len(source) > MAX_CODE:
            raise NodeError(f"code is longer than {MAX_CODE} characters")
        try:
            compiled = compile(source, self._filename, "exec")
        except SyntaxError as exc:
            raise NodeError(f"SyntaxError: {exc.msg} (line {exc.lineno}, column {exc.offset})\n"
                            f"{(exc.text or '').rstrip()}") from None
        linecache.cache[self._filename] = (len(source), None, source.splitlines(True), self._filename)
        ns: dict = {"__name__": f"quanta_code_{self.instance_id or 'node'}", "__builtins__": builtins}
        self._guard(lambda: exec(compiled, ns), "while loading the code")
        fn = ns.get("process")
        if not callable(fn):
            raise NodeError("the code must define a function 'process(ctx, state, **inputs)'")
        self._ns, self._process = ns, fn
        try:
            sig = inspect.signature(fn)
            if any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values()):
                self._accepts = None
            else:
                self._accepts = {n for n, p in sig.parameters.items()
                                 if p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)}
        except (TypeError, ValueError):
            self._accepts = None
        self.state = {}
        self._call_hook("setup", context)
        self._fresh = True

    def reset(self) -> None:
        # The engine resets stateful nodes right after setup; keep what the user's setup() stored.
        if not self._fresh:
            self.state = {}

    def teardown(self, context):
        if self._ns is not None:
            self._call_hook("teardown", context)
        linecache.cache.pop(self._filename, None)
        self._ns = self._process = None

    def process(self, inputs, context):
        self._fresh = False
        kwargs = {_ident(n): inputs.get(n) for n in type(self).inputs}
        if self._accepts is not None:
            kwargs = {k: v for k, v in kwargs.items() if k in self._accepts}
        fn = self._process
        if fn is None:
            raise NodeError("code is not loaded")
        if inspect.iscoroutinefunction(fn):
            return self._await(fn(context, self.state, **kwargs))
        return self._check(self._guard(lambda: fn(context, self.state, **kwargs), "in process()"))

    async def _await(self, coro):
        try:
            res = await coro
        except NodeError:
            raise
        except Exception as exc:
            raise self._error(exc, "in process()") from None
        return self._check(res)

    # ----- helpers -----
    def _check(self, res):
        if inspect.isawaitable(res):
            raise NodeError("process() returned an awaitable; declare it with 'async def'")
        if res is not None and not isinstance(res, dict):
            raise NodeError(f"process() must return a dict keyed by output port or None, got {type(res).__name__}")
        return res

    def _call_hook(self, name, context):
        fn = (self._ns or {}).get(name)
        if fn is None:
            return
        if not callable(fn):
            raise NodeError(f"'{name}' must be a function")
        if inspect.iscoroutinefunction(fn):
            raise NodeError(f"'{name}' must be a regular function (only process() may be async)")
        self._guard(lambda: fn(self.state, context), f"in {name}()")

    def _guard(self, call, where):
        try:
            return call()
        except NodeError:
            raise
        except Exception as exc:
            raise self._error(exc, where) from None

    def _error(self, exc: BaseException, where: str) -> NodeError:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == self._filename]
        lines = [f"{type(exc).__name__}: {exc} ({where})"]
        if frames:
            lines.append("Traceback (your code, most recent call last):")
            for f in frames:
                lines.append(f"  line {f.lineno}, in {f.name}")
                if f.line:
                    lines.append(f"    {f.line.strip()}")
        err = NodeError("\n".join(lines))
        err.__cause__ = exc
        return err
