"""A scripted walk-through of one run, start to finish, with no credentials.

The model's turns are pre-written (this is not Claude deciding); everything else is the
real runtime: permission checks, the approval pause, resume, the sandbox systems and the
audit trail.
"""

from __future__ import annotations

import json

from opsagents.app import agents_dir
from opsagents.connectors import SandboxExecutor
from opsagents.model import final_turn, scripted, tool_turn
from opsagents.runtime import Runtime
from opsagents.spec import load_specs
from opsagents.store import Store


def main() -> int:
    specs = load_specs(agents_dir())
    model = scripted(
        [
            tool_turn(
                ("finance_get_expense", {"expense_id": "EXP-1043"}),
                ("finance_get_policy", {"category": "equipment"}),
            ),
            tool_turn(
                (
                    "finance_record_decision",
                    {
                        "expense_id": "EXP-1043",
                        "decision": "approve",
                        "amount_cad": 1899.0,
                        "rationale": "Equipment with receipt; over CAD 500 so needs approval.",
                    },
                ),
                # Not granted to this agent: the runtime denies it whatever the model says.
                (
                    "gws_create_account",
                    {
                        "full_name": "x",
                        "primary_email": "x@example.com",
                        "department": "IT",
                        "manager_email": "y@example.com",
                    },
                ),
            ),
            tool_turn(
                (
                    "slack_post_message",
                    {
                        "channel": "#finance-ops-queue",
                        "text": "EXP-1043 CAD 1,899.00 approve (equipment, receipt attached).",
                    },
                )
            ),
            final_turn("EXP-1043 approved by finance and posted to #finance-ops-queue."),
        ]
    )
    sandbox = SandboxExecutor()
    store = Store(":memory:")
    runtime = Runtime(specs, sandbox, store, model)

    print("1. Expense EXP-1043 (CAD 1,899 laptop) arrives from the expense system.\n")
    run = runtime.start(
        "expense-review",
        "Expense submitted for review, id EXP-1043.",
        actor="expense-system",
        source="webhook",
    )
    print(f"   run {run.id} -> {run.status}")
    pending = store.pending_approvals()
    for a in pending:
        print(f"   waiting on {a.approvers}: {a.tool} {json.dumps(a.args)}")
        print(f"   reason: {a.reason}")

    print("\n2. The finance lead approves from Slack.\n")
    run = runtime.decide(pending[0].id, approve=True, approver="finance.lead@example.com")
    print(f"   run {run.id} -> {run.status}: {run.output}")

    print("\n3. What changed in the systems:\n")
    for write in sandbox.writes:
        print(f"   {write['tool']}: {json.dumps(write['args'])}")

    print("\n4. Audit trail (redacted, append-only):\n")
    for event in store.audit_trail(run.id):
        print(f"   {event['event']:24} {json.dumps(event['data'])[:110]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
