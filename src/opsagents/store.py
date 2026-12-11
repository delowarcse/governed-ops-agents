"""SQLite storage for runs, approval requests and the audit trail.

Runs are stored after every step, so a run waiting for a person survives a restart and is
resumed by whoever records the decision. The audit table is append-only and redacted.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from opsagents.guardrails import redact_obj

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, agent TEXT NOT NULL, status TEXT NOT NULL,
    actor TEXT NOT NULL, source TEXT NOT NULL, input_text TEXT NOT NULL,
    messages TEXT NOT NULL, pending TEXT, output TEXT, error TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0, turns INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    tool_use_id TEXT NOT NULL, tool TEXT NOT NULL, args TEXT NOT NULL,
    approvers TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL,
    decided_by TEXT, note TEXT, created_at REAL NOT NULL, decided_at REAL
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, run_id TEXT,
    event TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS approvals_status ON approvals(status);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
"""


_clock: Callable[[], float] = time.time


def now() -> float:
    """Current time. Replaceable so the demo can seed history spread over past days."""
    return _clock()


@contextmanager
def clock(fn: Callable[[], float]) -> Iterator[None]:
    global _clock
    previous, _clock = _clock, fn
    try:
        yield
    finally:
        _clock = previous


@dataclass
class Run:
    agent: str
    actor: str
    source: str
    input_text: str
    id: str = field(default_factory=lambda: f"run_{uuid.uuid4().hex[:12]}")
    status: str = "running"
    messages: list[dict[str, Any]] = field(default_factory=list)
    pending: dict[str, Any] | None = None
    output: str | None = None
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    turns: int = 0
    tool_calls: int = 0
    created_at: float = field(default_factory=now)
    updated_at: float = field(default_factory=now)

    def public(self) -> dict[str, Any]:
        """What the API returns: no message history, which can hold personal data."""
        data = asdict(self)
        data.pop("messages")
        data.pop("input_text")
        data["pending_approvals"] = (self.pending or {}).get("approvals", [])
        data.pop("pending")
        return data


@dataclass
class Approval:
    run_id: str
    tool_use_id: str
    tool: str
    args: dict[str, Any]
    approvers: list[str]
    reason: str
    id: str = field(default_factory=lambda: f"apr_{uuid.uuid4().hex[:12]}")
    status: str = "pending"
    decided_by: str | None = None
    note: str | None = None
    created_at: float = field(default_factory=now)
    decided_at: float | None = None


_JSON_RUN = {"messages", "pending"}
_JSON_APPROVAL = {"args", "approvers"}


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)

    # runs
    def save_run(self, run: Run) -> None:
        run.updated_at = now()
        row = {k: (json.dumps(v) if k in _JSON_RUN else v) for k, v in asdict(run).items()}
        cols = ", ".join(row)
        marks = ", ".join(f":{k}" for k in row)
        with self._lock, self._db:
            self._db.execute(f"INSERT OR REPLACE INTO runs ({cols}) VALUES ({marks})", row)

    def get_run(self, run_id: str) -> Run | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        for key in _JSON_RUN:
            data[key] = json.loads(data[key]) if data[key] is not None else None
        return Run(**data)

    def list_runs(
        self, limit: int = 50, agent: str | None = None, status: str | None = None
    ) -> list[Run]:
        query, params = "SELECT id FROM runs WHERE 1=1", []
        if agent:
            query += " AND agent = ?"
            params.append(agent)
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC LIMIT ?"
        with self._lock:
            ids = self._db.execute(query, (*params, limit)).fetchall()
        return [r for (rid,) in ids if (r := self.get_run(rid))]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            by_status = dict(
                self._db.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall()
            )
            by_agent = dict(
                self._db.execute("SELECT agent, COUNT(*) FROM runs GROUP BY agent").fetchall()
            )
            split: dict[str, dict[str, int]] = {}
            for agent, status, n in self._db.execute(
                "SELECT agent, status, COUNT(*) FROM runs GROUP BY agent, status"
            ).fetchall():
                split.setdefault(agent, {})[status] = n
            cost, tokens_in, tokens_out = self._db.execute(
                "SELECT COALESCE(SUM(cost_usd), 0), COALESCE(SUM(input_tokens), 0),"
                " COALESCE(SUM(output_tokens), 0) FROM runs"
            ).fetchone()
            events = dict(
                self._db.execute(
                    "SELECT event, COUNT(*) FROM audit WHERE event LIKE 'tool.%'"
                    " OR event LIKE 'approval.%' GROUP BY event"
                ).fetchall()
            )
            pending = self._db.execute(
                "SELECT COUNT(*) FROM approvals WHERE status = 'pending'"
            ).fetchone()[0]
        return {
            "runs": sum(by_status.values()),
            "by_status": by_status,
            "by_agent": by_agent,
            "split": split,
            "pending_approvals": pending,
            "cost_usd": round(cost, 4),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "tool_calls_executed": events.get("tool.executed", 0),
            "tool_calls_denied": events.get("tool.deny", 0),
            "approvals_approved": events.get("approval.approved", 0),
            "approvals_declined": events.get("approval.declined", 0),
        }

    # approvals
    def save_approval(self, approval: Approval) -> None:
        row = {
            k: (json.dumps(v) if k in _JSON_APPROVAL else v) for k, v in asdict(approval).items()
        }
        cols = ", ".join(row)
        marks = ", ".join(f":{k}" for k in row)
        with self._lock, self._db:
            self._db.execute(f"INSERT OR REPLACE INTO approvals ({cols}) VALUES ({marks})", row)

    def get_approval(self, approval_id: str) -> Approval | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
        return self._approval(row) if row else None

    def approvals_for_run(self, run_id: str) -> list[Approval]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at", (run_id,)
            ).fetchall()
        return [self._approval(r) for r in rows]

    def pending_approvals(self) -> list[Approval]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM approvals WHERE status = 'pending' ORDER BY created_at"
            ).fetchall()
        return [self._approval(r) for r in rows]

    @staticmethod
    def _approval(row: sqlite3.Row) -> Approval:
        data = dict(row)
        for key in _JSON_APPROVAL:
            data[key] = json.loads(data[key])
        return Approval(**data)

    # audit
    def audit(self, run_id: str | None, event: str, data: dict[str, Any] | None = None) -> None:
        payload = json.dumps(redact_obj(data or {}), default=str)
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO audit (ts, run_id, event, data) VALUES (?, ?, ?, ?)",
                (now(), run_id, event, payload),
            )

    def audit_trail(self, run_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM audit" + (" WHERE run_id = ?" if run_id else "") + " ORDER BY seq"
        with self._lock:
            rows = self._db.execute(query, (run_id,) if run_id else ()).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]
