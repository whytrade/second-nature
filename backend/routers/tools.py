"""/api/tools (what this tenant can use) and /api/tool-calls (the audit log)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from .. import db, packs, tools
from ..auth import current_session
from ..session import Session

router = APIRouter(tags=["tools"])


@router.get("/tools")
def list_tools(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        regs = [tools.get(name, conn) for name in packs.all_tools_for(conn)]
    out = []
    for t in regs:
        out.append(
            {
                "name": t.name,
                "description": t.description,
                "effect": t.effect,
                "pack": t.pack,
                "input_schema": t.input_model.model_json_schema(),
            }
        )
    return {"tools": out}


def _iso(v):
    return v.isoformat() if v is not None else None


@router.get("/tool-calls")
def tool_calls(
    limit: int = Query(default=50, ge=1, le=500),
    tool: str | None = None,
    session: Session = Depends(current_session),
) -> dict:
    with db.tenant_conn(session) as conn:
        rows = db.query(
            conn,
            """
            SELECT id, tool, input, output, status, error, duration_ms, user_id, run_id,
                   proposal_id, access_key_name, linked_server_id, created_at
            FROM tool_call_log
            WHERE (%s::text IS NULL OR tool = %s::text)
            ORDER BY created_at DESC, id DESC
            LIMIT %s
            """,
            (tool, tool, limit),
        )
    return {
        "tool_calls": [
            {
                **r,
                "id": str(r["id"]),
                "user_id": str(r["user_id"]) if r["user_id"] else None,
                "run_id": str(r["run_id"]) if r["run_id"] else None,
                "proposal_id": str(r["proposal_id"]) if r["proposal_id"] else None,
                "linked_server_id": str(r["linked_server_id"]) if r["linked_server_id"] else None,
                "created_at": _iso(r["created_at"]),
            }
            for r in rows
        ]
    }
