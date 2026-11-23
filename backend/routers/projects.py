"""/api/projects — list, create (+ plan proposal), detail."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..auth import current_session
from ..engine import projects as projects_mod
from ..engine import views
from ..engine.http import errors
from ..session import Session

router = APIRouter(prefix="/projects", tags=["projects"])


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=10_000)


@router.get("")
def list_projects(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return {"projects": views.project_list(conn)}


@router.post("", status_code=201)
def create_project(body: ProjectIn, session: Session = Depends(current_session)) -> dict:
    from ..planner_ai import propose_plan_or_blocker  # noqa: PLC0415

    with errors(), db.tenant_conn(session) as conn:
        project = projects_mod.create_project(conn, name=body.name, goal=body.goal)
        # A model failure leaves the project and raises a blocker instead of a plan.
        proposal = propose_plan_or_blocker(conn, session, project)
        return {
            "project": views.project_head(project),
            "proposal": views.proposal(conn, proposal["id"]),
        }


@router.get("/{project_id}")
def project_detail(project_id: UUID, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        detail = views.project_detail(conn, project_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="project not found")
    return detail
