"""/api/views — the pages installed packs declare as data (``backend/packs/views.py``).

* ``GET /views`` — this workspace's pack views (installed packs only); for an
  owner also ``failed``: each view that does not show, with the reason.
* ``GET /views/{pack}/{view}`` — one view with its rows: each section's read
  tool runs through ``tools.call`` as the person looking (audited). A view
  that does not show is a 404 whose detail, for an owner, says why.
* ``POST /views/{pack}/{view}/{section}/run`` — a row's verb (``row`` given)
  or the section's control. send/spend/delete/publish never run from here:
  they ask a person at the run gate, as the engine does for any task.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, tools
from ..auth import current_session
from ..packs import views
from ..session import Role, Session

router = APIRouter(prefix="/views", tags=["views"])


def _not_here(session: Session, e: LookupError) -> HTTPException:
    """404; an owner (the person adding a view) reads why it does not show."""
    reason = e.reason if isinstance(e, views.NotShown) and session.role == Role.OWNER else None
    return HTTPException(status_code=404, detail=reason or "No such page here")


@router.get("")
def list_views(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        out: dict = {"views": [views.summary(v) for v in views.for_tenant(conn)]}
        if session.role == Role.OWNER:
            out["failed"] = [views.failure(f) for f in views.failed_for(conn)]
        return out


@router.get("/{pack}/{key}")
def read_view(pack: str, key: str, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        try:
            view = views.find(conn, pack, key)
        except LookupError as e:
            raise _not_here(session, e) from None
        return views.read(conn, session, view)


class RunIn(BaseModel):
    row: dict[str, Any] | None = None
    input: dict[str, Any] = Field(default_factory=dict)


@router.post("/{pack}/{key}/{section}/run")
def run(pack: str, key: str, section: str, body: RunIn,
        session: Session = Depends(current_session)) -> dict:  # fmt: skip
    try:
        with db.tenant_conn(session) as conn:
            try:
                view = views.find(conn, pack, key)
            except LookupError as e:
                raise _not_here(session, e) from None
            return views.run_verb(conn, session, view, section, row=body.row, asked=body.input)
    except LookupError:
        raise HTTPException(status_code=404, detail="Nothing to run there") from None
    except views.NotAsked as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    except tools.ToolValidationError as e:
        errors = json.loads(json.dumps(e.errors, default=str))
        first = errors[0] if errors else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        raise HTTPException(status_code=422, detail=f"{where}: {first.get('msg', 'not valid')}"
                            if where else "That input is not valid") from None  # fmt: skip
    except tools.GateDenied as e:
        raise HTTPException(status_code=403, detail=e.reason) from None
    except tools.ToolError as e:
        raise HTTPException(status_code=400, detail=str(e.original)[:300]) from None
