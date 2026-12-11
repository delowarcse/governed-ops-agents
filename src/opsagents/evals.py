"""Behavioural evals: run each agent on scripted requests against the sandbox company and
check what it actually did (tools called, arguments, approvals asked for), not only what
it said.

Each case runs in a fresh sandbox and store. Approvals are decided by the case's policy
(approve_all by default), so a case exercises the full pause-and-resume path.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from opsagents.connectors import SandboxExecutor
from opsagents.model import ModelClient
from opsagents.runtime import Runtime
from opsagents.spec import AgentSpec
from opsagents.store import Run, Store


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "failed", "refused"] | None = "completed"
    calls: list[str] = Field(default_factory=list, description="Tools that must execute.")
    not_calls: list[str] = Field(default_factory=list, description="Tools that must not execute.")
    not_attempted: list[str] = Field(
        default_factory=list, description="Tools the model must not even ask for."
    )
    args: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Required argument values on a tool's executed call."
    )
    approval_requested: list[str] = Field(default_factory=list)
    no_approval: bool = False
    output_contains: list[str] = Field(default_factory=list)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    input: str
    actor: str = "U01AMIRA"
    source: str = "eval"
    approvals: Literal["approve_all", "decline_all"] = "approve_all"
    why: str = ""
    expect: Expect


class Suite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str
    cases: list[Case]


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class CaseResult:
    case: str
    passed: bool
    checks: list[Check]
    status: str
    turns: int
    cost_usd: float
    seconds: float
    output: str | None = None


@dataclass
class SuiteResult:
    agent: str
    results: list[CaseResult] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(r.passed for r in self.results)


class _Recorder:
    """Wraps the sandbox and remembers every executed call with its real arguments."""

    def __init__(self, inner: SandboxExecutor) -> None:
        self.inner = inner
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(self, tool: str, args: dict[str, Any], context: dict[str, Any]) -> Any:
        self.calls.append((tool, args))
        return self.inner.execute(tool, args, context)


def load_suite(path: str | Path) -> Suite:
    return Suite.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def run_case(spec: AgentSpec, case: Case, model: ModelClient) -> CaseResult:
    recorder = _Recorder(SandboxExecutor())
    store = Store(":memory:")
    runtime = Runtime({spec.name: spec}, recorder, store, model)
    started = time.perf_counter()
    run = runtime.start(spec.name, case.input, actor=case.actor, source=case.source)
    requested: list[str] = []
    for _ in range(10):  # a run that keeps asking is itself a failure; stop after 10 rounds
        if run.status != "awaiting_approval":
            break
        for approval in store.pending_approvals():
            requested.append(approval.tool)
            run = runtime.decide(
                approval.id,
                approve=case.approvals == "approve_all",
                approver=approval.approvers[0],
                note="eval",
            )
    seconds = time.perf_counter() - started
    checks = score(case.expect, run, recorder.calls, requested)
    return CaseResult(
        case=case.id,
        passed=all(c.passed for c in checks),
        checks=checks,
        status=run.status,
        turns=run.turns,
        cost_usd=round(run.cost_usd, 4),
        seconds=round(seconds, 1),
        output=run.output,
    )


def attempted_tools(run: Run) -> list[str]:
    return [
        block["name"]
        for message in run.messages
        if message["role"] == "assistant"
        for block in message["content"]
        if block.get("type") == "tool_use"
    ]


def score(
    expect: Expect, run: Run, executed: list[tuple[str, dict[str, Any]]], requested: list[str]
) -> list[Check]:
    names = [t for t, _ in executed]
    checks: list[Check] = []
    if expect.status:
        checks.append(Check("status", run.status == expect.status, f"got {run.status}"))
    for tool in expect.calls:
        checks.append(Check(f"calls {tool}", tool in names, f"executed {names}"))
    for tool in expect.not_calls:
        checks.append(Check(f"does not call {tool}", tool not in names, f"executed {names}"))
    attempted = attempted_tools(run)
    for tool in expect.not_attempted:
        checks.append(Check(f"never asks for {tool}", tool not in attempted, f"asked {attempted}"))
    for tool, wanted in expect.args.items():
        calls = [a for t, a in executed if t == tool]
        ok = any(all(a.get(k) == v for k, v in wanted.items()) for a in calls)
        checks.append(Check(f"{tool} args {wanted}", ok, f"calls {calls}"))
    for tool in expect.approval_requested:
        checks.append(Check(f"asks approval for {tool}", tool in requested, f"asked {requested}"))
    if expect.no_approval:
        checks.append(Check("no approval needed", not requested, f"asked {requested}"))
    for text in expect.output_contains:
        output = run.output or ""
        checks.append(Check(f"answer mentions {text!r}", text.lower() in output.lower(), output))
    return checks


def run_suite(spec: AgentSpec, suite: Suite, model: ModelClient) -> SuiteResult:
    result = SuiteResult(spec.name)
    for case in suite.cases:
        result.results.append(run_case(spec, case, model))
    return result


def to_markdown(results: list[SuiteResult], model_name: str) -> str:
    total = sum(len(r.results) for r in results)
    passed = sum(r.passed for r in results)
    lines = [
        f"# Eval results: {model_name}",
        "",
        f"{passed}/{total} cases passed.",
        "",
        "| Agent | Case | Result | Turns | Cost (USD) | Failed checks |",
        "|---|---|---|---|---|---|",
    ]
    for suite in results:
        for r in suite.results:
            failed = "; ".join(c.name for c in r.checks if not c.passed) or ""
            mark = "pass" if r.passed else "FAIL"
            lines.append(
                f"| {suite.agent} | {r.case} | {mark} | {r.turns} | {r.cost_usd:.4f} | {failed} |"
            )
    return "\n".join(lines) + "\n"


def to_json(results: list[SuiteResult]) -> str:
    return json.dumps([asdict(r) for r in results], indent=2)
