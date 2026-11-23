"""/api/proposals — list, detail, resolve (one transaction), route, vote,
options, and human-raised proposals."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, tools
from ..auth import current_session
from ..engine import proposals as props
from ..engine import views
from ..engine.http import errors
from ..session import Session
from ..tools import delegate as _delegate_tools  # noqa: F401 — registers delegate.*

router = APIRouter(prefix="/proposals", tags=["proposals"])


class ResolveIn(BaseModel):
    decision: Literal["accept", "reject", "answer"]
    final_payload: Any = None
    answer: str | None = None
    destination: str | None = None
    note: str | None = Field(default=None, max_length=2000)
    # "voice": the person said it (talk to the queue). Still a person's decision:
    # recorded as decided_via='voice', fed to the priors and the reviewer.
    via: Literal["click", "voice"] | None = None


class LaterIn(BaseModel):
    # None = tomorrow morning (06:00 UTC); ``back: true`` = show it again now.
    until: datetime | None = None
    back: bool = False


class RouteIn(BaseModel):
    destination: str


class VoteIn(BaseModel):
    option: str


class OptionIn(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    detail: str | None = Field(default=None, max_length=2000)


class OptionSpec(BaseModel):
    key: str | None = None
    label: str = Field(min_length=1, max_length=200)
    detail: str | None = None


class ProposalIn(BaseModel):
    kind: Literal["scope", "risk", "question", "blocker", "insight"]
    title: str = Field(min_length=1, max_length=300)
    body: str = ""
    project_id: UUID | None = None
    milestone_id: UUID | None = None
    task_id: UUID | None = None
    options: list[OptionSpec] | None = None
    leaning: str | None = None
    destination: str | None = None
    waiting_on: str | None = None
    payload: dict[str, Any] | None = None


def _view(conn, proposal_id) -> dict:
    v = views.proposal(conn, proposal_id)
    if v is None:
        raise HTTPException(status_code=404, detail="proposal not found")
    return v


@router.get("")
def list_proposals(
    status: str | None = None,
    project_id: UUID | None = None,
    kind: str | None = None,
    task_id: UUID | None = None,
    limit: int = 200,
    session: Session = Depends(current_session),
) -> dict:
    conds, params = ["true"], {}
    if status:
        conds.append("pr.status = ANY(%(status)s)")
        params["status"] = status.split(",")
    if kind:
        conds.append("pr.kind = ANY(%(kind)s)")
        params["kind"] = kind.split(",")
    if project_id:
        conds.append("pr.project_id = %(pid)s")
        params["pid"] = project_id
    if task_id:
        conds.append("pr.task_id = %(tid)s")
        params["tid"] = task_id
    with db.tenant_conn(session) as conn:
        return {
            "proposals": views.proposals(
                conn,
                " AND ".join(conds),
                params,
                order="pr.created_at DESC",
                limit=max(1, min(limit, 500)),
            )  # fmt: skip
        }


@router.post("", status_code=201)
def create(body: ProposalIn, session: Session = Depends(current_session)) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        row = props.create_human(
            conn,
            session,
            kind=body.kind,
            title=body.title,
            body=body.body,
            project_id=body.project_id,
            milestone_id=body.milestone_id,
            task_id=body.task_id,
            options=[o.model_dump(exclude_none=True) for o in body.options]
            if body.options
            else None,
            leaning=body.leaning,
            destination=body.destination,
            waiting_on=body.waiting_on,
            payload=body.payload,
        )
        return _view(conn, row["id"])


@router.get("/{proposal_id}")
def detail(proposal_id: UUID, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return _view(conn, proposal_id)


@router.post("/{proposal_id}/resolve")
def resolve(
    proposal_id: UUID, body: ResolveIn, session: Session = Depends(current_session)
) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        out = props.resolve_proposal(
            conn,
            session,
            proposal_id,
            body.decision,
            final_payload=body.final_payload,
            answer=body.answer,
            destination=body.destination,
            note=body.note,
            decided_via="voice" if body.via == "voice" else "human",
        )
        effects: dict[str, Any] = {
            k: v for k, v in out["effects"].items() if k not in ("task_ids",)
        }
        task_ids = out["effects"].get("task_ids") or []
        if task_ids:
            effects["tasks"] = views.tasks_by_ids(conn, task_ids)
        return {"proposal": _view(conn, proposal_id), "effects": effects}


@router.post("/{proposal_id}/reopen")
def reopen(proposal_id: UUID, session: Session = Depends(current_session)) -> dict:
    """Take back a reviewer decision (24h, reversible effects only; else 409)."""
    with errors(), db.tenant_conn(session) as conn:
        out = tools.call(
            "delegate.reopen", {"proposal_id": str(proposal_id)}, conn=conn, session=session
        )
        return {
            "proposal": _view(conn, proposal_id),
            "effects": {"tasks": views.tasks_by_ids(conn, out.task_ids),
                        "withdrawn_findings": out.withdrawn_findings},  # fmt: skip
        }


@router.post("/{proposal_id}/later")
def later(
    proposal_id: UUID, body: LaterIn | None = None, session: Session = Depends(current_session)
) -> dict:
    """Park a pending proposal out of NEEDS YOU until a time (default: tomorrow
    morning). Not a decision: nothing is applied or learned."""
    body = body or LaterIn()
    with errors(), db.tenant_conn(session) as conn:
        until = None if body.back else (body.until or props.default_snooze_until())
        props.snooze(conn, session, proposal_id, until)
        return _view(conn, proposal_id)


@router.post("/{proposal_id}/route")
def route(proposal_id: UUID, body: RouteIn, session: Session = Depends(current_session)) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        props.route(conn, proposal_id, body.destination)
        return _view(conn, proposal_id)


@router.post("/{proposal_id}/vote")
def vote(proposal_id: UUID, body: VoteIn, session: Session = Depends(current_session)) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        props.vote(conn, session, proposal_id, body.option)
        return _view(conn, proposal_id)


@router.post("/{proposal_id}/options")
def add_option(
    proposal_id: UUID, body: OptionIn, session: Session = Depends(current_session)
) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        props.add_option(conn, session, proposal_id, body.label, body.detail)
        return _view(conn, proposal_id)
