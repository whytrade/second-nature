"""/api/mark — what a signed-out page draws a workspace's mark from.

Only through one of that workspace's own live links (reading it never uses it):

* ``GET /mark/join/{token}`` → ``{id, name, color, logo}`` for a join link (an
  invite, or your own device's).
* ``POST /mark/get {code}`` → the same for a "get the app" link; failed codes
  count against the same limit as the page's own peek.

``logo`` is a data URL of the workspace's PNG (``backend/workspace_logo.py``) or
None (the page then draws the mark from the name). A signed-in page uses
``/auth/me`` and ``/settings/workspace/logo`` instead.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import auth, workspace_logo

router = APIRouter(prefix="/mark", tags=["mark"])

_TOKEN = r"[A-Za-z0-9_\-]{16,128}"
_NO_STORE = {"Cache-Control": "no-store"}
_GONE = "This link no longer works"


@router.get("/join/{token}")
def join_mark(token: str) -> JSONResponse:
    tenant = auth.join_link_tenant(token) if re.fullmatch(_TOKEN, token) else None
    if tenant is None:
        raise HTTPException(status_code=400, detail=_GONE)
    return JSONResponse(workspace_logo.mark_of(tenant), headers=_NO_STORE)


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)


@router.post("/get")
def get_mark(body: CodeIn, request: Request) -> JSONResponse:
    from .. import app_links  # noqa: PLC0415

    who = auth.request_address(request)
    if app_links.link_tries.blocked(who):
        raise HTTPException(status_code=429, detail="Too many tries. Wait a few minutes.")
    try:  # (the page reads the mark when it opens, while the link still opens for anyone)
        ok = app_links.peek(body.code, None) is not None
        row = app_links._by_code(body.code) if ok else None  # noqa: SLF001 — whose link
    except Exception:  # noqa: BLE001 — a link that cannot be read is no link
        row = None
    if row is None:
        app_links.link_tries.failed(who)
        raise HTTPException(status_code=400, detail=_GONE)
    return JSONResponse(workspace_logo.mark_of(row["tenant_id"]), headers=_NO_STORE)
