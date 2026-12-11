"""Generate the n8n workflow exports in n8n/workflows/.

The workflows are written as code so the shared pieces (Slack signature checks, the HMAC
check on tool calls, the authenticated call to the agent API) are defined once and stay
identical in every workflow. Run `python n8n/build_workflows.py` after editing; CI checks
the exports are current.

Environment variables the workflows read (set them on the n8n instance):
  OPSAGENTS_API_URL, OPSAGENTS_API_TOKEN   the agent service
  OPSAGENTS_N8N_SECRET                     shared secret for signed tool calls
  N8N_WEBHOOK_BASE                         this n8n instance's public URL
  SLACK_SIGNING_SECRET, SLACK_APPROVALS_CHANNEL, SLACK_ALERTS_CHANNEL
  LINEAR_TEAM_IDS, MONDAY_BOARD_IDS        JSON maps, e.g. {"IT": "<team uuid>"}
  FINANCE_API_URL                          the expense system's internal API
  SLACK_TEAM_ID                            for admin.users.invite (Enterprise Grid)
Credentials (create in n8n, names must match): "Slack Bot", "Linear API", "Monday API",
"HubSpot Private App", "Google Workspace Admin", "Finance API", "people-onboarding form
secret", "expense-review form secret", and "opsagents internal (X-Opsagents-Internal)"
(header auth whose value equals OPSAGENTS_N8N_SECRET).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

OUT = Path(__file__).parent / "workflows"
API = "={{ $env.OPSAGENTS_API_URL }}"


class Workflow:
    def __init__(self, name: str, tags: list[str]) -> None:
        self.name = name
        self.tags = tags
        self.nodes: list[dict[str, Any]] = []
        self.connections: dict[str, Any] = {}
        self._x = 0

    def node(
        self,
        name: str,
        type_: str,
        version: float,
        parameters: dict[str, Any],
        *,
        credentials: dict[str, str] | None = None,
        row: int = 0,
        notes: str = "",
        **extra: Any,
    ) -> str:
        self._x += 240
        node: dict[str, Any] = {
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.name}/{name}")),
            "name": name,
            "type": type_,
            "typeVersion": version,
            "position": [self._x, row * 200],
            "parameters": parameters,
        }
        if credentials:
            node["credentials"] = {k: {"name": v} for k, v in credentials.items()}
        if notes:
            node["notes"] = notes
            node["notesInFlow"] = True
        node.update(extra)
        self.nodes.append(node)
        return name

    def link(self, src: str, dst: str, output: int = 0) -> None:
        outputs = self.connections.setdefault(src, {"main": []})["main"]
        while len(outputs) <= output:
            outputs.append([])
        outputs[output].append({"node": dst, "type": "main", "index": 0})

    def chain(self, *names: str) -> None:
        for a, b in zip(names, names[1:], strict=False):
            self.link(a, b)

    def export(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "nodes": self.nodes,
            "connections": self.connections,
            "settings": {
                "executionOrder": "v1",
                "saveManualExecutions": True,
                "errorWorkflow": "ops-error-alerts",
                "timezone": "America/Edmonton",
            },
            "tags": [{"name": t} for t in self.tags],
            "pinData": {},
            "active": False,
        }


# Shared building blocks ------------------------------------------------------------

VERIFY_SLACK = r"""// Reject anything not signed by Slack, and replays older than 5 minutes.
const crypto = require('crypto');
const item = $input.first();
const h = item.json.headers;
const ts = h['x-slack-request-timestamp'];
const sig = h['x-slack-signature'] || '';
if (!ts || Math.abs(Date.now() / 1000 - Number(ts)) > 300) {
  throw new Error('Slack timestamp missing or stale');
}
const raw = Buffer.from(item.binary.data.data, 'base64').toString('utf8');
const mine = 'v0=' + crypto.createHmac('sha256', $env.SLACK_SIGNING_SECRET)
  .update(`v0:${ts}:${raw}`).digest('hex');
