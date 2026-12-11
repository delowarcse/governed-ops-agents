"""Wiring: build a Runtime from environment settings."""

from __future__ import annotations

import os
from pathlib import Path

from opsagents.connectors import Executor, N8nExecutor, SandboxExecutor
from opsagents.model import ClaudeModel, ModelClient
from opsagents.runtime import Runtime
from opsagents.spec import load_specs
from opsagents.store import Store

DEFAULT_AGENTS = Path(__file__).resolve().parents[2] / "agents"


def agents_dir() -> Path:
    return Path(os.environ.get("OPSAGENTS_AGENTS_DIR", DEFAULT_AGENTS))


def build_executor(kind: str | None = None) -> Executor:
    kind = kind or os.environ.get("OPSAGENTS_EXECUTOR", "sandbox")
    if kind == "sandbox":
        return SandboxExecutor()
    if kind == "n8n":
        return N8nExecutor()
    raise ValueError(f"OPSAGENTS_EXECUTOR must be sandbox or n8n, not {kind!r}")


def build_runtime(
    *,
    executor: Executor | None = None,
    model: ModelClient | None = None,
    db: str | None = None,
) -> Runtime:
    return Runtime(
        specs=load_specs(agents_dir()),
        executor=executor or build_executor(),
        store=Store(db or os.environ.get("OPSAGENTS_DB", "opsagents.db")),
        model=model or ClaudeModel(),
        company=os.environ.get("OPSAGENTS_COMPANY", "BigGeo"),
    )
