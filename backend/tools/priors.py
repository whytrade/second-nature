# OWNER: PRIORS
"""Audited tools for the confirm door: ``priors.confirm``, ``priors.forget``,
``priors.unconfirm`` and ``priors.undo``.

The router (and the engine, when a ``fact`` proposal is accepted) goes through
``tools.call(...)`` so every human confirmation lands in ``tool_call_log`` in
the same transaction as the write. Registered under pack ``priors`` (not
``core``) so they are never offered to a planner or a run as task tools; the
confirm door also refuses system sessions outright.

Each press returns an ``undo`` record (``backend/priors/confirm.py``) that lands
in its audit row; ``priors.undo`` reads it back from there. A press the engine
makes while resolving a ``fact`` proposal leaves that proposal out of the
record: its decision is the engine's, and an undo here never reopens it.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel

from .. import db
from ..db import TenantConn
from ..priors import confirm as door
from ..priors import store
from ..session import Session
from .registry import ToolContext, tool


class ConfirmIn(BaseModel):
    field_id: UUID
    # Omitted (or null) = confirm the current derived value; given = edit-then-confirm.
    value: Any = None


class ForgetIn(BaseModel):
    field_id: UUID


class UndoIn(BaseModel):
    # the ``undo.action_id`` a press returned
    action_id: UUID
    field_id: UUID | None = None


class PriorOut(BaseModel):
    field_id: UUID
    facet: str
    field: str
    trust: str
    value: Any = None
    forgotten: bool = False
    # what an undo needs (kept in this audit row); None when nothing changed
    undo: dict[str, Any] | None = None
    # set by priors.undo: the action taken back, and what stays as it is
    undid: str | None = None
    kept: list[str] = []


def _out(row: dict[str, Any], ctx: ToolContext | None = None) -> PriorOut:
    rec = row.get("undo")
    if rec is not None and ctx is not None and ctx.proposal_id is not None:
        rec = {**rec, "facts": [p for p in rec["facts"] if p["id"] != str(ctx.proposal_id)]}
    return PriorOut(
        field_id=row["id"],
        facet=row["facet"],
        field=row["field"],
        trust=row["trust"],
        value=store.effective_value(row),
        forgotten=row["forgotten_at"] is not None,
        undo=rec,
        undid=row.get("undid"),
        kept=row.get("kept") or [],
    )


@tool(
    name="priors.confirm",
    description="Confirm a learned prior (optionally with an edited value). Human only.",
    effect="write",
    pack="priors",
)
def confirm_prior(
    inp: ConfirmIn, *, conn: TenantConn, session: Session, ctx: ToolContext
) -> PriorOut:
    return _out(door.confirm(conn, session, inp.field_id, inp.value), ctx)


def _rejected_fact(conn: TenantConn, ctx: ToolContext, field_id: UUID) -> bool:
    """Is this call the engine applying a rejected ``fact`` proposal for this field?"""
    if ctx.proposal_id is None:
        return False
    p = db.query_one(
        conn, "SELECT kind, payload FROM proposals WHERE id = %s", (ctx.proposal_id,)
    )
    return bool(
        p and p["kind"] == "fact" and (p["payload"] or {}).get("field_id") == str(field_id)
    )


@tool(
    name="priors.forget",
    description="Forget a learned prior: clears its values and the evidence behind it. Human only.",
    effect="write",
    pack="priors",
)
def forget_prior(
    inp: ForgetIn, *, conn: TenantConn, session: Session, ctx: ToolContext
) -> PriorOut:
    # Rejecting a "Learned: …" proposal declines the learned value, never the
    # human's: on a contested field it keeps the confirmed value, and on a
    # confirmed field it changes nothing.
    if _rejected_fact(conn, ctx, inp.field_id):
        row = store.get_field(conn, inp.field_id)
        if row is not None and row["trust"] == "contested":
            return _out(
                door.resolve_contest(conn, session, inp.field_id, keep="confirmed"), ctx
            )
        if row is not None and row["trust"] == "confirmed":
            return _out(row)
    return _out(door.forget(conn, session, inp.field_id), ctx)


@tool(
    name="priors.unconfirm",
    description="Take a confirmation back: the prior reads what was learned again. Human only.",
    effect="write",
    pack="priors",
)
def unconfirm_prior(inp: ForgetIn, *, conn: TenantConn, session: Session) -> PriorOut:
    return _out(door.unconfirm(conn, session, inp.field_id))


@tool(
    name="priors.undo",
    description="Take a confirm, forget or unconfirm back, exactly as it was. Human only.",
    effect="write",
    pack="priors",
)
def undo_prior(inp: UndoIn, *, conn: TenantConn, session: Session) -> PriorOut:
    return _out(door.undo(conn, session, inp.action_id, inp.field_id))
