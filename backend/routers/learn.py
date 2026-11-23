"""/api/learn — skills learned from a person's own sessions (``engine.learn``).

* ``GET  /learn``                      → ``learn_views.overview``
* ``GET  /learn/suggestions``          → ``{sessions: [...]}``: a few worth learning from
* ``GET  /learn/session/{session_id}`` → ``{id, status, doing}`` of the one learning from it
* ``GET  /learn/{id}``                 → ``learn_views.detail``
* ``POST /learn {session_id}``         → start (``learn.start``)
* ``POST /learn/{id}/accept {text?}``  → (the person's edit first) accept its proposal
* ``POST /learn/{id}/send-back {words}`` → send its proposal back with those words
* ``POST /learn/{id}/drop``            → drop (a waiting one through its proposal)
* ``POST /learn/{id}/restore`` · ``/unaccept`` · ``/resume``
* ``PUT  /learn/{id}/text {text}``     → the person's own version of the text

Every write is a person's tool call (audited); a waiting skill is decided by
resolving its ``skill`` proposal, like any other decision.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, tools
from ..auth import current_session
from ..engine import learn, learn_views
from ..engine import proposals as props
from ..engine.http import errors
from ..session import Session
from ..tools import learn as _learn_tools  # noqa: F401 — registers learn.*

router = APIRouter(prefix="/learn", tags=["learn"])


class StartIn(BaseModel):
    session_id: UUID


class AcceptIn(BaseModel):
    text: str | None = Field(default=None, max_length=20000)


class WordsIn(BaseModel):
    words: str = Field(min_length=1, max_length=2000)


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@contextmanager
def _plain() -> Iterator[None]:
    """A state that does not allow this is a 409 with its own plain words."""
    try:
        with errors():
            yield
    except HTTPException:
        raise


def _call(conn, session: Session, name: str, payload: dict) -> None:
    try:
        tools.call(name, payload, conn=conn, session=session)
    except tools.ToolError as e:
        if isinstance(e.original, learn.NotNow):
            raise HTTPException(status_code=409, detail=str(e.original)) from e
        raise


def _detail(conn, did) -> dict:
    out = learn_views.detail(conn, did)
    if out is None:
        raise HTTPException(status_code=404, detail="no such skill")
    return out


def _pending(conn, did) -> dict:
    d = learn.get(conn, did)
    if d is None:
        raise HTTPException(status_code=404, detail="no such skill")
    p = learn.pending_proposal(conn, d)
    if p is None:
        raise HTTPException(status_code=409, detail="This isn't waiting for you")
    return p


@router.get("")
def overview(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return learn_views.overview(conn)


@router.get("/suggestions")
def suggestions(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return {"sessions": learn_views.suggestions(conn)}


@router.get("/session/{session_id}")
def by_session(session_id: UUID, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return learn_views.by_session(conn, session_id)


@router.get("/{did}")
def detail(did: UUID, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return _detail(conn, did)


@router.post("")
def start(body: StartIn, session: Session = Depends(current_session)) -> dict:
    with _plain(), db.tenant_conn(session) as conn:
        try:
            out = tools.call("learn.start", {"session_id": str(body.session_id)}, conn=conn, session=session)
        except tools.ToolError as e:
            if isinstance(e.original, learn.NotNow):
                raise HTTPException(status_code=409, detail=str(e.original)) from e
            raise
        return _detail(conn, out.distillation_id)


@router.post("/{did}/accept")
def accept(did: UUID, body: AcceptIn | None = None, session: Session = Depends(current_session)) -> dict:
    with _plain(), db.tenant_conn(session) as conn:
        text = (body.text if body else None) or ""
        if text.strip():
            _call(conn, session, "learn.edit", {"distillation_id": str(did), "text": text})
        p = _pending(conn, did)
        props.resolve_proposal(conn, session, p["id"], "accept")
        return _detail(conn, did)


@router.post("/{did}/send-back")
def send_back(did: UUID, body: WordsIn, session: Session = Depends(current_session)) -> dict:
    with _plain(), db.tenant_conn(session) as conn:
        p = _pending(conn, did)
        props.resolve_proposal(conn, session, p["id"], "reject", note=body.words.strip())
        return _detail(conn, did)


@router.post("/{did}/drop")
def drop(did: UUID, session: Session = Depends(current_session)) -> dict:
    with _plain(), db.tenant_conn(session) as conn:
        d = learn.get(conn, did)
        if d is None:
            raise HTTPException(status_code=404, detail="no such skill")
        p = learn.pending_proposal(conn, d)
        if p is not None:
            props.resolve_proposal(conn, session, p["id"], "reject", destination="not_doing")
        else:
            _call(conn, session, "learn.drop", {"distillation_id": str(did)})
        return _detail(conn, did)


def _one(name: str):
    def act(did: UUID, session: Session = Depends(current_session)) -> dict:
        with _plain(), db.tenant_conn(session) as conn:
            _call(conn, session, f"learn.{name}", {"distillation_id": str(did)})
            return _detail(conn, did)

    act.__name__ = name
    return act


router.post("/{did}/restore")(_one("restore"))
router.post("/{did}/unaccept")(_one("unaccept"))
router.post("/{did}/resume")(_one("resume"))


@router.put("/{did}/text")
def edit(did: UUID, body: TextIn, session: Session = Depends(current_session)) -> dict:
    with _plain(), db.tenant_conn(session) as conn:
        _call(conn, session, "learn.edit", {"distillation_id": str(did), "text": body.text})
        return _detail(conn, did)
