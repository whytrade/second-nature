"""/api/lens — the same work, looked at another way (``backend/engine/lenses.py``).

* ``GET /lens/schedule?start=YYYY-MM-DD[&project_id=]`` → ``{from, to, tasks}``:
  the tasks meant to happen in the seven days from ``start``.
* ``GET /lens/places[?project_id=]`` → ``{places: [{place, tasks, people, done, next}]}``.
* ``PUT /lens {lens, project_id?}`` → ``{lens, lenses}``: remember how a project
  (or, with no project, Home) is looked at, through the audited ``lenses.set``.

Which lenses exist for a project or for Home (``lenses``) and which is in use
(``lens``) come with ``GET /projects/{id}`` and ``GET /home``.
"""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db, tools
from ..auth import current_session
from ..engine import lenses
from ..engine.http import errors
from ..session import Role, Session
from ..tools import tasks as _task_tools  # noqa: F401 — registers lenses.set

router = APIRouter(prefix="/lens", tags=["lens"])


class LensIn(BaseModel):
    lens: Literal["list", "schedule", "places"]
    project_id: UUID | None = None


@router.get("/schedule")
def schedule(
    start: date, project_id: UUID | None = None, session: Session = Depends(current_session)
) -> dict:
    with db.tenant_conn(session) as conn:
        return lenses.schedule(conn, start, project_id)


@router.get("/places")
def places(project_id: UUID | None = None, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return lenses.places(conn, project_id)


@router.put("")
def remember(body: LensIn, session: Session = Depends(current_session)) -> dict:
    # Home's lens is the workspace's; a project's is anyone's who works in it.
    if body.project_id is None and session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner sets Home's lens")
    payload = body.model_dump(mode="json", exclude_none=True)
    with errors(), db.tenant_conn(session) as conn:
        tools.call("lenses.set", payload, conn=conn, session=session)
        project = None
        if body.project_id is not None:
            project = db.query_one(conn, "SELECT * FROM projects WHERE id = %s", (body.project_id,))
        return lenses.choice(conn, project=project)
