"""Agent specifications: the contract every agent is built and reviewed against."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opsagents.tools import TOOLS

Comparator = Literal[">", ">=", "<", "<=", "==", "!=", "in", "not_in"]


class Condition(BaseModel):
    """A structured condition on a tool argument. No free-form expressions are evaluated."""

    model_config = ConfigDict(extra="forbid")

    field: str
    op: Comparator
    value: Any

    def matches(self, args: dict[str, Any]) -> bool:
        if self.field not in args:
            return False
        actual = args[self.field]
        try:
            match self.op:
                case ">":
                    return actual > self.value
                case ">=":
                    return actual >= self.value
                case "<":
                    return actual < self.value
                case "<=":
                    return actual <= self.value
                case "==":
                    return actual == self.value
                case "!=":
                    return actual != self.value
                case "in":
                    return actual in self.value
                case "not_in":
                    return actual not in self.value
        except TypeError:
            # A type mismatch must never silently skip an approval: treat it as a match.
            return True
        return False


class ApprovalRule(BaseModel):
    """A tool call that needs a person to approve it, always or when a condition holds."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    when: Condition | None = None
    approvers: list[str] = Field(min_length=1)
    reason: str

    def applies(self, tool: str, args: dict[str, Any]) -> bool:
        return tool == self.tool and (self.when is None or self.when.matches(args))


class Trigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["slack_command", "webhook", "schedule", "manual"]
    source: str = Field(description="Where the trigger comes from, e.g. '/ops' or 'HR form'.")
    schedule: str | None = Field(default=None, description="Cron expression for schedules.")

    @model_validator(mode="after")
    def _schedule_needs_cron(self) -> Trigger:
        if self.type == "schedule" and not self.schedule:
            raise ValueError("a schedule trigger needs a cron expression")
        return self


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_turns: int = Field(default=8, ge=1, le=40)
    max_tool_calls: int = Field(default=12, ge=1, le=100)
    max_cost_usd: float = Field(default=0.50, gt=0)


class AgentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9-]+$")
    function: str = Field(description="The company function that owns the work.")
    description: str
    owner: str = Field(description="The named person accountable for this agent.")
    trigger: Trigger
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    tools: list[str] = Field(min_length=1)
    approvals: list[ApprovalRule] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)
    human_keeps: list[str] = Field(
        default_factory=list, description="Decisions that stay with a person by design."
    )
    system_prompt: str

    @field_validator("tools")
    @classmethod
    def _known_tools(cls, tools: list[str]) -> list[str]:
        unknown = sorted(set(tools) - set(TOOLS))
        if unknown:
            raise ValueError(f"unknown tools: {unknown}")
        if len(set(tools)) != len(tools):
            raise ValueError("tools must not repeat")
        return tools

    @model_validator(mode="after")
    def _approvals_cover_granted_tools(self) -> AgentSpec:
        for rule in self.approvals:
            if rule.tool not in self.tools:
                raise ValueError(f"approval rule for {rule.tool!r}, which the agent is not granted")
        return self

    def approval_for(self, tool: str, args: dict[str, Any]) -> ApprovalRule | None:
        return next((r for r in self.approvals if r.applies(tool, args)), None)

    @property
    def write_tools(self) -> list[str]:
        return [t for t in self.tools if TOOLS[t].side_effect == "write"]


def load_spec(path: str | Path) -> AgentSpec:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return AgentSpec.model_validate(data)


def load_specs(directory: str | Path) -> dict[str, AgentSpec]:
    specs: dict[str, AgentSpec] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        spec = load_spec(path)
        if spec.name in specs:
            raise ValueError(f"duplicate agent name {spec.name!r} in {path}")
        if path.stem != spec.name:
            raise ValueError(f"{path.name} must be named {spec.name}.yaml")
        specs[spec.name] = spec
    return specs
