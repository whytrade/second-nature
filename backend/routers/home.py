"""/api/home — NEEDS YOU / IN FLIGHT / DONE TODAY."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from .. import db
from ..auth import current_session
from ..engine import views
from ..session import Session

router = APIRouter(prefix="/home", tags=["home"])


@router.get("")
def home(session: Session = Depends(current_session)) -> dict:
    from .. import desktop_app  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        out = views.home(conn)
    # the desktop app's newest version per kind of computer: an app open on this page
    # learns of a newer one from here (no poll of its own), and takes it when asked
    out["apps"] = desktop_app.versions()
    return out
