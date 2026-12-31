"""Headless command-line interface: run and inspect workflows without the browser."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from quanta import __version__
from quanta.app import Quanta, default_extension_paths
from quanta.engine import WorkflowInvalid
from quanta.graph.io import WorkflowFormatError, load_workflow


def _app(args) -> Quanta:
    paths = [Path(p) for p in args.extensions] if args.extensions else default_extension_paths()
    app = Quanta(paths, disabled=set(args.disable or []))
    app.load_extensions()
    return app


def _print_ext_problems(app: Quanta) -> None:
    for rec in app.extensions.records.values():
        if rec.status not in ("loaded", "disabled"):
            print(f"warning: extension '{rec.id}' {rec.status}: {rec.error}", file=sys.stderr)


def cmd_nodes(args) -> int:
    app = _app(args)
    defs = app.nodes.describe_all()
    if args.json:
        print(json.dumps(defs, indent=2))
    else:
        for d in sorted(defs, key=lambda d: d["identifier"]):
            ins = ", ".join(f"{p['name']}:{p['type']}" for p in d["inputs"])
            outs = ", ".join(f"{p['name']}:{p['type']}" for p in d["outputs"])
            print(f"{d['identifier']:32} ({ins}) -> ({outs})")
    _print_ext_problems(app)
    return 0


def cmd_extensions(args) -> int:
    app = _app(args)
    recs = [r.to_dict() for r in app.extensions.records.values()]
    if args.json:
        print(json.dumps(recs, indent=2))
    else:
        for r in recs:
            ver = r["manifest"]["version"] if r["manifest"] else "?"
            line = f"{r['id']:24} {ver:10} {r['status']:20} {len(r['nodes'])} nodes"
            print(line + (f"  ! {r['error']}" if r["error"] else ""))
    return 0


def cmd_validate(args) -> int:
    app = _app(args)
    wf = load_workflow(args.workflow)
    rep = app.validate(wf)
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2))
    else:
        for i in rep.issues:
            where = f" [{i.node}]" if i.node else ""
            print(f"{i.severity:7} {i.code}{where}: {i.message}")
        print("OK" if rep.ok else "INVALID")
    _print_ext_problems(app)
    return 0 if rep.ok else 1


def cmd_run(args) -> int:
    app = _app(args)
    wf = load_workflow(args.workflow)
    if args.verbose:
        app.engine.listeners.append(lambda e: print(json.dumps(e, default=str), file=sys.stderr))
    else:
        app.engine.listeners.append(
            lambda e: e["type"] == "node_display" and print(f"[{e['node']}] {e['data'].get('text', e['data'])}"))
    try:
        res = app.run_sync(wf, targets=args.target or None, fail_fast=args.fail_fast, mode=args.mode,
                           until=args.until, max_activations=args.max_activations,
                           allow_side_effects=not args.no_side_effects)
    except WorkflowInvalid as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps({"run_id": res.run_id, "status": res.status, "mode": res.mode,
                          "activations": res.activations, "reason": res.reason,
                          "duration": res.duration, "nodes": {k: v.to_dict() for k, v in res.nodes.items()},
                          "outputs": res.outputs}, indent=2, default=repr))
    else:
        why = f", {res.reason}" if res.reason else ""
        print(f"run {res.run_id}: {res.status} ({res.mode}, {res.activations} activations, "
              f"{res.duration * 1000:.1f} ms{why})")
        for nid, st in res.nodes.items():
            extra = f"  error: {st.error}" if st.error else f"  ({st.reason})" if st.reason else ""
            print(f"  {nid:16} {st.state:10} runs={st.executions}{extra}")
        for nid, outs in res.outputs.items():
            for port, v in outs.items():
                print(f"  output {nid}.{port} = {v!r}")
    return 0 if res.status == "completed" else 1


def cmd_serve(args) -> int:
    try:
        import uvicorn
        from quanta.server import create_app
    except ImportError:
        print('error: the server needs extra packages: pip install -e ".[server]"', file=sys.stderr)
        return 2
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"warning: binding to {args.host}. The API has no authentication and runs unsandboxed "
              "extension code; anyone who can reach this address can run workflows.", file=sys.stderr)
    app = _app(args)
    _print_ext_problems(app)
    static = Path(args.static) if args.static else Path.cwd() / "frontend" / "dist"
    print(f"QUANTA {__version__} on http://{args.host}:{args.port}", file=sys.stderr)
    uvicorn.run(create_app(app, Path(args.workflows), static), host=args.host, port=args.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="quanta", description="QUANTA headless tools")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--extensions", "-e", action="append", help="extension directory (repeatable)")
    p.add_argument("--disable", action="append", help="extension id to disable (repeatable)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("nodes", cmd_nodes), ("extensions", cmd_extensions)):
        sp = sub.add_parser(name)
        sp.add_argument("--json", action="store_true")
        sp.set_defaults(fn=fn)
    sp = sub.add_parser("validate")
    sp.add_argument("workflow")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_validate)
    sp = sub.add_parser("run")
    sp.add_argument("workflow")
    sp.add_argument("--mode", choices=("auto", "deterministic", "realtime"))
    sp.add_argument("--until", choices=("quiescent", "cancelled"), default="quiescent",
                    help="'cancelled' keeps the run alive until Ctrl+C")
    sp.add_argument("--max-activations", type=int)
    sp.add_argument("--target", action="append")
    sp.add_argument("--fail-fast", action="store_true")
    sp.add_argument("--no-side-effects", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--verbose", "-v", action="store_true")
    sp.set_defaults(fn=cmd_run)
    sp = sub.add_parser("serve", help="start the web UI / API server")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--workflows", default="workflows", help="directory for saved workflows")
    sp.add_argument("--static", help="built frontend directory (default ./frontend/dist)")
    sp.set_defaults(fn=cmd_serve)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (WorkflowFormatError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
