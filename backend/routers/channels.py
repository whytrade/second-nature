"""/api/channels/web — the in-app message box (inbound) and its outbox."""

from __future__ import annotations

import importlib

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import db
from ..auth import current_session
from ..channels import InboundMessage
from ..channels.web import web
from ..session import Session

router = APIRouter(prefix="/channels", tags=["channels"])


class InboundIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def _views():
    try:
        return importlib.import_module("backend.engine.views")
    except ImportError:
        return None


def _task_out(conn, task: dict) -> dict:
    views = _views()
    row = views.task_row(conn, task["id"]) if views and hasattr(views, "task_row") else None
    return row or {
        "id": str(task["id"]),
        "ref": task.get("ref"),
        "kind": task["kind"],
        "title": task["title"],
        "status": task["status"],
        "stage": task["stage"],
    }


def _proposal_out(conn, proposal: dict) -> dict:
    views = _views()
    row = views.proposal(conn, proposal["id"]) if views and hasattr(views, "proposal") else None
    return row or {
        "id": str(proposal["id"]),
        "kind": proposal["kind"],
        "title": proposal["title"],
        "body": proposal["body"],
        "status": proposal["status"],
    }


@router.get("")
def list_channels(session: Session = Depends(current_session)) -> dict:
    """The doors and their state. Never returns a token or a handle list."""
    import os  # noqa: PLC0415

    from ..channels import imessage, telegram  # noqa: PLC0415

    token = bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip())
    chats = telegram.parse_allowed(os.environ.get("TELEGRAM_ALLOWED_CHATS", ""))
    im_ok, im_why = imessage.availability()
    handles = imessage.parse_allowed(os.environ.get("IMESSAGE_ALLOWED_HANDLES", ""))
    return {
        "channels": [
            {"key": "web", "name": "Web", "enabled": True, "configured": True,
             "detail": "the message box in this app"},
            {"key": "telegram", "name": "Telegram", "enabled": token,
             "configured": token and bool(chats),
             "detail": (f"{len(chats)} allowed chat{'s' * (len(chats) != 1)}; runs as "
                        "python -m backend.channels.telegram") if token
                       else "set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_CHATS"},
            {"key": "imessage", "name": "iMessage", "enabled": im_ok,
             "configured": bool(handles),
             "detail": (f"{im_why}; {len(handles)} allowed handle{'s' * (len(handles) != 1)}"
                        if im_ok else im_why)},
        ]
    }  # fmt: skip


@router.post("/web/inbound")
def web_inbound(body: InboundIn, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        try:
            result = web.inbound(
                conn,
                session,
                InboundMessage(channel="web", text=body.text, sender=session.email or session.name),
            )
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        out: dict = {"message_id": result.message_id}
        if result.task is not None:
            out["task"] = _task_out(conn, result.task)
        if result.proposal is not None:
            out["proposal"] = _proposal_out(conn, result.proposal)
        if result.project is not None:
            out["project"] = {
                "id": str(result.project["id"]),
                "key": result.project.get("key"),
                "name": result.project["name"],
            }
    return out


@router.get("/web/outbox")
def web_outbox(
    limit: int = Query(default=20, ge=1, le=100), session: Session = Depends(current_session)
) -> dict:
    with db.tenant_conn(session) as conn:
        return {"prompts": [p.as_dict() for p in web.outbox(conn, limit)]}
