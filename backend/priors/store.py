"""facet_fields storage — the compiler's write door.

``upsert_derived`` writes ONLY the ``derived_*`` columns (plus trust,
compiled_at, label, mode, source, and clears ``forgotten_at`` when fresh
evidence revives a forgotten field). The human-owned ``confirmed_*`` columns
are written only by ``backend/priors/confirm.py``; a meta test enforces it.

Trust transitions on recompile:

* no confirmation → ``derived``
* confirmation equal to the new derived value → stays ``confirmed``
* confirmation differs from a NEW/CHANGED derived value → ``contested``
* confirmation differs from the SAME derived value the human already saw
  (overrode on confirm, or dismissed a contest) → stays ``confirmed``
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from .. import db
from . import catalog
from .diff import same

# upsert_derived change kinds. NEW/CHANGED/CONTESTED raise a fact proposal.
NEW, CHANGED, CONTESTED, UNCHANGED, AGREES = "new", "changed", "contested", "unchanged", "agrees"
RAISES = (NEW, CHANGED, CONTESTED)


def ensure_facet(conn, key: str) -> dict[str, Any]:
    label, description = catalog.facet_label(key)
    db.execute(
        conn,
        """
        INSERT INTO facets (tenant_id, key, label, description) VALUES (%s, %s, %s, %s)
        ON CONFLICT (tenant_id, key) DO NOTHING
        """,
        (conn.tenant_id, key, label, description),
    )
    return db.query_one(conn, "SELECT * FROM facets WHERE key = %s", (key,))


_FIELD_SELECT = """
    SELECT ff.*, f.key AS facet, f.label AS facet_label
    FROM facet_fields ff JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
"""


def get_field(conn, field_id: UUID | str, *, lock: bool = False) -> dict[str, Any] | None:
    sql = _FIELD_SELECT + " WHERE ff.id = %s"
    if lock:
        sql += " FOR UPDATE OF ff"
    return db.query_one(conn, sql, (str(field_id),))


def find_field(
    conn, facet: str, field: str, scope_kind: str = "org", scope_ref: str = "", *, lock=False
) -> dict[str, Any] | None:
    sql = (
        _FIELD_SELECT
        + " WHERE f.key = %s AND ff.field = %s AND ff.scope_kind = %s AND ff.scope_ref = %s"
    )
    if lock:
        sql += " FOR UPDATE OF ff"
    return db.query_one(conn, sql, (facet, field, scope_kind, scope_ref))


def effective_value(row: dict[str, Any]) -> Any:
    """confirmed if set, else derived. ``confirmed_at`` is the marker (a JSON
    null confirmed value is still a confirmation)."""
    return row["confirmed_value"] if row.get("confirmed_at") is not None else row["derived_value"]


def upsert_derived(
    conn,
    *,
    facet: str,
    field: str,
    value: Any,
    scope_kind: str = "org",
    scope_ref: str = "",
    mode: str = "soft",
    label: str | None = None,
    support: int = 0,
    total: int = 0,
    evidence: list[Any] | None = None,
    reason: str | None = None,
    source: str = "compiler",
) -> tuple[dict[str, Any], str]:
    """Write a derived value. Returns ``(row, change)`` where change is one of
    new|changed|contested|unchanged|agrees."""
    f = ensure_facet(conn, facet)
    label = label or catalog.field_label(facet, field)
    evidence_json = db.Jsonb([str(e) for e in (evidence or [])])
    existing = find_field(conn, facet, field, scope_kind, scope_ref, lock=True)
    if existing is None:
        db.execute(
            conn,
            """
            INSERT INTO facet_fields
                (tenant_id, facet_id, field, label, scope_kind, scope_ref, mode,
                 derived_value, derived_support, derived_total, derived_evidence,
                 derived_reason, compiled_at, trust, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), 'derived', %s)
            """,
            (
                conn.tenant_id,
                f["id"],
                field,
                label,
                scope_kind,
                scope_ref,
                mode,
                db.Jsonb(value),
                support,
                total,
                evidence_json,
                reason,
                source,
            ),
        )
        return find_field(conn, facet, field, scope_kind, scope_ref), NEW

    was_forgotten = existing["forgotten_at"] is not None
    has_confirmation = existing["confirmed_at"] is not None and not was_forgotten
    same_as_before = (
        existing["derived_value"] is not None
        and not was_forgotten
        and same(existing["derived_value"], value)
    )
    if has_confirmation:
        if same(existing["confirmed_value"], value):
            trust, change = "confirmed", AGREES
        elif same_as_before and existing["trust"] in ("confirmed", "contested"):
            # The human already saw this exact disagreement (overrode it on
            # confirm, dismissed the contest, or it is still parked).
            trust, change = existing["trust"], UNCHANGED
        else:
            trust, change = "contested", CONTESTED
    else:
        trust = "derived"
        if existing["derived_value"] is None or was_forgotten:
            change = NEW
        else:
            change = UNCHANGED if same_as_before else CHANGED

    db.execute(
        conn,
        """
        UPDATE facet_fields SET
            derived_value = %s, derived_support = %s, derived_total = %s,
            derived_evidence = %s, derived_reason = %s, compiled_at = now(),
            trust = %s, mode = %s, source = %s, forgotten_at = NULL,
            label = CASE WHEN %s THEN %s ELSE label END
        WHERE id = %s
        """,
        (
            db.Jsonb(value),
            support,
            total,
            evidence_json,
            reason if reason is not None else existing["derived_reason"],
            trust,
            mode,
            source,
            # The model may rename a field; an empty label is always replaced.
            bool(label) and (change != UNCHANGED or not existing["label"]),
            label,
            existing["id"],
        ),
    )
    return get_field(conn, existing["id"]), change


def pending_fact_proposals(conn, field_id: UUID | str) -> list[dict[str, Any]]:
    return db.query(
        conn,
        """
        SELECT * FROM proposals
        WHERE kind = 'fact' AND status = 'pending' AND payload->>'field_id' = %s
        ORDER BY created_at
        """,
        (str(field_id),),
    )


def close_fact_proposals(
    conn,
    field_id: UUID | str,
    status: str,
    *,
    user_id: UUID | None = None,
    note: str | None = None,
    final_value: Any = None,
    has_final: bool = False,
) -> int:
    """Close every pending fact proposal for a field (accepted|rejected|superseded)."""
    from .diff import compute  # noqa: PLC0415

    n = 0
    for p in pending_fact_proposals(conn, field_id):
        final = None
        edited, delta = False, {}
        if has_final and status == "accepted":
            final = {**(p["payload"] or {}), "value": final_value}
            edited, delta = compute(p["payload"], final)
        n += db.execute(
            conn,
            """
            UPDATE proposals SET status = %s, decided_at = now(), decided_by_user_id = %s,
                decision_note = coalesce(%s, decision_note),
                final_payload = coalesce(%s, final_payload),
                edited = coalesce(edited, %s), delta = coalesce(delta, %s)
            WHERE id = %s AND status = 'pending'
            """,
            (
                status,
                user_id,
                note,
                db.Jsonb(final) if final is not None else None,
                edited if status == "accepted" else None,
                db.Jsonb(delta) if status == "accepted" else None,
                p["id"],
            ),
        )
    return n
