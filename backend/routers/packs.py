"""/api/packs — local, vetted packs and per-tenant install."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .. import db, packs
from ..auth import current_session
from ..session import Session

router = APIRouter(prefix="/packs", tags=["packs"])


@router.get("")
def list_packs(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return {"packs": packs.pack_list(conn)}


@router.post("/{key}/install")
def install_pack(key: str, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        try:
            packs.install(conn, session, key)
        except packs.UnknownPack:
            raise HTTPException(status_code=404, detail=f"no local pack named {key!r}") from None
        pack = next(p for p in packs.pack_list(conn) if p["key"] == key)
    return {"pack": pack}
