"""Headless command-line interface: run and inspect workflows without the browser."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from quanta import __version__
from quanta.app import Quanta, default_extension_paths
from quanta.engine import UntrustedCode, WorkflowInvalid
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


def _print_plan(plan: dict) -> None:
    print(f"Plan {plan['token']} for {plan['root']}")
    for e in plan["extensions"]:
        cur = f" (installed {e['current_version']})" if e["current_version"] else ""
        print(f"  extension {e['action']:10} {e['id']} {e['version']}{cur}  from {e['source_label']}")
    for ext_id in plan["enable"]:
        print(f"  extension enable     {ext_id}")
    for d in plan["extension_dependencies"]:
        print(f"  requires  {d['status']:10} {d['id']} {d['spec']}  (by {d['required_by']})")
    for d in plan["optional"]:
        print(f"  optional  {d['status']:10} {d['id']} {d['spec']}  (by {d['required_by']})")
    py = plan["python"]
    for key in ("satisfied", "missing", "incompatible", "not_applicable"):
        for r in py[key]:
            have = f" (installed {r['installed']})" if r["installed"] else ""
            print(f"  python    {key:10} {r['requirement']}{have}")
    for c in py["changes"]:
        print(f"  package   {c['action']:10} {c['name']} {c['from'] or ''} -> {c['to'] or 'removed'}")
    for s_ in plan["system"]:
        flag = "optional" if s_["optional"] else "required"
        print(f"  system    {s_['status']:10} {s_['name']} ({flag} {s_['kind']} '{s_['check']}')")
        if s_["status"] != "found" and s_["instructions"]:
            print(f"            install: {s_['instructions']}")
    for w in plan["warnings"]:
        print(f"  warning: {w}")
    for e in plan["errors"]:
        print(f"  error: {e}")
    if plan["restart_required"]:
        print("  restart required: " + "; ".join(plan["restart_reasons"]))


def _source_arg(args) -> dict:
    from quanta.extensions.sources import looks_like_git
    kind = "git" if args.git or looks_like_git(args.source) else "local"
    return {"kind": kind, "location": args.source, "ref": args.ref or "", "subdir": args.subdir or "",
            "editable": bool(args.editable)}


def cmd_ext(args) -> int:
    from quanta.extensions.service import ExtensionServiceError
    app = _app(args)
    svc = app.manager
    try:
        if args.action in ("plan", "install"):
            plan = svc.plan(_source_arg(args))
            if args.json and args.action == "plan":
                print(json.dumps(plan, indent=2, default=str))
                return 0 if plan["ok"] else 1
            _print_plan(plan)
            if args.action == "plan" or not plan["ok"]:
                return 0 if plan["ok"] else 1
            if not args.yes:
                print("Extensions run unsandboxed with your permissions.", file=sys.stderr)
                if input("Install packages and enable these extensions? [y/N] ").strip().lower() not in ("y", "yes"):
                    print("cancelled")
                    return 1
            svc.emit = lambda e: print(f"[{e['stage']}] {e['message']}")
            job = svc.install(plan["token"], approve=True, background=False)
            return 0 if job.status == "succeeded" else 1
        if args.action == "enable":
            print(json.dumps(svc.enable(args.source), indent=2))
        elif args.action == "disable":
            print(json.dumps(svc.disable(args.source, cascade=args.cascade), indent=2))
        elif args.action == "uninstall":
            print(json.dumps(svc.uninstall(args.source), indent=2))
        elif args.action == "lock":
            print(json.dumps(svc.freeze(), indent=2))
        elif args.action == "packages":
            info = svc.removable_packages()
            if not args.remove:
                print(json.dumps(info, indent=2))
                return 0
            if not args.yes and input(f"Remove {', '.join(args.remove)}? [y/N] ").strip().lower() not in ("y", "yes"):
                print("cancelled")
                return 1
            print(json.dumps(svc.remove_packages(args.remove, approve=True), indent=2))
    except ExtensionServiceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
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
        display_to = sys.stderr if args.json else sys.stdout  # stdout must stay pure JSON
        app.engine.listeners.append(
            lambda e: e["type"] == "node_display" and print(f"[{e['node']}] {e['data'].get('text', e['data'])}",
                                                         file=display_to))
    untrusted = app.untrusted_code(wf)
    if untrusted and not args.trust:
        print(f"error: the workflow contains Python code that has not been trusted (nodes: {', '.join(untrusted)}).\n"
              "QUANTA does not sandbox code: it runs with your permissions. Review the code, then rerun with\n"
              "--trust to trust this exact code (editing it later requires trusting it again).", file=sys.stderr)
        return 3
    if untrusted:
        app.trust(wf)
    try:
        res = app.run_sync(wf, targets=args.target or None, fail_fast=args.fail_fast, mode=args.mode,
                           until=args.until, max_activations=args.max_activations,
                           allow_side_effects=not args.no_side_effects)
    except WorkflowInvalid as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except UntrustedCode as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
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
    web = create_app(app, Path(args.workflows), static)
    server = uvicorn.Server(uvicorn.Config(web, host=args.host, port=args.port, log_level="warning"))
    restart = {"requested": False}

    def request_restart() -> None:
        restart["requested"] = True
        server.should_exit = True

    web.state.restart = request_restart
    server.run()
    if restart["requested"]:
        return _relaunch()
    return 0


def _relaunch() -> int:
    """Start this same command again once the port is free (the UI's File > Restart)."""
    import os
    import subprocess
    argv = [sys.executable, "-m", "quanta", *sys.argv[1:]]
    print("QUANTA restarting...", file=sys.stderr)
    if os.name == "nt":  # exec() does not replace the process on Windows; wait for the child in the same console
        return subprocess.call(argv)
    os.execv(argv[0], argv)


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
    sp = sub.add_parser("ext", help="install and manage extensions")
    sp.add_argument("action", choices=("plan", "install", "enable", "disable", "uninstall", "lock", "packages"))
    sp.add_argument("source", nargs="?", default="", help="directory or Git URL (plan/install), or extension id")
    sp.add_argument("--ref", help="Git branch, tag or commit")
    sp.add_argument("--subdir", help="extension directory inside the source")
    sp.add_argument("--git", action="store_true", help="treat the source as a Git URL")
    sp.add_argument("--editable", action="store_true", help="load a local directory in place")
    sp.add_argument("--cascade", action="store_true", help="disable dependents too")
    sp.add_argument("--remove", nargs="+", help="packages to remove (packages action)")
    sp.add_argument("--yes", "-y", action="store_true", help="approve without prompting")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_ext)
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
    sp.add_argument("--trust", action="store_true",
                    help="trust and run the workflow's code nodes (code is not sandboxed; review it first)")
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
