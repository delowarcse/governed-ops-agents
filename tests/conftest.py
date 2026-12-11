from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from opsagents.connectors import SandboxExecutor
from opsagents.model import ModelTurn, scripted
from opsagents.runtime import Runtime
from opsagents.spec import AgentSpec, load_specs
from opsagents.store import Store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def specs() -> dict[str, AgentSpec]:
    return load_specs(ROOT / "agents")


@pytest.fixture
def make_runtime(specs):
    """make_runtime(turns) -> (runtime, sandbox, store, model)."""

    def build(turns: list[ModelTurn], db: str = ":memory:"):
        sandbox = SandboxExecutor()
        store = Store(db)
        model = scripted(turns)
        runtime = Runtime(specs, sandbox, store, model, today=dt.date(2026, 12, 7))
        return runtime, sandbox, store, model

    return build
