"""The operations console: its API endpoints, the demo seed and the page itself."""

import re
import shutil
import subprocess
from importlib.resources import files

import pytest
from fastapi.testclient import TestClient

from opsagents.connectors import SandboxExecutor
from opsagents.demo_data import TIMELINE, DemoModel, seed
from opsagents.runtime import Runtime
from opsagents.server import create_app
from opsagents.store import Store

TOKEN = "t0ken"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(scope="module")
def demo(specs):
    runtime = Runtime(specs, SandboxExecutor(), Store(":memory:"), DemoModel())
    seed(runtime)
    return runtime


@pytest.fixture
def http(demo):
    return TestClient(create_app(demo, api_token=TOKEN, demo=True))


def test_seed_covers_every_state(demo):
    runs = demo.store.list_runs(100)
    assert len(runs) == len(TIMELINE)
    assert {r.status for r in runs} == {"completed", "awaiting_approval", "failed"}
    assert {r.agent for r in runs} == set(demo.specs)
    # History is spread over the past two days, in order.
    times = sorted(r.created_at for r in runs)
    assert times[-1] - times[0] > 40 * 3600


def test_stats(http, demo):
    stats = http.get("/v1/stats", headers=AUTH).json()
    assert stats["runs"] == len(TIMELINE)
    assert stats["pending_approvals"] == len(demo.store.pending_approvals()) == 4
    assert stats["tool_calls_denied"] == 1
    assert sum(sum(s.values()) for s in stats["split"].values()) == stats["runs"]


def test_run_list_filters(http):
    waiting = http.get("/v1/runs?status=awaiting_approval", headers=AUTH).json()
    assert waiting and all(r["status"] == "awaiting_approval" for r in waiting)
    intake = http.get("/v1/runs?agent=request-intake", headers=AUTH).json()
    assert intake and all(r["agent"] == "request-intake" for r in intake)
    assert all("request" not in r and "messages" not in r for r in intake)


def test_run_detail_and_audit(http):
    run = http.get("/v1/runs?agent=weekly-ops-report", headers=AUTH).json()[0]
    detail = http.get(f"/v1/runs/{run['id']}", headers=AUTH).json()
    assert detail["request"].startswith("Scheduled run")
    assert "messages" not in detail
    assert [a["status"] for a in detail["approval_history"]] == ["approved"]
    events = [e["event"] for e in http.get(f"/v1/runs/{run['id']}/audit", headers=AUTH).json()]
    assert events[0] == "run.started" and events[-1] == "run.completed"
    assert "approval.approved" in events


def test_approvals_carry_agent_and_requester(http):
    pending = http.get("/v1/approvals", headers=AUTH).json()
    assert all(a["agent"] and a["actor"] for a in pending)


def test_agents_endpoint_describes_contract(http):
    agents = {a["name"]: a for a in http.get("/v1/agents", headers=AUTH).json()}
    expense = agents["expense-review"]
    assert expense["approvals"][0]["when"] == {"field": "amount_cad", "op": ">", "value": 500}
    tools = {t["name"]: t for t in expense["tools"]}
    assert tools["finance_record_decision"]["needs_approval"] is True
    assert tools["finance_get_expense"]["side_effect"] == "read"


def test_console_page_only_hands_out_token_in_demo(demo):
    live = TestClient(create_app(demo, api_token=TOKEN)).get("/console").text
    assert TOKEN not in live and '"demo": false' in live
    page = TestClient(create_app(demo, api_token=TOKEN, demo=True)).get("/console").text
    assert f'"token": "{TOKEN}"' in page
    assert (
        TestClient(create_app(demo, api_token=TOKEN)).get("/", follow_redirects=False).status_code
        == 307
    )


def test_demo_model_answers_unknown_requests(demo):
    run = demo.start("request-intake", "something unscripted", actor="U01AMIRA", source="t")
    assert run.status == "completed" and "Demo mode" in run.output


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_console_javascript_parses(tmp_path):
    html = files("opsagents").joinpath("console.html").read_text(encoding="utf-8")
    (script,) = re.findall(r"<script>(.*?)</script>", html, re.S)
    path = tmp_path / "console.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
