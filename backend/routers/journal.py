"""/api/journal — checkpoints, newest first."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from .. import db
from ..auth import current_session
from ..engine import views
from ..session import Session

router = APIRouter(prefix="/journal", tags=["journal"])


@router.get("")
def journal(
    project_id: UUID | None = None,
    task_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    session: Session = Depends(current_session),
) -> dict:
    with db.tenant_conn(session) as conn:
        return {
            "checkpoints": views.journal(conn, project_id=project_id, task_id=task_id, limit=limit)
        }
