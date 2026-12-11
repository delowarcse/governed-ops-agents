"""HTTP API that n8n (or anything else) calls to start runs and record approvals, plus the
operations console at /console."""

from __future__ import annotations

import hmac
import json
import os
from dataclasses import asdict
from importlib.resources import files
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from opsagents.runtime import RunRejected, Runtime
from opsagents.tools import TOOLS


class StartRun(BaseModel):
    agent: str
    text: str = Field(min_length=1, max_length=20_000)
    actor: str = Field(min_length=1, description="Who asked: Slack user id or work email.")
    source: str = Field(default="api", description="Where the request came from.")


class Decision(BaseModel):
    approve: bool
    approver: str = Field(min_length=3, description="Work email of the person deciding.")
    note: str = Field(default="", max_length=2000)


def create_app(runtime: Runtime, api_token: str | None = None, *, demo: bool = False) -> FastAPI:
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

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/console")

    @app.get("/console", include_in_schema=False)
    def console() -> HTMLResponse:
        page = files("opsagents").joinpath("console.html").read_text(encoding="utf-8")
        # The console asks for the API token; only the local demo hands it over.
        boot = {"demo": demo, "token": token if demo else None}
        page = page.replace("/*BOOT*/null", json.dumps(boot))
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @api.get("/agents")
    def agents() -> list[dict]:
        return [
            {
                "name": s.name,
                "function": s.function,
                "description": s.description.strip(),
                "owner": s.owner,
                "trigger": s.trigger.model_dump(),
                "model": s.model,
                "effort": s.effort,
                "tools": [
                    {
                        "name": t,
                        "system": TOOLS[t].system,
                        "side_effect": TOOLS[t].side_effect,
                        "description": TOOLS[t].description,
                        "needs_approval": any(r.tool == t for r in s.approvals),
                    }
                    for t in s.tools
                ],
                "approvals": [r.model_dump() for r in s.approvals],
                "approval_points": [r.tool for r in s.approvals],
                "human_keeps": s.human_keeps,
                "limits": s.limits.model_dump(),
            }
            for s in runtime.specs.values()
        ]

    @api.get("/stats")
    def stats() -> dict:
        return runtime.store.stats()

    @api.get("/runs")
    def runs(agent: str | None = None, status: str | None = None, limit: int = 100) -> list[dict]:
        return [r.public() for r in runtime.store.list_runs(min(limit, 500), agent, status)]

    @api.post("/runs")
    def start(body: StartRun) -> dict:
        try:
            run = runtime.start(body.agent, body.text, actor=body.actor, source=body.source)
        except RunRejected as exc:
            raise HTTPException(404, str(exc)) from exc
        return _with_approvals(runtime, run.id)

    @api.get("/runs/{run_id}")
    def get(run_id: str) -> dict:
        run = runtime.store.get_run(run_id)
        if run is None:
            raise HTTPException(404, "no such run")
        data = _with_approvals(runtime, run_id)
        # The detail view shows the request to authenticated operators; the conversation
        # history, which holds tool results with personal data, is never returned.
        data["request"] = run.input_text
        data["approval_history"] = [_approval(a) for a in runtime.store.approvals_for_run(run_id)]
        return data

    @api.get("/runs/{run_id}/audit")
    def audit(run_id: str) -> list[dict]:
        if runtime.store.get_run(run_id) is None:
            raise HTTPException(404, "no such run")
        return runtime.store.audit_trail(run_id)

    @api.get("/approvals")
    def pending() -> list[dict]:
        out = []
        for a in runtime.store.pending_approvals():
            run = runtime.store.get_run(a.run_id)
            out.append({**asdict(a), "agent": run.agent, "actor": run.actor} if run else asdict(a))
        return out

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


def _approval(a: Any) -> dict:
    return {k: v for k, v in asdict(a).items() if k != "run_id"}


def _with_approvals(runtime: Runtime, run_id: str) -> dict:
    run = runtime.store.get_run(run_id)
    assert run is not None
    data = run.public()
    data["approvals"] = [
        _approval(a)
        for a in runtime.store.approvals_for_run(run_id)
        if a.id in data["pending_approvals"]
    ]
    return data
