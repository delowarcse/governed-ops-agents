# Adding an agent for a new function

The process used for the four agents here, written so another team can repeat it.

## 1. Sit with the person who does the work today

Before writing a prompt, map the work with the function lead. For each step, write down:

| Question | Example (expense review) |
|---|---|
| What starts it? | An expense is submitted |
| What do they look at? | The claim, the receipt, the category policy |
| What do they decide? | Approve, reject, or ask for more information |
| Where does the decision go? | The expense system, plus a note in #finance-ops-queue |
| What would be expensive to get wrong? | Paying a large or out-of-policy claim |
| What should a person always keep? | Payment release, policy exceptions, conduct issues |

The answers to the last two questions become approval rules and `human_keeps`.

## 2. Add any missing tools

Add tools to the catalogue in `src/opsagents/tools.py`: one system, one side effect (`read` or
`write`), and a schema with enums wherever the set of values is known. Add a sandbox handler in
`connectors.py` and a mapping in the `Map tool to API request` node of
`n8n/build_workflows.py`. Tests fail until all three exist.

Keep tools narrow. `finance_record_decision` takes a decision and a rationale; it cannot release
a payment, so no prompt can make it do so.

## 3. Write the spec

Copy an existing file in `agents/`. Start with every write tool behind an approval rule, then
remove rules only where the function lead agrees the action is cheap to undo.

## 4. Write the eval cases before tuning the prompt

Add `evals/<agent>.yaml` with cases from real (anonymised) requests: the common case, the
ambiguous case, a missing-information case, a declined-approval case and an injection case.
Assert on what the agent does (tools, arguments, approvals), not on wording.

## 5. Run and iterate

```bash
opsagents eval <agent>              # billed: runs Claude on every case
opsagents docs                      # regenerate the runbook
python n8n/build_workflows.py       # if you added a trigger workflow
pytest
```

## 6. Hand over

Walk the owner through the generated runbook in `docs/agents/<agent>.md`, show them
`opsagents approvals` and `opsagents audit`, and agree how they will request changes.
