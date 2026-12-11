import pytest
import yaml
from pydantic import ValidationError

from opsagents.spec import AgentSpec, Condition, load_specs

BASE = {
    "name": "demo-agent",
    "function": "Ops",
    "description": "d",
    "owner": "owner@example.com",
    "trigger": {"type": "manual", "source": "cli"},
    "tools": ["slack_post_message"],
    "system_prompt": "p",
}


def test_shipped_specs_load(specs):
    assert set(specs) == {
        "request-intake",
        "people-onboarding",
        "expense-review",
        "weekly-ops-report",
    }


def test_every_agent_has_owner_trigger_and_limits(specs):
    for spec in specs.values():
        assert "@" in spec.owner
        assert spec.trigger.source
        assert spec.limits.max_cost_usd <= 1.0


def test_identity_and_money_actions_always_have_an_approval_point(specs):
    sensitive = {"gws_create_account", "slack_invite_user", "finance_record_decision"}
    for spec in specs.values():
        for tool in sensitive & set(spec.tools):
            assert any(r.tool == tool for r in spec.approvals), (spec.name, tool)


def test_unknown_tool_rejected():
    with pytest.raises(ValidationError, match="unknown tools"):
        AgentSpec.model_validate({**BASE, "tools": ["delete_everything"]})


def test_approval_for_ungranted_tool_rejected():
    rule = {"tool": "gws_create_account", "approvers": ["a@example.com"], "reason": "r"}
    with pytest.raises(ValidationError, match="not granted"):
        AgentSpec.model_validate({**BASE, "approvals": [rule]})


def test_schedule_needs_cron():
    with pytest.raises(ValidationError, match="cron"):
        AgentSpec.model_validate({**BASE, "trigger": {"type": "schedule", "source": "n8n"}})


def test_unknown_field_rejected():
    with pytest.raises(ValidationError):
        AgentSpec.model_validate({**BASE, "auto_approve_everything": True})


def test_file_name_must_match_agent_name(tmp_path):
    (tmp_path / "other.yaml").write_text(yaml.safe_dump(BASE))
    with pytest.raises(ValueError, match="must be named"):
        load_specs(tmp_path)


@pytest.mark.parametrize(
    ("op", "value", "actual", "expected"),
    [
        (">", 500, 501, True),
        (">", 500, 500, False),
        ("==", "reject", "reject", True),
        ("in", ["a", "b"], "b", True),
        ("not_in", ["a"], "b", True),
    ],
)
def test_condition(op, value, actual, expected):
    assert Condition(field="x", op=op, value=value).matches({"x": actual}) is expected


def test_condition_type_mismatch_fails_closed():
    # "1000" > 500 raises TypeError; that must count as a match, so the call needs approval.
    assert Condition(field="amount", op=">", value=500).matches({"amount": "1000"})
