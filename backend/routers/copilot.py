"""/api/copilot — talk to the queue.

``POST /api/copilot/route`` → which on-screen items a remark is about and what
was decided. Writes nothing (only the model's usage row); the client commits an
intent through ``POST /api/proposals/{id}/resolve`` with ``via: "voice"``.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import db
from ..auth import current_session
from ..copilot_ai import route as route_remark
from ..copilot_ai.agent import HISTORY_MAX, VISIBLE_MAX
from ..session import Session

router = APIRouter(prefix="/copilot", tags=["copilot"])


class PastIntent(BaseModel):
    proposal_id: UUID
    action: Literal["accept", "reject", "answer", "later", "hand_over"]
    option: str | None = Field(default=None, max_length=8)


class RouteIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    visible: list[UUID] = Field(default_factory=list, max_length=VISIBLE_MAX)
    focus: UUID | None = None
    history: list[PastIntent] = Field(default_factory=list, max_length=HISTORY_MAX * 4)


@router.post("/route")
def route(body: RouteIn, session: Session = Depends(current_session)) -> dict[str, Any]:
    with db.tenant_conn(session) as conn:
        return route_remark(
            conn,
            session,
            body.text,
            visible=[str(v) for v in body.visible],
            focus=str(body.focus) if body.focus else None,
            history=[h.model_dump(mode="json") for h in body.history],
        )
