"""Command line: run agents, decide approvals, serve the API and MCP server, eval, docs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from opsagents.app import agents_dir, build_runtime
from opsagents.spec import load_specs

ROOT = Path(__file__).resolve().parents[2]


def _print_run(run) -> None:
    print(json.dumps(run.public(), indent=2, default=str))


def cmd_agents(args: argparse.Namespace) -> int:
    for spec in load_specs(agents_dir()).values():
        gates = ", ".join(r.tool for r in spec.approvals) or "none"
        print(f"{spec.name:20} {spec.function:22} owner={spec.owner}  approvals: {gates}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    runtime = build_runtime(db=args.db)
    run = runtime.start(args.agent, args.text, actor=args.actor, source=args.source)
    _print_run(run)
    for approval in runtime.store.approvals_for_run(run.id):
        if approval.status == "pending":
            print(f"\nWaiting: {approval.id} {approval.tool} {json.dumps(approval.args)}")
            print(f"  approvers: {', '.join(approval.approvers)}; reason: {approval.reason}")
    return 0 if run.status in {"completed", "awaiting_approval"} else 1


def cmd_approvals(args: argparse.Namespace) -> int:
    runtime = build_runtime(db=args.db)
    pending = runtime.store.pending_approvals()
    if not pending:
        print("Nothing is waiting for approval.")
    for a in pending:
        print(f"{a.id}  run={a.run_id}  {a.tool}  {json.dumps(a.args)}")
        print(f"    approvers: {', '.join(a.approvers)}; reason: {a.reason}")
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    runtime = build_runtime(db=args.db)
    run = runtime.decide(args.id, approve=args.approve, approver=args.by, note=args.note)
    _print_run(run)
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    runtime = build_runtime(db=args.db)
    for event in runtime.store.audit_trail(args.run_id):
        print(f"{event['seq']:>5}  {event['event']:24} {json.dumps(event['data'])}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from opsagents.server import create_app

    uvicorn.run(create_app(build_runtime(db=args.db)), host=args.host, port=args.port)
    return 0


def cmd_console(args: argparse.Namespace) -> int:
    import secrets
    import webbrowser

    import uvicorn

    from opsagents.server import create_app

    if args.demo:
        from opsagents.connectors import SandboxExecutor
        from opsagents.demo_data import DemoModel, seed
        from opsagents.runtime import Runtime
        from opsagents.store import Store

        runtime = Runtime(
            load_specs(agents_dir()), SandboxExecutor(), Store(":memory:"), DemoModel()
        )
        seed(runtime)
        # The demo hands its token to the page, so it only ever listens on localhost.
        app = create_app(runtime, api_token=secrets.token_urlsafe(24), demo=True)
        host = "127.0.0.1"
    else:
        app = create_app(build_runtime(db=args.db))
        host = args.host
    url = f"http://{host}:{args.port}/console"
    print(f"Operations console: {url}")
    if args.open:
        webbrowser.open(url)
    uvicorn.run(app, host=host, port=args.port, log_level="warning")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from opsagents.mcp_server import main

    main()
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from opsagents.evals import load_suite, run_suite, to_json, to_markdown
    from opsagents.model import ClaudeModel

    specs = load_specs(agents_dir())
    names = args.agents or sorted(specs)
    model = ClaudeModel()
    results = []
    for name in names:
        suite = load_suite(ROOT / "evals" / f"{name}.yaml")
        result = run_suite(specs[name], suite, model)
        print(f"{name}: {result.passed}/{len(result.results)}")
        for r in result.results:
            for c in r.checks:
                if not c.passed:
                    print(f"  FAIL {r.case}: {c.name} ({c.detail[:160]})")
        results.append(result)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.md").write_text(to_markdown(results, specs[names[0]].model), encoding="utf-8")
    (out / "results.json").write_text(to_json(results), encoding="utf-8")
    print(f"Wrote {out / 'results.md'}")
    return 0


def cmd_docs(args: argparse.Namespace) -> int:
    from opsagents.docs_gen import index, runbook, write_docs

    specs = load_specs(agents_dir())
    out = Path(args.out)
    if args.check:
        stale = [
            n
            for n, s in specs.items()
            if (out / f"{n}.md").read_text(encoding="utf-8") != runbook(s)
        ]
        if (out / "README.md").read_text(encoding="utf-8") != index(specs):
            stale.append("README")
        if stale:
            print(f"Runbooks out of date: {stale}. Run `opsagents docs`.")
            return 1
        print("Runbooks are up to date.")
        return 0
    for path in write_docs(specs, out):
        print(f"wrote {path}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from opsagents.demo import main

    return main()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opsagents", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        p.set_defaults(func=func)
        p.add_argument("--db", default=None, help="SQLite path (default: $OPSAGENTS_DB)")
        return p

    add("agents", cmd_agents, "list agents")
    p = add("run", cmd_run, "start a run")
    p.add_argument("agent")
    p.add_argument("text")
    p.add_argument("--actor", required=True, help="Slack user id or work email of the requester")
    p.add_argument("--source", default="cli")
    add("approvals", cmd_approvals, "list pending approvals")
    for name, approve in (("approve", True), ("decline", False)):
        p = add(name, cmd_decide, f"{name} a pending action")
        p.add_argument("id")
        p.add_argument("--by", required=True, help="approver's work email")
        p.add_argument("--note", default="")
        p.set_defaults(approve=approve)
    p = add("audit", cmd_audit, "print the audit trail")
    p.add_argument("run_id", nargs="?")
    p = add("serve", cmd_serve, "serve the HTTP API")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p = add("console", cmd_console, "serve the API and the operations console")
    p.add_argument("--demo", action="store_true", help="seeded sandbox, no credentials needed")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--open", action="store_true", help="open it in the browser")
    add("mcp", cmd_mcp, "serve the MCP server on stdio")
    p = add("eval", cmd_eval, "run behavioural evals against Claude (billed)")
    p.add_argument("agents", nargs="*")
    p.add_argument("--out", default=str(ROOT / "evals" / "results"))
    p = add("docs", cmd_docs, "generate runbooks from specs")
    p.add_argument("--out", default=str(ROOT / "docs" / "agents"))
    p.add_argument("--check", action="store_true", help="fail if runbooks are stale")
    add("demo", cmd_demo, "scripted end-to-end demo, no credentials needed")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
