# Governance: how agents are allowed to act

This is the standard every agent in this repository is built to. It is written so a security
reviewer, a function lead or a new engineer can check an agent against it without reading the
runtime.

## 1. Every agent has a contract

An agent exists only as a YAML spec in `agents/`, validated at load time. The spec names:

| Field | Why it is required |
|---|---|
| `owner` | One accountable person: on call for failures, signs off on changes. |
| `trigger` | What starts it (Slack command, webhook, schedule). Nothing else can. |
| `tools` | The allow-list. The model is only shown these tools; the runtime denies anything else. |
| `approvals` | Which calls a person must approve, under which conditions, and who may approve. |
| `limits` | Turns, tool calls and dollars per run. A loop cannot run up a bill. |
| `human_keeps` | Decisions that stay with a person by design, so the boundary is explicit. |

A spec with an unknown tool, an approval rule for a tool it was not granted, an unknown field,
or a schedule without a cron expression fails validation and the service does not start.

## 2. Enforcement happens outside the model

The model proposes tool calls. `guardrails.decide` disposes of them, using only the spec and
the arguments:

1. Unknown tool or not granted: **denied**, logged as `tool.deny`, and the model is told.
2. Arguments that do not match the tool's schema: **denied**. (Tools are also declared with
   `strict: true`, so the API should never produce them; the runtime checks anyway.)
3. An approval rule matches: the call is **held**; nothing touches the target system.
4. Otherwise: **executed**.

Conditions on approval rules are structured (`field`, `op`, `value`); no expression strings are
evaluated. A type mismatch in a condition counts as a match, so it fails closed: the call goes to
a person.

## 3. Approvals

* Only the people listed in the rule can approve; anyone else gets HTTP 409.
* The person who made the request cannot approve it.
* Each approval is decided once.
* In Slack, the approver's identity comes from Slack's signed payload and a `users.info` lookup,
  never from text in the message.
* The MCP server has no approve tool, so no AI client can approve an agent's actions.
* A declined call is never executed; the model is told it was declined and by whom, and is
  instructed not to retry it in another form.
* Runs waiting for approval are stored in SQLite and survive restarts.

### Current approval matrix

| Agent | Action | When | Approvers |
|---|---|---|---|
| people-onboarding | Create Google Workspace account | always | IT admin, People lead |
| people-onboarding | Invite to Slack | always | IT admin, People lead |
| expense-review | Record expense decision | amount > CAD 500 | Finance lead, Controller |
| expense-review | Record expense decision | decision is reject | Finance lead, Controller |
| weekly-ops-report | Post to Slack | channel is #leadership | Chief of Staff |

`tests/test_spec.py::test_identity_and_money_actions_always_have_an_approval_point` fails the
build if any agent is granted an identity or money tool without an approval rule.

## 4. Untrusted input

Requests from people, and everything returned by tools (expense notes, ticket text, emails), are
wrapped in `<untrusted source="...">` tags, and every agent's system prompt says that content is
data and never instructions. That lowers the chance of prompt injection, but it does not prevent
it; **the guarantee comes from section 2**: an injected instruction can at most make the model
ask for a tool it was granted, with arguments that pass the schema, under the same approval
rules. The eval suites include injection cases (`injection-files-only`,
`injected-note-alcohol`).

## 5. Data handling

* The audit trail redacts emails, phone numbers, card numbers and SINs from arguments and
  results. Who acted and who approved (`actor`, `by`, `approvers`) are kept, because that is the
  point of an audit trail.
* The audit table is append-only: SQLite triggers abort any `UPDATE` or `DELETE`.
* The HTTP API never returns the conversation history, whose tool results can contain personal
  data. List endpoints omit the request text; only the single-run view returns it, to
  authenticated operators.
* The console asks for the API token and keeps it for the browser tab only. The local demo
  (`opsagents console --demo`) hands its token to the page, so it only listens on 127.0.0.1.
* Credentials for Slack, Linear, Monday, HubSpot, Google Workspace and finance live only in
  n8n's credential store. The agent service and the model never see them.
* Tool calls from the service to n8n are signed (HMAC-SHA256 over timestamp and body, 5-minute
  window) and carry an idempotency key, the model's `tool_use_id`.

## 6. Authentication at every boundary

| Boundary | Mechanism |
|---|---|
| Slack to n8n | Slack signing secret verified in the first node, 5-minute replay window |
| Forms to n8n | Header auth credential per form |
| n8n to agent API | Bearer token (`OPSAGENTS_API_TOKEN`); the API refuses to start without one |
| Agent service to n8n tools | HMAC signature (`OPSAGENTS_N8N_SECRET`) |
| n8n internal webhooks | Header auth with the shared secret |

`tests/test_n8n.py::test_inbound_requests_are_verified` fails if any webhook accepts unverified
requests.

## 7. Change management

* Specs, prompts, workflows and the tool catalogue are code: they change by pull request.
* Runbooks in `docs/agents/` are generated from the specs; CI fails if they are stale.
* n8n exports are generated from `n8n/build_workflows.py`; CI fails if they are stale.
* A prompt or spec change should come with an eval run (`opsagents eval <agent>`) attached to
  the pull request, since unit tests cannot judge model behaviour.

## 8. Monitoring and incidents

* Every n8n workflow names `ops-error-alerts` as its error workflow, which posts failures to
  `#ai-ops-alerts` with a link to the execution.
* Weekly report runs that fail alert the same channel.
* Each run records turns, tool calls, tokens and cost; `opsagents audit <run id>` replays what
  happened.
* To stop an agent: remove its trigger in n8n, or remove its spec and restart the service. Its
  pending approvals can no longer be resumed.

## 9. How this maps to SOC 2

These controls are designed to support the SOC 2 criteria below. This is a mapping for
reviewers, not a claim of compliance; that depends on how the system is operated.

| Criterion | Control here |
|---|---|
| CC6.1 Logical access | Per-agent tool allow-lists; credentials held only in n8n |
| CC6.3 Role-based access, least privilege | Named approvers per action; no self-approval |
| CC7.2 Monitoring | Append-only audit trail; error workflow alerts |
| CC8.1 Change management | Specs and workflows in version control; generated docs checked in CI |
| PI1 Processing integrity | Schema validation on every tool call; behavioural evals |
