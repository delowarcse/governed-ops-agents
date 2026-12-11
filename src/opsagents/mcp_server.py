"""MCP server: lets Claude (Desktop, Code, or another agent) use the ops agents as tools.

It can start runs, read them and list what is waiting for approval. It cannot approve
anything: approvals come only from a named person through the HTTP API (Slack buttons in
n8n), so no AI client can approve its own, or another agent's, actions.
"""

from __future__ import annotations

from dataclasses import asdict

from mcp.server.mcpserver import MCPServer

from opsagents.app import build_runtime

server = MCPServer(
    "opsagents",
    instructions=(
        "Company operations agents. Use list_agents to see what each one does, run_agent "
        "to hand it a request, and get_run to follow up. Actions that need approval wait "
        "for a person; tell the user who has to approve."
    ),
)
_runtime = None


def runtime():
    global _runtime
    if _runtime is None:
        _runtime = build_runtime()
    return _runtime


@server.tool()
def list_agents() -> list[dict]:
    """List the operations agents: what each does, who owns it and where it asks for approval."""
    return [
        {
            "name": s.name,
            "function": s.function,
            "description": s.description.strip(),
            "owner": s.owner,
            "approval_points": [r.tool for r in s.approvals],
        }
        for s in runtime().specs.values()
    ]


@server.tool()
def run_agent(agent: str, request: str, requested_by: str) -> dict:
    """Hand a request to an operations agent and return the run.

    requested_by is the work email of the person the request is for.
    """
    run = runtime().start(agent, request, actor=requested_by, source="mcp")
    return run.public()


@server.tool()
def get_run(run_id: str) -> dict:
    """Get a run's status, final answer, cost and any approvals it is waiting on."""
    run = runtime().store.get_run(run_id)
    if run is None:
        return {"error": f"no run {run_id}"}
    return run.public()


@server.tool()
def list_pending_approvals() -> list[dict]:
    """List actions waiting for a person's approval, with who can approve each one."""
    return [
        {k: v for k, v in asdict(a).items() if k in {"id", "run_id", "tool", "approvers", "reason"}}
        for a in runtime().store.pending_approvals()
    ]


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
