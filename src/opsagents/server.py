"""HTTP API that n8n (or anything else) calls to start runs and record approvals."""

from __future__ import annotations

import hmac
import os
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from opsagents.runtime import RunRejected, Runtime


class StartRun(BaseModel):
    agent: str
    text: str = Field(min_length=1, max_length=20_000)
    actor: str = Field(min_length=1, description="Who asked: Slack user id or work email.")
    source: str = Field(default="api", description="Where the request came from.")


class Decision(BaseModel):
    approve: bool
    approver: str = Field(min_length=3, description="Work email of the person deciding.")
    note: str = Field(default="", max_length=2000)


def create_app(runtime: Runtime, api_token: str | None = None) -> FastAPI:
    token = api_token or os.environ.get("OPSAGENTS_API_TOKEN")
    if not token:
        raise RuntimeError("set OPSAGENTS_API_TOKEN: the API never runs without authentication")

    def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
        supplied = (authorization or "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "invalid token")

    app = FastAPI(title="opsagents", version="0.1.0")
    api = APIRouter(prefix="/v1", dependencies=[Depends(authorize)])

    @app.get("/healthz")
    def health() -> dict:
        return {"ok": True}

    @api.get("/agents")
    def agents() -> list[dict]:
        return [
            {
                "name": s.name,
                "function": s.function,
                "owner": s.owner,
                "trigger": s.trigger.model_dump(),
                "tools": s.tools,
                "approval_points": [r.tool for r in s.approvals],
            }
            for s in runtime.specs.values()
        ]

    @api.post("/runs")
    def start(body: StartRun) -> dict:
        try:
            run = runtime.start(body.agent, body.text, actor=body.actor, source=body.source)
        except RunRejected as exc:
            raise HTTPException(404, str(exc)) from exc
        return _with_approvals(runtime, run.id)

    @api.get("/runs/{run_id}")
    def get(run_id: str) -> dict:
        if runtime.store.get_run(run_id) is None:
            raise HTTPException(404, "no such run")
        return _with_approvals(runtime, run_id)

    @api.get("/approvals")
    def pending() -> list[dict]:
        return [asdict(a) for a in runtime.store.pending_approvals()]

    @api.post("/approvals/{approval_id}/decision")
    def decide(approval_id: str, body: Decision) -> dict:
        try:
            run = runtime.decide(
                approval_id, approve=body.approve, approver=body.approver, note=body.note
            )
        except RunRejected as exc:
            raise HTTPException(409, str(exc)) from exc
        return _with_approvals(runtime, run.id)

    app.include_router(api)
    return app


def _with_approvals(runtime: Runtime, run_id: str) -> dict:
    run = runtime.store.get_run(run_id)
    assert run is not None
    data = run.public()
    data["approvals"] = [
        {k: v for k, v in asdict(a).items() if k != "run_id"}
        for a in runtime.store.approvals_for_run(run_id)
        if a.id in data["pending_approvals"]
    ]
    return data
