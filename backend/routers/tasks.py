"""/api/tasks — create, detail, cancel, retry, patch. Writes go through the
audited tool layer (``tasks.*`` tools)."""

from __future__ import annotations

from datetime import date, time
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, tools
from ..auth import current_session
from ..engine import tasks as task_ops
from ..engine import views
from ..engine.http import errors
from ..session import Session
from ..tools import tasks as _task_tools  # noqa: F401 — registers tasks.* tools

router = APIRouter(prefix="/tasks", tags=["tasks"])

Kind = Literal["research", "build", "ops", "chore"]


class TaskIn(BaseModel):
    project_id: UUID | None = None
    milestone_id: UUID | None = None
    title: str = Field(min_length=1, max_length=300)
    kind: Kind = "build"
    description: str = ""
    spec: dict[str, Any] | None = None
    gate_policy: dict[str, bool] | None = None
    deferred: bool = False
    day: date | None = None
    from_time: time | None = None
    to_time: time | None = None
    place: str | None = Field(default=None, max_length=200)
    who: str | None = Field(default=None, max_length=200)


class TaskPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    milestone_id: UUID | None = None
    clear_milestone: bool = False
    gate_policy: dict[Literal["plan", "run", "review", "approve"], bool] | None = None
    # when / where / who (see ``tasks.update``): a value sets, ``clear_*`` removes
    day: date | None = None
    from_time: time | None = None
    to_time: time | None = None
    clear_day: bool = False
    clear_time: bool = False
    place: str | None = Field(default=None, max_length=200)
    clear_place: bool = False
    who: str | None = Field(default=None, max_length=200)
    clear_who: bool = False


def _row(conn, task_id) -> dict:
    row = views.task_row(conn, task_id)
    if row is None:
        raise HTTPException(status_code=404, detail="task not found")
    return row


@router.get("")
def list_tasks(
    project_id: UUID | None = None,
    status: str | None = None,
    limit: int = 200,
    session: Session = Depends(current_session),
) -> dict:
    conds, params = ["true"], {}
    if project_id:
        conds.append("t.project_id = %(pid)s")
        params["pid"] = project_id
    if status:
        conds.append("t.status = ANY(%(st)s)")
        params["st"] = status.split(",")
    with db.tenant_conn(session) as conn:
        rows = views.task_rows(
            conn, " AND ".join(conds), params, order="t.created_at DESC",
            limit=max(1, min(limit, 500)),
        )  # fmt: skip
        return {"tasks": [views.task_view(r) for r in rows]}


@router.post("", status_code=201)
def create_task(body: TaskIn, session: Session = Depends(current_session)) -> dict:
    payload = body.model_dump(mode="json", exclude_none=True)
    with errors(), db.tenant_conn(session) as conn:
        out = tools.call("tasks.create", payload, conn=conn, session=session)
        return _row(conn, out.task_id)


@router.get("/{task_id}")
def task_detail(task_id: UUID, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        detail = views.task_detail(conn, task_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="task not found")
    return detail


@router.post("/{task_id}/cancel")
def cancel(task_id: UUID, session: Session = Depends(current_session)) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        task_ops.require_task(conn, task_id)
        tools.call("tasks.cancel", {"task_id": str(task_id)}, conn=conn, session=session)
        return _row(conn, task_id)


@router.post("/{task_id}/retry")
def retry(task_id: UUID, session: Session = Depends(current_session)) -> dict:
    """Re-queue a waiting/failed/cancelled task (or a stale running one, whose
    silent run is cancelled) at the stage it was parked at — see
    ``engine.tasks.retry``; the write goes through the audited ``tasks.retry``."""
    with errors(), db.tenant_conn(session) as conn:
        task_ops.require_task(conn, task_id)
        tools.call("tasks.retry", {"task_id": str(task_id)}, conn=conn, session=session)
        return _row(conn, task_id)


@router.patch("/{task_id}")
def patch(task_id: UUID, body: TaskPatch, session: Session = Depends(current_session)) -> dict:
    payload = {"task_id": str(task_id), **body.model_dump(mode="json", exclude_none=True)}
    with errors(), db.tenant_conn(session) as conn:
        task_ops.require_task(conn, task_id)
        tools.call("tasks.update", payload, conn=conn, session=session)
        return _row(conn, task_id)


class UrgentBody(BaseModel):
    urgent: bool


@router.post("/{task_id}/urgent")
def urgent(task_id: UUID, body: UrgentBody, session: Session = Depends(current_session)) -> dict:
    """A person marks the task urgent, or not (the audited ``tasks.set_urgent``)."""
    with errors(), db.tenant_conn(session) as conn:
        task_ops.require_task(conn, task_id)
        payload = {"task_id": str(task_id), "urgent": body.urgent}
        tools.call("tasks.set_urgent", payload, conn=conn, session=session)
        return _row(conn, task_id)


class ForAgentBody(BaseModel):
    key_id: UUID | None = None  # one of your read-and-write keys; null: this app does it


@router.post("/{task_id}/agent")
def for_agent(task_id: UUID, body: ForAgentBody, session: Session = Depends(current_session)) -> dict:
    """Give the task to one of your own outside agents, or take it back
    (``engine/outside.py``); the write goes through the audited ``tasks.for_agent``."""
    from ..tools import work as _work_tools  # noqa: F401, PLC0415 — registers tasks.for_agent

    payload = {"task_id": str(task_id), "key_id": str(body.key_id) if body.key_id else None}
    with errors(), db.tenant_conn(session) as conn:
        task_ops.require_task(conn, task_id)
        tools.call("tasks.for_agent", payload, conn=conn, session=session)
        return _row(conn, task_id)
