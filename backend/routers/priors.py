# OWNER: PRIORS
"""/api/priors — what the system learned, with provenance, and the human door.

* ``GET /priors`` → ``{fields: PriorField[], facets: {key,label,description}[],
  forgotten: (PriorField & {undo, held})[]}`` (``forgotten``: what can still be
  put back; ``held`` = the value it had, ``undo`` = the forget to take back)
* ``POST /priors/{id}/confirm {value?}`` → PriorField + ``{undo, kept}`` (via tool
  ``priors.confirm``); ``undo`` is the action id that takes this press back
* ``POST /priors/{id}/forget`` → the same (via tool ``priors.forget``)
* ``POST /priors/{id}/unconfirm`` → the same (via tool ``priors.unconfirm``)
* ``POST /priors/{id}/undo {action_id}`` → PriorField + ``{undo: null, kept}``
  (via tool ``priors.undo``); ``kept``: plain sentences for what stays as it is
* ``POST /priors/compile`` → ``{changed}``
* ``GET /priors/feed`` → ``{corrections: [...]}``; each has ``label``, a plain
  sentence (the signature is for code, never shown)
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel

from .. import db, tools
from ..auth import current_session
from ..priors import catalog, store
from ..priors import confirm as door
from ..priors.decay import decayed_support
from ..priors.views import iso as _iso
from ..priors.views import prior_fields, prior_fields_by_id
from ..session import Session
from ..tools import priors as _prior_tools  # noqa: F401 — registers priors.*

router = APIRouter(prefix="/priors", tags=["priors"])


class UndoBody(BaseModel):
    action_id: UUID


# Facets always listed (created lazily so they carry labels from the catalog).
CORE_FACETS = ("gates", "capabilities", "media", "style")


def _one(conn, field_id: str) -> dict[str, Any]:
    rows = prior_fields(conn, field_id=field_id, include_forgotten=True)
    if not rows:
        raise HTTPException(status_code=404, detail="prior not found")
    return rows[0]


@router.get("")
def list_priors(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        for key in CORE_FACETS:
            store.ensure_facet(conn, key)
        fields = prior_fields(conn)
        facets = db.query(conn, "SELECT key, label, description FROM facets ORDER BY key")
        gone = door.restorable(conn)
        by_id = prior_fields_by_id(conn, [g["field_id"] for g in gone])
        forgotten = [
            {**by_id[g["field_id"]], "undo": g["action_id"], "held": g["held"]}
            for g in gone
            if g["field_id"] in by_id
        ]
    order = {k: i for i, k in enumerate(CORE_FACETS)}
    facets.sort(key=lambda f: (order.get(f["key"], len(order)), f["key"]))
    return {"fields": fields, "facets": facets, "forgotten": forgotten}


def _call(name: str, payload: dict, session: Session, field_id: UUID) -> dict:
    """Run a confirm-door tool (audited) and return the field as PriorField,
    with ``undo`` (the action id that takes this press back) and ``kept``."""
    with db.tenant_conn(session) as conn:
        if store.get_field(conn, field_id) is None:
            raise HTTPException(status_code=404, detail="prior not found")
        try:
            out = tools.call(name, payload, conn=conn, session=session)
        except tools.ToolValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except tools.ToolError as e:
            original = e.original
            if isinstance(original, PermissionError):
                raise HTTPException(status_code=403, detail=str(original)) from None
            if isinstance(original, LookupError):
                raise HTTPException(status_code=404, detail="prior not found") from None
            if isinstance(original, ValueError):
                raise HTTPException(status_code=400, detail=str(original)) from None
            raise
        undo = getattr(out, "undo", None)
        return {
            **_one(conn, str(field_id)),
            "undo": undo["action_id"] if undo else None,
            "kept": list(getattr(out, "kept", None) or []),
        }


@router.post("/compile")
def compile_priors(session: Session = Depends(current_session)) -> dict:
    from ..priors_ai import agent  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        return agent.compile(conn, session, reason="manual")


@router.post("/{field_id}/confirm")
def confirm_prior(
    field_id: UUID,
    body: dict | None = Body(default=None),
    session: Session = Depends(current_session),
) -> dict:
    payload: dict[str, Any] = {"field_id": str(field_id)}
    if body and "value" in body and body["value"] is not None:
        payload["value"] = body["value"]
    return _call("priors.confirm", payload, session, field_id)


@router.post("/{field_id}/forget")
def forget_prior(field_id: UUID, session: Session = Depends(current_session)) -> dict:
    return _call("priors.forget", {"field_id": str(field_id)}, session, field_id)


@router.post("/{field_id}/unconfirm")
def unconfirm_prior(field_id: UUID, session: Session = Depends(current_session)) -> dict:
    return _call("priors.unconfirm", {"field_id": str(field_id)}, session, field_id)


@router.post("/{field_id}/undo")
def undo_prior(
    field_id: UUID, body: UndoBody, session: Session = Depends(current_session)
) -> dict:
    payload = {"action_id": str(body.action_id), "field_id": str(field_id)}
    return _call("priors.undo", payload, session, field_id)


@router.get("/feed")
def feed(limit: int = 200, session: Session = Depends(current_session)) -> dict:
    limit = max(1, min(limit, 500))
    now = datetime.now(UTC)
    with db.tenant_conn(session) as conn:
        rows = db.query(
            conn, "SELECT * FROM corrections ORDER BY last_seen_at DESC LIMIT %s", (limit,)
        )
        names = {
            f"project:{p['id']}": p["name"] for p in db.query(conn, "SELECT id, name FROM projects")
        }
    return {
        "corrections": [
            {
                "id": str(r["id"]),
                # what a person reads: a plain sentence, and where it was seen
                "label": catalog.correction_sentence(r)
                + (f" ({names[r['scope_ref']]})" if r["scope_ref"] in names else ""),
                "signature": r["signature"],
                "facet": r["facet"],
                "field": r["field"],
                "scope_kind": r["scope_kind"],
                "scope_ref": r["scope_ref"],
                "kind": r["kind"],
                "from_value": r["from_value"],
                "to_value": r["to_value"],
                "support": r["support"],
                "total": r["total"],
                "decayed_support": round(decayed_support(r["support"], r["last_seen_at"], now), 3),
                "first_seen_at": _iso(r["first_seen_at"]),
                "last_seen_at": _iso(r["last_seen_at"]),
                "evidence": r["evidence"] or [],
            }
            for r in rows
        ]
    }
