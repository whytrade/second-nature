"""Reviewer tools (core): the audited doors for handing review gates to the
reviewer and for taking a reviewer decision back. Each call is one
``tool_call_log`` row naming who acted; the decisions inside go through
``resolve_proposal`` (and its own audited tool calls)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from ..db import TenantConn
from ..engine import delegate
from ..session import Session
from .registry import GateDenied, tool


class HandOverIn(BaseModel):
    proposal_ids: list[UUID] | None = Field(
        default=None, max_length=delegate.MAX_ITEMS, description="omit = every eligible item"
    )
    via: Literal["delegate", "prior"] = "delegate"


class Resolved(BaseModel):
    proposal_id: str
    decision: str
    reason: str


class Left(BaseModel):
    proposal_id: str
    reason: str


class HandOverOut(BaseModel):
    resolved: list[Resolved]
    left: list[Left]


@tool(
    name="delegate.hand_over",
    description=(
        "Hand pending review/approve gates to the reviewer, which decides what it can check "
        "and leaves the rest with a person."
    ),
    effect="write",
    pack="core",
)
def hand_over(inp: HandOverIn, *, conn: TenantConn, session: Session) -> HandOverOut:
    if inp.via == "prior" and not session.is_system:
        # Only the worker hands over on a prior's authority; a person's call
        # IS the hand-over act, so it is always "delegate".
        raise GateDenied("delegate.hand_over", "via=prior is the worker's path")
    if inp.via == "delegate" and session.is_system:
        raise GateDenied("delegate.hand_over", "a hand-over is a person's act")
    ids = [str(i) for i in inp.proposal_ids] if inp.proposal_ids is not None else None
    out = delegate.hand_over(conn, session, ids, via=inp.via)
    return HandOverOut(
        resolved=[Resolved(**r) for r in out["resolved"]],
        left=[Left(**r) for r in out["left"]],
    )


class ReopenIn(BaseModel):
    proposal_id: UUID


class ReopenOut(BaseModel):
    task_ids: list[str]
    withdrawn_findings: int


@tool(
    name="delegate.reopen",
    description="Take back a reviewer decision (within 24h, when its effect is reversible).",
    effect="write",
    pack="core",
)
def reopen(inp: ReopenIn, *, conn: TenantConn, session: Session) -> ReopenOut:
    if session.is_system:
        raise GateDenied("delegate.reopen", "reopening is a person's act")
    return ReopenOut(**delegate.reopen(conn, session, inp.proposal_id))