if (mine.length !== sig.length || !crypto.timingSafeEqual(Buffer.from(mine), Buffer.from(sig))) {
  throw new Error('Bad Slack signature');
}
return [{ json: item.json.body }];
"""

VERIFY_TOOL_CALL = r"""// Accept only tool calls signed by the agent service (see N8nExecutor.sign).
const crypto = require('crypto');
const item = $input.first();
const h = item.json.headers;
const ts = h['x-opsagents-timestamp'];
const sig = h['x-opsagents-signature'] || '';
if (!ts || Math.abs(Date.now() / 1000 - Number(ts)) > 300) {
  throw new Error('timestamp missing or stale');
}
const raw = Buffer.from(item.binary.data.data, 'base64').toString('utf8');
const mine = crypto.createHmac('sha256', $env.OPSAGENTS_N8N_SECRET)
  .update(`${ts}.${raw}`).digest('hex');
if (mine.length !== sig.length || !crypto.timingSafeEqual(Buffer.from(mine), Buffer.from(sig))) {
  throw new Error('bad signature');
}
return [{ json: JSON.parse(raw) }];
"""


def webhook(
    wf: Workflow, name: str, path: str, *, raw: bool, respond: str, header_auth: str | None = None
) -> str:
    params: dict[str, Any] = {"httpMethod": "POST", "path": path, "responseMode": respond}
    credentials = None
    if header_auth:
        params["authentication"] = "headerAuth"
        credentials = {"httpHeaderAuth": header_auth}
    params["options"] = {"rawBody": raw}
    return wf.node(
        name,
        "n8n-nodes-base.webhook",
        2,
        params,
        credentials=credentials,
        webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, path)),
    )


def code(wf: Workflow, name: str, js: str, **kw: Any) -> str:
    return wf.node(name, "n8n-nodes-base.code", 2, {"jsCode": js}, **kw)


def respond(wf: Workflow, name: str, body: str, **kw: Any) -> str:
    return wf.node(
        name,
        "n8n-nodes-base.respondToWebhook",
        1.1,
        {"respondWith": "json", "responseBody": body, "options": {}},
        **kw,
    )


def http(
    wf: Workflow,
    name: str,
    method: str,
    url: str,
    body: str | None = None,
    *,
    agent_api: bool = False,
    credential: tuple[str, str] | None = None,
    **kw: Any,
) -> str:
    params: dict[str, Any] = {"method": method, "url": url, "options": {"timeout": 300000}}
    if body is not None:
        params.update(sendBody=True, specifyBody="json", jsonBody=body)
    credentials = None
    if agent_api:
        params.update(
            sendHeaders=True,
            headerParameters={
                "parameters": [
                    {"name": "Authorization", "value": "=Bearer {{ $env.OPSAGENTS_API_TOKEN }}"}
                ]
            },
        )
    if credential:
        kind, cred_name = credential
        params.update(authentication="predefinedCredentialType", nodeCredentialType=kind)
        credentials = {kind: cred_name}
    return wf.node(name, "n8n-nodes-base.httpRequest", 4.2, params, credentials=credentials, **kw)


def if_status(wf: Workflow, name: str, status: str, **kw: Any) -> str:
    return wf.node(
        name,
        "n8n-nodes-base.if",
        2,
        {
            "conditions": {
                "options": {"caseSensitive": True, "typeValidation": "strict"},
                "conditions": [
                    {
                        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{wf.name}/{name}")),
                        "leftValue": "={{ $json.status }}",
                        "rightValue": status,
                        "operator": {"type": "string", "operation": "equals"},
                    }
                ],
                "combinator": "and",
            },
            "options": {},
        },
        **kw,
    )


def post_approvals(wf: Workflow, name: str, **kw: Any) -> str:
    """Hand a run to the shared approval-request workflow."""
    node = http(
        wf,
        name,
        "POST",
        "={{ $env.N8N_WEBHOOK_BASE }}/webhook/ops-post-approvals",
        "={{ JSON.stringify($json) }}",
        **kw,
    )
    wf.nodes[-1]["parameters"].update(
        sendHeaders=True,
        headerParameters={
            "parameters": [
                {"name": "X-Opsagents-Internal", "value": "={{ $env.OPSAGENTS_N8N_SECRET }}"}
            ]
        },
    )
    return node


SLACK = ("slackApi", "Slack Bot")


# Workflows ------------------------------------------------------------------------


def intake() -> Workflow:
    wf = Workflow("ops-intake-slack", ["ai-ops", "operations"])
    a = webhook(wf, "Slack /ops command", "ops-intake", raw=True, respond="responseNode")
    b = code(wf, "Verify Slack signature", VERIFY_SLACK)
    c = respond(
        wf,
        "Ack within 3s",
        '={{ JSON.stringify({response_type: "ephemeral", text: "Got it, filing your request..."}) }}',
        notes="Slack needs an answer within 3 seconds; the run continues after this.",
    )
    d = http(
        wf,
        "Start request-intake run",
        "POST",
        f"{API}/v1/runs",
        '={{ JSON.stringify({agent: "request-intake", text: $json.text, '
        'actor: $json.user_id, source: "slack:/ops"}) }}',
        agent_api=True,
    )
    e = if_status(wf, "Waiting on a person?", "awaiting_approval")
    f = post_approvals(wf, "Request approval in Slack", row=-1)
    g = http(
        wf,
        "Reply to requester",
        "POST",
        "={{ $('Verify Slack signature').item.json.response_url }}",
        '={{ JSON.stringify({response_type: "ephemeral", '
        'text: $json.output || ("Could not complete: " + $json.error)}) }}',
        row=1,
    )
    wf.chain(a, b, c, d, e)
    wf.link(e, f, 0)
    wf.link(e, g, 1)
    return wf


def form_triggers() -> Workflow:
    wf = Workflow("ops-form-triggers", ["ai-ops", "people", "finance"])
    for row, (path, agent, text) in enumerate(
        [
            (
                "people-onboarding",
                "people-onboarding",
                "New hire: {{ $json.body.full_name }}, {{ $json.body.role }}, "
                "{{ $json.body.team }} team, manager {{ $json.body.manager_email }}, "
                "starts {{ $json.body.start_date }}.",
            ),
            (
                "expense-submitted",
                "expense-review",
                "Expense submitted for review, id {{ $json.body.expense_id }}.",
            ),
        ]
    ):
        wf._x = 0
        hook = wf.node(
            f"{agent} webhook",
            "n8n-nodes-base.webhook",
            2,
            {
                "httpMethod": "POST",
                "path": path,
                "authentication": "headerAuth",
                "responseMode": "onReceived",
                "options": {},
            },
            credentials={"httpHeaderAuth": f"{agent} form secret"},
            row=row * 2,
            webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, path)),
        )
        start = http(
            wf,
            f"Start {agent} run",
            "POST",
            f"{API}/v1/runs",
            "={{ JSON.stringify({agent: '"
            + agent
            + "', text: `"
            + text.replace("{{ ", "${").replace(" }}", "}")
            + "`, actor: $json.body.submitted_by, source: 'form:"
            + path
            + "'}) }}",
            agent_api=True,
            row=row * 2,
        )
        check = if_status(wf, f"{agent}: waiting on a person?", "awaiting_approval", row=row * 2)
        ask = post_approvals(wf, f"{agent}: request approval", row=row * 2)
        wf.chain(hook, start, check)
        wf.link(check, ask, 0)
    return wf


def weekly_report() -> Workflow:
    wf = Workflow("ops-weekly-report-schedule", ["ai-ops", "reporting"])
    a = wf.node(
        "Mondays 08:00",
        "n8n-nodes-base.scheduleTrigger",
        1.2,
        {"rule": {"interval": [{"field": "weeks", "triggerAtDay": [1], "triggerAtHour": 8}]}},
    )
    b = http(
        wf,
        "Start weekly-ops-report run",
        "POST",
        f"{API}/v1/runs",
        '={{ JSON.stringify({agent: "weekly-ops-report", '
        'text: "Scheduled run. Write this week\'s operations report.", '
        'actor: "scheduler", source: "n8n:schedule"}) }}',
        agent_api=True,
    )
    c = if_status(wf, "Draft ready for review?", "awaiting_approval")
    d = post_approvals(wf, "Ask chief of staff to approve", row=-1)
    e = http(
        wf,
        "Alert: report run failed",
        "POST",
        "https://slack.com/api/chat.postMessage",
        "={{ JSON.stringify({channel: $env.SLACK_ALERTS_CHANNEL, "
        'text: `weekly-ops-report ${$json.status}: ${$json.error || "no draft"} (${$json.id})`}) }}',
        credential=SLACK,
        row=1,
    )
    wf.chain(a, b, c)
    wf.link(c, d, 0)
    wf.link(c, e, 1)
    return wf


POST_APPROVALS_JS = r"""// One Slack message per pending approval, with Approve / Decline buttons.
const run = $input.first().json.body;
return (run.approvals || []).map(a => ({ json: {
  channel: $env.SLACK_APPROVALS_CHANNEL,
  text: `${run.agent} wants to run ${a.tool}`,
  blocks: [
    { type: 'section', text: { type: 'mrkdwn', text:
      `*${run.agent}* wants to run \`${a.tool}\`\n>${a.reason}\n` +
      `Run \`${run.id}\` requested by ${run.actor}. Approvers: ${a.approvers.join(', ')}` } },
    { type: 'section', text: { type: 'mrkdwn', text:
      '```' + JSON.stringify(a.args, null, 2).slice(0, 2800) + '```' } },
    { type: 'actions', elements: [
      { type: 'button', style: 'primary', action_id: 'approve', value: a.id,
        text: { type: 'plain_text', text: 'Approve' } },
      { type: 'button', style: 'danger', action_id: 'decline', value: a.id,
        text: { type: 'plain_text', text: 'Decline' } },
    ] },
  ],
} }));
"""


def post_approvals_workflow() -> Workflow:
    wf = Workflow("ops-post-approvals", ["ai-ops", "governance", "shared"])
    a = webhook(
        wf,
        "Run waiting on approval",
        "ops-post-approvals",
        raw=False,
        respond="onReceived",
        header_auth="opsagents internal (X-Opsagents-Internal)",
    )
    b = code(wf, "Build approval messages", POST_APPROVALS_JS)
    c = http(
        wf,
        "Post to approvals channel",
        "POST",
        "https://slack.com/api/chat.postMessage",
        "={{ JSON.stringify($json) }}",
        credential=SLACK,
    )
    wf.chain(a, b, c)
    return wf


PARSE_ACTION_JS = r"""// Slack sends the button press as form field `payload`.
const p = JSON.parse($input.first().json.payload);
const action = p.actions[0];
return [{ json: {
  approval_id: action.value,
  approve: action.action_id === 'approve',
  slack_user: p.user.id,
  channel: p.channel.id,
  ts: p.message.ts,
} }];
"""


def approval_callback() -> Workflow:
    wf = Workflow("ops-approval-callback", ["ai-ops", "governance"])
    a = webhook(wf, "Slack button press", "ops-approval", raw=True, respond="responseNode")
    b = code(wf, "Verify Slack signature", VERIFY_SLACK)
    c = code(wf, "Read the decision", PARSE_ACTION_JS)
    d = respond(wf, "Ack Slack", "={{ JSON.stringify({}) }}")
    e = http(
        wf,
        "Who pressed it (verified by Slack)",
        "GET",
        "=https://slack.com/api/users.info?user={{ $json.slack_user }}",
        credential=SLACK,
        notes="The approver is the Slack-verified user, never a value from the message.",
    )
    f = http(
        wf,
        "Record decision",
        "POST",
        f"{API}/v1/approvals/{{{{ $('Read the decision').item.json.approval_id }}}}/decision",
        "={{ JSON.stringify({approve: $('Read the decision').item.json.approve, "
        "approver: $json.user.profile.email}) }}",
        agent_api=True,
        onError="continueRegularOutput",
        notes="409 = not a named approver, the requester, or already decided.",
    )
    g = http(
        wf,
        "Update the Slack message",
        "POST",
        "https://slack.com/api/chat.update",
        "={{ JSON.stringify({channel: $('Read the decision').item.json.channel, "
        "ts: $('Read the decision').item.json.ts, blocks: [], text: $json.error "
        "? `Not recorded: ${$json.error.message || $json.error}` "
        ": `${$('Read the decision').item.json.approve ? 'Approved' : 'Declined'} by "
        "${$('Who pressed it (verified by Slack)').item.json.user.profile.email}. "
        "Run ${$json.id} is now ${$json.status}.`}) }}",
        credential=SLACK,
    )
    wf.chain(a, b, c, d, e, f, g)
    return wf


MAP_TOOL_JS = r"""// Translate one agent tool call into the API request for the system that owns it.
const { tool, args, context } = $input.first().json;
const teams = JSON.parse($env.LINEAR_TEAM_IDS || '{}');
const boards = JSON.parse($env.MONDAY_BOARD_IDS || '{}');
const gql = (query, variables) => ({ query, variables });
const linear = 'https://api.linear.app/graphql';
const monday = 'https://api.monday.com/v2';
const R = {
  linear_search_issues: ['linear', 'POST', linear, gql(
    'query($q:String!){searchIssues(term:$q,first:5,filter:{state:{type:{nin:["completed","canceled"]}}}){nodes{identifier title team{name} state{name}}}}',
    { q: args.query })],
  linear_create_issue: ['linear', 'POST', linear, gql(
    'mutation($i:IssueCreateInput!){issueCreate(input:$i){issue{identifier url}}}',
    { i: { teamId: teams[args.team], title: args.title, description: args.description,
           priority: args.priority } })],
  linear_list_issues: ['linear', 'POST', linear, gql(
    'query($t:ID!,$f:IssueFilter){team(id:$t){issues(filter:$f,first:100){nodes{identifier title state{name}}}}}',
    { t: teams[args.team], f: args.state === 'open'
        ? { state: { type: { nin: ['completed', 'canceled'] } } }
        : { completedAt: { gt: '-P7D' } } })],
  monday_create_item: ['monday', 'POST', monday, gql(
    'mutation($b:ID!,$n:String!,$c:JSON!){create_item(board_id:$b,item_name:$n,column_values:$c){id}}',
    { b: boards[args.board], n: args.name, c: JSON.stringify({
        email: { email: args.assignee_email, text: args.assignee_email },
        date: { date: args.due_date } }) })],
  monday_board_summary: ['monday', 'POST', monday, gql(
    'query($b:[ID!]){boards(ids:$b){items_page(limit:500){items{state column_values(ids:["status","date"]){id text}}}}}',
    { b: [boards[args.board]] })],
  hubspot_pipeline_summary: ['hubspot', 'POST', 'https://api.hubapi.com/crm/v3/objects/deals/search', {
    filterGroups: [{ filters: [{ propertyName: 'createdate', operator: 'GTE',
      value: String(Date.now() - args.days * 864e5) }] }],
    properties: ['dealstage', 'amount', 'hs_is_closed_won', 'hs_is_closed'], limit: 100 }],
  slack_lookup_user: ['slack', 'GET', `https://slack.com/api/users.info?user=${encodeURIComponent(args.user_id)}`, null],
  slack_post_message: ['slack', 'POST', 'https://slack.com/api/chat.postMessage',
    { channel: args.channel, text: args.text }],
  slack_invite_user: ['slack', 'POST', 'https://slack.com/api/admin.users.invite',
    { email: args.email, channel_ids: args.channels.join(','), team_id: $env.SLACK_TEAM_ID }],
  gws_lookup_user: ['gws', 'GET', `https://admin.googleapis.com/admin/directory/v1/users/${encodeURIComponent(args.email)}`, null],
  gws_create_account: ['gws', 'POST', 'https://admin.googleapis.com/admin/directory/v1/users', {
    primaryEmail: args.primary_email,
    name: { givenName: args.full_name.split(' ')[0], familyName: args.full_name.split(' ').slice(1).join(' ') },
    orgUnitPath: `/${args.department}`,
    password: require('crypto').randomBytes(24).toString('base64url'),
    changePasswordAtNextLogin: true,
    relations: [{ type: 'manager', value: args.manager_email }] }],
  finance_get_expense: ['finance', 'GET', `${$env.FINANCE_API_URL}/expenses/${encodeURIComponent(args.expense_id)}`, null],
  finance_get_policy: ['finance', 'GET', `${$env.FINANCE_API_URL}/policy/${args.category}`, null],
  finance_record_decision: ['finance', 'POST', `${$env.FINANCE_API_URL}/expenses/${encodeURIComponent(args.expense_id)}/decisions`,
    { ...args, decided_by: 'opsagents', run_id: context.run_id }],
};
if (!R[tool]) throw new Error(`no mapping for ${tool}`);
const [system, method, url, body] = R[tool];
return [{ json: { tool, system, method, url, body, idempotency_key: context.tool_use_id } }];
"""

CREDENTIALS = {
    "linear": ("linearApi", "Linear API"),
    "monday": ("mondayComApi", "Monday API"),
    "hubspot": ("hubspotAppToken", "HubSpot Private App"),
    "slack": SLACK,
    "gws": ("googleOAuth2Api", "Google Workspace Admin"),
    "finance": ("httpHeaderAuth", "Finance API"),
}


def tool_executor() -> Workflow:
    wf = Workflow("ops-tool-executor", ["ai-ops", "integrations"])
    a = webhook(
        wf, "Tool call from agent service", "opsagents-tool", raw=True, respond="responseNode"
    )
    b = code(wf, "Verify HMAC signature", VERIFY_TOOL_CALL)
    c = code(wf, "Map tool to API request", MAP_TOOL_JS)
    systems = list(CREDENTIALS)
    d = wf.node(
        "Route by system",
        "n8n-nodes-base.switch",
        3,
        {
            "rules": {
                "values": [
                    {
                        "conditions": {
                            "options": {"caseSensitive": True, "typeValidation": "strict"},
                            "conditions": [
                                {
                                    "leftValue": "={{ $json.system }}",
                                    "rightValue": s,
                                    "operator": {"type": "string", "operation": "equals"},
                                }
                            ],
                            "combinator": "and",
                        },
                        "renameOutput": True,
                        "outputKey": s,
                    }
                    for s in systems
                ]
            },
            "options": {},
        },
    )
    wf.chain(a, b, c, d)
    done = respond(
        wf,
        "Return result to agent",
        "={{ JSON.stringify($json) }}",
        notes="Errors return {error: ...}; the agent sees them as a failed tool call.",
    )
    for i, system in enumerate(systems):
        kind, cred = CREDENTIALS[system]
        wf._x = 960
        node = wf.node(
            f"Call {system}",
            "n8n-nodes-base.httpRequest",
            4.2,
            {
                "method": "={{ $json.method }}",
                "url": "={{ $json.url }}",
                "authentication": (
                    "genericCredentialType" if system == "finance" else "predefinedCredentialType"
                ),
                **(
                    {"genericAuthType": "httpHeaderAuth"}
                    if system == "finance"
                    else {"nodeCredentialType": kind}
                ),
                "sendHeaders": True,
                "headerParameters": {
                    "parameters": [
                        {"name": "Idempotency-Key", "value": "={{ $json.idempotency_key }}"}
                    ]
                },
                "sendBody": "={{ $json.method === 'POST' }}",
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify($json.body) }}",
                "options": {"timeout": 30000},
            },
            credentials={kind: cred},
            row=i - 2,
            onError="continueErrorOutput",
            retryOnFail=True,
            maxTries=3,
            waitBetweenTries=2000,
        )
        wf.link(d, node, i)
        wf.link(node, done, 0)
        wf.link(node, done, 1)
    return wf


def error_alerts() -> Workflow:
    wf = Workflow("ops-error-alerts", ["ai-ops", "monitoring"])
    a = wf.node("Any workflow fails", "n8n-nodes-base.errorTrigger", 1, {})
    b = http(
        wf,
        "Alert #ai-ops-alerts",
        "POST",
        "https://slack.com/api/chat.postMessage",
        "={{ JSON.stringify({channel: $env.SLACK_ALERTS_CHANNEL, text: "
        '`:rotating_light: ${$json.workflow.name} failed at "${$json.execution.lastNodeExecuted}": '
        "${$json.execution.error.message}\\n${$json.execution.url}`}) }}",
        credential=SLACK,
    )
    wf.chain(a, b)
    return wf


ALL = [
    intake,
    form_triggers,
    weekly_report,
    post_approvals_workflow,
    approval_callback,
    tool_executor,
    error_alerts,
]


def render() -> dict[str, str]:
    return {
        f"{wf.name}.json": json.dumps(wf.export(), indent=2, ensure_ascii=False) + "\n"
        for wf in (build() for build in ALL)
    }


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, text in render().items():
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote n8n/workflows/{name}")


if __name__ == "__main__":
    main()
