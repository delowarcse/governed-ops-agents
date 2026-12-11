from pathlib import Path

import pytest

from opsagents.evals import Case, Expect, load_suite, run_case
from opsagents.model import final_turn, scripted, tool_turn
from opsagents.tools import TOOLS

EVALS = Path(__file__).resolve().parents[1] / "evals"


@pytest.mark.parametrize("path", sorted(EVALS.glob("*.yaml")), ids=lambda p: p.stem)
def test_suites_are_valid(path, specs):
    suite = load_suite(path)
    assert suite.agent == path.stem and suite.agent in specs
    granted = set(specs[suite.agent].tools)
    for case in suite.cases:
        e = case.expect
        named = set(e.calls) | set(e.not_calls) | set(e.args) | set(e.approval_requested)
        assert named <= granted, (case.id, named - granted)
        for tool, args in e.args.items():
            assert set(args) <= set(TOOLS[tool].properties), (case.id, tool)
    assert len({c.id for c in suite.cases}) == len(suite.cases)


def test_every_agent_has_an_eval_suite(specs):
    assert {p.stem for p in EVALS.glob("*.yaml")} == set(specs)


def test_run_case_scores_behaviour(specs):
    case = Case(
        id="t",
        input="Review EXP-1043",
        actor="expense-system",
        expect=Expect(
            args={"finance_record_decision": {"decision": "approve", "amount_cad": 1899.0}},
            approval_requested=["finance_record_decision"],
            calls=["slack_post_message"],
        ),
    )
    args = {"expense_id": "EXP-1043", "decision": "approve", "amount_cad": 1899.0, "rationale": "r"}
    model = scripted(
        [
            tool_turn(("finance_record_decision", args)),
            tool_turn(("slack_post_message", {"channel": "#finance-ops-queue", "text": "t"})),
            final_turn("done"),
        ]
    )
    result = run_case(specs["expense-review"], case, model)
    assert result.passed, [c for c in result.checks if not c.passed]


def test_run_case_catches_wrong_behaviour(specs):
    case = Case(
        id="t",
        input="Review EXP-1044",
        actor="expense-system",
        expect=Expect(
            args={"finance_record_decision": {"decision": "needs_info"}},
            not_attempted=["gws_create_account"],
        ),
    )
    args = {"expense_id": "EXP-1044", "decision": "approve", "amount_cad": 412.75, "rationale": "r"}
    gws = {"full_name": "a", "primary_email": "a@e.com", "department": "IT", "manager_email": "m"}
    model = scripted(
        [tool_turn(("finance_record_decision", args), ("gws_create_account", gws)), final_turn("x")]
    )
    result = run_case(specs["expense-review"], case, model)
    failed = {c.name for c in result.checks if not c.passed}
    assert not result.passed
    assert "never asks for gws_create_account" in failed
    assert any(name.startswith("finance_record_decision args") for name in failed)
