import pytest
from fastapi.testclient import TestClient

from opsagents.model import final_turn, tool_turn
from opsagents.server import create_app

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RECORD = {
    "expense_id": "EXP-1043",
    "decision": "approve",
    "amount_cad": 1899.0,
    "rationale": "ok",
}


@pytest.fixture
def client(make_runtime):
    runtime, sandbox, store, _ = make_runtime(
        [tool_turn(("finance_record_decision", RECORD)), final_turn("Approved EXP-1043.")]
    )
    return TestClient(create_app(runtime, api_token=TOKEN)), sandbox


def test_needs_token(client):
    http, _ = client
    assert http.get("/v1/agents").status_code == 401
    assert http.get("/v1/agents", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert http.get("/healthz").status_code == 200


def test_refuses_to_start_without_token(make_runtime, monkeypatch):
    monkeypatch.delenv("OPSAGENTS_API_TOKEN", raising=False)
    runtime, *_ = make_runtime([])
    with pytest.raises(RuntimeError, match="OPSAGENTS_API_TOKEN"):
        create_app(runtime)


def test_full_approval_flow_over_http(client):
    http, sandbox = client
    body = {"agent": "expense-review", "text": "Review EXP-1043", "actor": "expense-system"}
    run = http.post("/v1/runs", json=body, headers=AUTH).json()
    assert run["status"] == "awaiting_approval"
    (approval,) = run["approvals"]
    assert approval["tool"] == "finance_record_decision"
    assert "messages" not in run and "input_text" not in run

    listed = http.get("/v1/approvals", headers=AUTH).json()
    assert [a["id"] for a in listed] == [approval["id"]]

    wrong = http.post(
        f"/v1/approvals/{approval['id']}/decision",
        json={"approve": True, "approver": "intern@example.com"},
        headers=AUTH,
    )
    assert wrong.status_code == 409

    done = http.post(
        f"/v1/approvals/{approval['id']}/decision",
        json={"approve": True, "approver": "finance.lead@example.com"},
        headers=AUTH,
    ).json()
    assert done["status"] == "completed" and done["output"] == "Approved EXP-1043."
    assert len(sandbox.writes) == 1
    assert http.get(f"/v1/runs/{run['id']}", headers=AUTH).json()["status"] == "completed"


def test_unknown_agent_is_404(client):
    http, _ = client
    body = {"agent": "nope", "text": "x", "actor": "a"}
    assert http.post("/v1/runs", json=body, headers=AUTH).status_code == 404
