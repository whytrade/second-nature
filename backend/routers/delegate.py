"""/api/delegate — hand review gates to the reviewer; /api/reviewer — its record.

``GET /api/delegate/preview`` → what may be handed over (with the reviewer's
agreement for each item's scope, so a person knows what they are trusting)
and why the rest may not. ``POST /api/delegate`` is the hand-over act itself
(audited tool ``delegate.hand_over``). ``GET /api/reviewer`` → agreement,
samples, per-kind numbers, trust state, recent predictions.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import db, tools
from ..auth import current_session
from ..delegate_ai.stats import reviewer_summary
from ..engine import delegate
from ..engine.http import errors
from ..session import Session
from ..tools import delegate as _delegate_tools  # noqa: F401 — registers delegate.*

router = APIRouter(tags=["reviewer"])


class DelegateIn(BaseModel):
    proposal_ids: list[UUID] | None = Field(default=None, max_length=delegate.MAX_ITEMS)


@router.get("/delegate/preview")
def preview(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return delegate.preview(conn)


@router.post("/delegate")
def hand_over(body: DelegateIn | None = None, session: Session = Depends(current_session)) -> dict:
    payload: dict = {}
    if body is not None and body.proposal_ids is not None:
        payload["proposal_ids"] = [str(p) for p in body.proposal_ids]
    with errors(), db.tenant_conn(session) as conn:
        out = tools.call("delegate.hand_over", payload, conn=conn, session=session)
        return out.model_dump(mode="json")


@router.get("/reviewer")
def reviewer(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return reviewer_summary(conn, recent=20)
