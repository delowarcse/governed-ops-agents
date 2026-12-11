"""The edges: the Claude client request shape, the n8n executor, the MCP server, the docs."""

import asyncio
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from opsagents.connectors import N8nExecutor, SandboxExecutor, ToolError
from opsagents.docs_gen import index, runbook
from opsagents.model import ClaudeModel
from opsagents.tools import TOOLS

ROOT = Path(__file__).resolve().parents[1]


class _Block(SimpleNamespace):
    def to_dict(self, mode="python"):
        return dict(self.__dict__)


class _FakeAnthropic:
    def __init__(self):
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(
            stop_reason="tool_use",
            stop_details=None,
            content=[
                _Block(type="thinking", thinking="", signature="sig"),
                _Block(
                    type="tool_use", id="toolu_1", name="slack_lookup_user", input={"user_id": "U1"}
                ),
            ],
            usage=SimpleNamespace(input_tokens=120, output_tokens=30),
            model="claude-opus-5-5",
        )


def test_claude_request_shape():
    fake = _FakeAnthropic()
    tools = [TOOLS["slack_lookup_user"].to_api()]
    turn = ClaudeModel(fake).create(
        model="claude-opus-5-5", effort="medium", system="s", messages=[], tools=tools
    )
    (request,) = fake.requests
    assert request["model"] == "claude-opus-5-5"
    assert request["output_config"] == {"effort": "medium"}
    assert request["fallbacks"] == "default"
    assert "thinking" not in request and "tool_choice" not in request
    assert request["tools"][0]["strict"] is True
    # Thinking blocks are passed back untouched, so they must survive the round trip.
    assert turn.content[0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert turn.tool_uses[0]["name"] == "slack_lookup_user"
    assert (turn.input_tokens, turn.output_tokens) == (120, 30)


def test_sandbox_handles_every_tool():
    sandbox = SandboxExecutor()
    missing = [name for name in TOOLS if not hasattr(sandbox, f"_{name}")]
    assert missing == []


def test_sandbox_only_records_writes():
    sandbox = SandboxExecutor()
    sandbox.execute("linear_search_issues", {"query": "VPN Calgary"}, {})
    assert sandbox.writes == []
    sandbox.execute("slack_post_message", {"channel": "#x", "text": "y"}, {})
    assert [w["tool"] for w in sandbox.writes] == ["slack_post_message"]


@pytest.fixture
def n8n_server():
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.update(headers=dict(self.headers), body=body)
            payload = json.loads(body)
            reply = (
                {"error": "Linear rejected the team"}
                if payload["tool"] == "linear_create_issue"
                else {"ok": True}
            )
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/webhook/opsagents-tool", received
    server.shutdown()


def test_n8n_executor_signs_requests(n8n_server):
    url, received = n8n_server
    executor = N8nExecutor(url=url, secret="s3cret")
    out = executor.execute(
        "slack_post_message", {"channel": "#x", "text": "hi"}, {"tool_use_id": "toolu_9"}
    )
    assert out == {"ok": True}
    headers = {k.lower(): v for k, v in received["headers"].items()}
    expected = hmac.new(
        b"s3cret",
        headers["x-opsagents-timestamp"].encode() + b"." + received["body"],
        hashlib.sha256,
    ).hexdigest()
    assert headers["x-opsagents-signature"] == expected
    assert headers["idempotency-key"] == "toolu_9"


def test_n8n_error_becomes_tool_error(n8n_server):
    url, _ = n8n_server
    with pytest.raises(ToolError, match="Linear rejected"):
        N8nExecutor(url=url, secret="s").execute("linear_create_issue", {}, {})


def test_n8n_unreachable_becomes_tool_error():
    executor = N8nExecutor(url="http://127.0.0.1:9/none", secret="s", timeout=2)
    with pytest.raises(ToolError, match="unreachable"):
        executor.execute("slack_post_message", {}, {})


def test_mcp_server_cannot_approve():
    from opsagents.mcp_server import server

    tools = {t.name for t in asyncio.run(server.list_tools())}
    assert tools == {"list_agents", "run_agent", "get_run", "list_pending_approvals"}
    assert not any("approve" in t and "pending" not in t for t in tools)


def test_runbooks_are_up_to_date(specs):
    out = ROOT / "docs" / "agents"
    for name, spec in specs.items():
        assert (out / f"{name}.md").read_text(encoding="utf-8") == runbook(spec), name
    assert (out / "README.md").read_text(encoding="utf-8") == index(specs)
