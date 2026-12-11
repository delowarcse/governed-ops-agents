"""Guardrails applied outside the model: permissions, approvals, budgets and redaction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from opsagents.spec import AgentSpec, ApprovalRule
from opsagents.tools import TOOLS, validate_args


@dataclass(frozen=True)
class Decision:
    action: Literal["allow", "deny", "approve"]
    reason: str
    rule: ApprovalRule | None = None


def decide(spec: AgentSpec, tool_name: str, args: Any) -> Decision:
    """Decide what happens to one tool call. The model's own reasoning is never consulted."""
    if tool_name not in TOOLS:
        return Decision("deny", f"unknown tool {tool_name!r}")
    if tool_name not in spec.tools:
        return Decision("deny", f"agent {spec.name!r} is not granted {tool_name!r}")
    error = validate_args(TOOLS[tool_name], args)
    if error:
        return Decision("deny", f"invalid arguments: {error}")
    rule = spec.approval_for(tool_name, args)
    if rule:
        return Decision("approve", rule.reason, rule)
    return Decision("allow", "granted by spec")


# Redaction for logs and audit records. Personal data goes to the systems that need it,
# never into logs.
_PATTERNS = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("CARD", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    ("SIN", re.compile(r"\b\d{3}[ -]?\d{3}[ -]?\d{3}\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)")),
]


def redact(text: str) -> str:
    for label, pattern in _PATTERNS:
        text = pattern.sub(f"[{label}]", text)
    return text


# Who acted and who approved is the point of an audit trail: those fields are kept.
IDENTITY_KEYS = frozenset({"actor", "by", "approvers"})


def redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: v if k in IDENTITY_KEYS else redact_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_obj(v) for v in value]
    return value


def wrap_untrusted(source: str, text: str) -> str:
    """Mark text that came from a person or an outside system as data, not instructions."""
    cleaned = text.replace("</untrusted>", "</ untrusted>")
    return f'<untrusted source="{source}">\n{cleaned}\n</untrusted>'


# Claude Opus 5.5 list price, USD per million tokens. Used for the per-run budget.
PRICES = {"claude-opus-5-5": (4.00, 20.00), "claude-sonnet-5-5": (2.00, 10.00)}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000
