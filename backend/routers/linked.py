"""/api/linked-servers — plug a tool server into this workspace (Model Context
Protocol over HTTP) and see the tools it brings.

Everyone in the workspace can see what is linked; only the owner links,
refreshes, looks and unlinks. The server's key is write-only: stored in
``secrets``, never returned (``has_key`` says whether one is set). The rules
the tools then run under are in ``backend/linked_tools.py``."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, linked_tools
from ..auth import current_session
from ..config import settings
from ..session import Role, Session

router = APIRouter(prefix="/linked-servers", tags=["linked"])


class LinkIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=8, max_length=2000)
    key: str | None = Field(default=None, max_length=4000)


def _owner(session: Session) -> None:
    if session.role != Role.OWNER or session.is_agent:
        raise HTTPException(status_code=403, detail="only the workspace owner links tool servers")


def _all(conn) -> dict:
    return {"servers": linked_tools.overview(conn), "local_allowed": settings.local_llm_allowed}


@router.get("")
def servers(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return _all(conn)


@router.post("")
def link(body: LinkIn, session: Session = Depends(current_session)) -> dict:
    """Contact the server and, if it answers with a tool list, link it."""
    _owner(session)
    try:
        with db.tenant_conn(session) as conn:
            linked_tools.link(conn, session, name=body.name, url=body.url, key=body.key)
            return _all(conn)
    except linked_tools.LinkError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.post("/{server_id}/refresh")
def refresh(server_id: UUID, session: Session = Depends(current_session)) -> dict:
    """List the server's tools again. A server that does not answer keeps its
    tools as last seen and shows the failure (``status``, ``last_error``)."""
    _owner(session)
    try:
        with db.tenant_conn(session) as conn:
            linked_tools.refresh(conn, server_id)
            return _all(conn)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/{server_id}/tools/{tool_id}/seen")
def seen(server_id: UUID, tool_id: UUID, session: Session = Depends(current_session)) -> dict:
    """The owner looked at a new or changed tool as it is now."""
    _owner(session)
    try:
        with db.tenant_conn(session) as conn:
            linked_tools.mark_seen(conn, server_id, tool_id)
            return _all(conn)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/{server_id}/unlink")
def unlink(server_id: UUID, session: Session = Depends(current_session)) -> dict:
    _owner(session)
    try:
        with db.tenant_conn(session) as conn:
            linked_tools.unlink(conn, session, server_id)
            return _all(conn)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
