"""/api/workspace — server folders linked read-only (the self-hosted door).

* ``GET /workspace`` → ``{enabled, allowed:[path], linked:[{path, name, exists}]}``
  (``allowed`` — the operator's ``WORKSPACE_ROOTS`` — only for the owner)
* ``POST /workspace/scan {path}`` → ``{path, name, root, is_dir, files:[{relative_path,
  ext, bytes, kind}], total_files, total_bytes, truncated, kinds, adjacent:[{name,
  path, is_dir, count, kind}]}`` — names and sizes only; nothing stored (owner only)
* ``POST /workspace/link {paths}`` / ``POST /workspace/unlink {path}`` →
  ``{linked}`` via the audited ``workspace.link`` / ``workspace.unlink`` (owner only)
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, tools
from ..auth import current_session
from ..session import Role, Session
from ..tools import workspace as ws

router = APIRouter(prefix="/workspace", tags=["workspace"])


class ScanIn(BaseModel):
    path: str = Field(min_length=1, max_length=4000)


class LinkIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=20)


class UnlinkIn(BaseModel):
    path: str = Field(min_length=1, max_length=4000)


def _owner(session: Session) -> None:
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can link folders")


def _linked(conn) -> list[dict]:
    out = []
    for raw in ws.stored_roots(conn):
        p = Path(raw)
        out.append({"path": raw, "name": p.name or raw, "exists": p.is_dir()})
    return out


@router.get("")
def get_workspace(session: Session = Depends(current_session)) -> dict:
    roots = ws.operator_roots()
    with db.tenant_conn(session) as conn:
        return {
            "enabled": bool(roots),
            "allowed": [str(r) for r in roots] if session.role == Role.OWNER else [],
            "linked": _linked(conn),
        }


@router.post("/scan")
def scan(body: ScanIn, session: Session = Depends(current_session)) -> dict:
    _owner(session)
    try:
        return ws.scan(body.path)
    except ws.WorkspaceDenied as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


def _call(name: str, payload: dict, session: Session) -> dict:
    _owner(session)
    with db.tenant_conn(session) as conn:
        try:
            tools.call(name, payload, conn=conn, session=session)
        except tools.ToolError as e:
            if isinstance(e.original, (ws.WorkspaceDenied, ValueError)):
                raise HTTPException(status_code=400, detail=str(e.original)) from None
            raise
        return {"linked": _linked(conn)}


@router.post("/link")
def link(body: LinkIn, session: Session = Depends(current_session)) -> dict:
    return _call("workspace.link", {"paths": body.paths}, session)


@router.post("/unlink")
def unlink(body: UnlinkIn, session: Session = Depends(current_session)) -> dict:
    return _call("workspace.unlink", {"path": body.path}, session)
