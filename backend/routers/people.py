"""/api/people — the team (humans and agents); ``POST /people/invites`` mints
an owner's single-use invite link for one new member; ``POST
/people/members/{user_id}/sign-out`` (the owner) signs a member out everywhere
(every sign-in, and what would get them back in: ties, device codes, links,
their agents' keys)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import app_links, auth, db
from ..auth import current_session
from ..engine.projects import list_people
from ..session import Role, Session

router = APIRouter(prefix="/people", tags=["people"])


@router.get("")
def people(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return {"people": list_people(conn)}


def _owner(session: Session) -> None:
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can invite people")


@router.get("/invites")
def invites(session: Session = Depends(current_session)) -> dict:
    """Invites still waiting to be used: who made each, when, when it expires."""
    _owner(session)
    return {"links": auth.pending_join_links(session, device=False)}


@router.post("/invites/{link_id}/cancel")
def cancel_invite(link_id: str, session: Session = Depends(current_session)) -> dict:
    _owner(session)
    if not auth.cancel_join_link(session, link_id, device=False):
        raise HTTPException(status_code=404, detail="no such link")
    return {"links": auth.pending_join_links(session, device=False)}


@router.post("/invites")
def invite(session: Session = Depends(current_session)) -> dict:
    """A join link for ONE new member of this workspace. Owner only."""
    _owner(session)
    return auth.create_join_link(session, device=False)


@router.post("/members/{user_id}/sign-out")
def sign_out_member(user_id: UUID, request: Request,
                    session: Session = Depends(current_session)) -> dict:  # fmt: skip
    """The owner signs a member out everywhere (one who came in by a link, say)."""
    from .auth import _cross_site  # noqa: PLC0415

    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site request refused")
    if session.role != Role.OWNER or session.is_agent or session.link_id is not None:
        raise HTTPException(status_code=403, detail="Only the owner signs a person out")
    with db.tenant_conn(session) as conn:
        row = db.query_one(conn, "SELECT role FROM users WHERE id = %s", (user_id,))
    if row is None or row["role"] != Role.MEMBER:
        raise HTTPException(status_code=404, detail="It’s no longer there")
    app_links.sign_out_person(session, user_id)
    return {"ok": True}
