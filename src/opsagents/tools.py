"""The tool catalogue shared by every agent.

A tool is declared once, with its system, its side effect and a strict JSON schema. Agents
are granted tools by name in their spec; an agent never sees a tool it was not granted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

TEAMS = ["IT", "Engineering", "Ops", "Finance", "People"]
BOARDS = ["onboarding", "ops_requests", "facilities"]
EXPENSE_CATEGORIES = ["travel", "meals", "software", "equipment", "training", "other"]


@dataclass(frozen=True)
class Tool:
    name: str
    system: Literal["linear", "monday", "hubspot", "slack", "gws", "finance"]
    side_effect: Literal["read", "write"]
    description: str
    properties: dict[str, Any]

    @property
    def input_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": self.properties,
            "required": list(self.properties),
            "additionalProperties": False,
        }

    def to_api(self) -> dict[str, Any]:
        """The definition sent to the Claude API. strict=True keeps inputs schema-valid."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "strict": True,
        }


def _s(description: str, **extra: Any) -> dict[str, Any]:
    return {"type": "string", "description": description, **extra}


_CATALOGUE = [
    # Linear: engineering, IT and ops tickets
    Tool(
        "linear_search_issues",
        "linear",
        "read",
        "Search open Linear issues by keywords. Use it to find duplicates before creating an "
        "issue. Returns up to 5 matches with id, team, title and state.",
        {"query": _s("Keywords to search for.")},
    ),
    Tool(
        "linear_create_issue",
        "linear",
        "write",
        "Create an issue in Linear for the team that owns the work. Returns the issue id and URL.",
        {
            "team": _s("Owning team.", enum=TEAMS),
            "title": _s("Short imperative title, at most 80 characters."),
            "description": _s("What is needed, who asked, and any deadline. Markdown."),
            "priority": {
                "type": "integer",
                "enum": [1, 2, 3, 4],
                "description": "1 urgent, 2 high, 3 normal, 4 low.",
            },
        },
    ),
    Tool(
        "linear_list_issues",
        "linear",
        "read",
        "List a team's Linear issues: either all open ones or those completed in the last 7 days.",
        {
            "team": _s("Team.", enum=TEAMS),
            "state": _s("Which issues.", enum=["open", "done_last_7_days"]),
        },
    ),
    # Monday: checklists and boards owned by the business teams
    Tool(
        "monday_create_item",
        "monday",
        "write",
        "Create an item on a Monday board, assigned to a person, with a due date.",
        {
            "board": _s("Board.", enum=BOARDS),
            "name": _s("Item name."),
            "assignee_email": _s("Work email of the person who owns the item."),
            "due_date": _s("Due date, YYYY-MM-DD."),
        },
    ),
    Tool(
        "monday_board_summary",
        "monday",
        "read",
        "Counts of items on a Monday board by status, plus overdue items.",
        {"board": _s("Board.", enum=BOARDS)},
    ),
    # HubSpot: commercial pipeline, read only
    Tool(
        "hubspot_pipeline_summary",
        "hubspot",
        "read",
        "Summary of the HubSpot sales pipeline over a period: deals created, won, lost, and "
        "open pipeline value by stage, in CAD.",
        {"days": {"type": "integer", "enum": [7, 30, 90], "description": "Lookback period."}},
    ),
    # Slack
    Tool(
        "slack_lookup_user",
        "slack",
        "read",
        "Look up a Slack user by id: name, title, team and work email.",
        {"user_id": _s("Slack user id, e.g. U024BE7LH.")},
    ),
    Tool(
        "slack_post_message",
        "slack",
        "write",
        "Post a message to a Slack channel or to a user by id (direct message).",
        {
            "channel": _s("Channel name with #, or a user id for a direct message."),
            "text": _s("Message text, Slack mrkdwn."),
        },
    ),
    Tool(
        "slack_invite_user",
        "slack",
        "write",
        "Invite a new employee's work email to the Slack workspace and to channels.",
        {
            "email": _s("Work email."),
            "channels": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Channel names with #.",
            },
        },
    ),
    # Google Workspace
    Tool(
        "gws_lookup_user",
        "gws",
        "read",
        "Look up a Google Workspace account by email: whether it exists, name, department, "
        "manager.",
        {"email": _s("Work email.")},
    ),
    Tool(
        "gws_create_account",
        "gws",
        "write",
        "Create a Google Workspace account for a new employee. Creates a real identity, so "
        "it always goes to a person for approval.",
        {
            "full_name": _s("Legal or preferred full name."),
            "primary_email": _s("New work email, firstname.lastname@<company domain>."),
            "department": _s("Department.", enum=TEAMS),
            "manager_email": _s("Manager's work email."),
        },
    ),
    # Finance operations
    Tool(
        "finance_get_expense",
        "finance",
        "read",
        "Fetch an expense claim: employee, category, amount in CAD, date, merchant, receipt "
        "status and the employee's note.",
        {"expense_id": _s("Expense id, e.g. EXP-1042.")},
    ),
    Tool(
        "finance_get_policy",
        "finance",
        "read",
        "Fetch the expense policy for a category: limits, receipt rules and exclusions.",
        {"category": _s("Category.", enum=EXPENSE_CATEGORIES)},
    ),
    Tool(
        "finance_record_decision",
        "finance",
        "write",
        "Record a decision on an expense claim with the policy rationale. Approvals above the "
        "auto-approve limit go to a person first.",
        {
            "expense_id": _s("Expense id."),
            "decision": _s("Decision.", enum=["approve", "reject", "needs_info"]),
            "amount_cad": {"type": "number", "description": "Claim amount in CAD."},
            "rationale": _s("Which policy clause applies and why, in one or two sentences."),
        },
    ),
]

TOOLS: dict[str, Tool] = {t.name: t for t in _CATALOGUE}


def validate_args(tool: Tool, args: Any) -> str | None:
    """Return an error message if args do not match the tool's schema, else None.

    strict=True makes the API return schema-valid input, but the runtime checks again
    because tool calls are the boundary where an agent acts on real systems.
    """
    if not isinstance(args, dict):
        return "arguments must be an object"
    missing = [k for k in tool.properties if k not in args]
    if missing:
        return f"missing arguments: {missing}"
    extra = [k for k in args if k not in tool.properties]
    if extra:
        return f"unexpected arguments: {extra}"
    for key, prop in tool.properties.items():
        value = args[key]
        expected = prop["type"]
        ok = {
            "string": isinstance(value, str),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": isinstance(value, int | float) and not isinstance(value, bool),
            "array": isinstance(value, list),
        }[expected]
        if not ok:
            return f"{key} must be {expected}"
        if "enum" in prop and value not in prop["enum"]:
            return f"{key} must be one of {prop['enum']}"
    return None
