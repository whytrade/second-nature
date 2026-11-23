# OWNER: PRIORS
"""PriorField serialisation (the web contract), shared by ``/api/priors`` and
onboarding's reveal beat.

* ``prior_fields(conn, *, facet=None, field_id=None, include_forgotten=False)``
* ``serialize_fields(conn, rows)`` / ``serialize_field(conn, row)``

``scope_label`` resolves ``project:<id>`` / ``person:<id>`` / ``task:<id>`` to
names; ``evidence`` carries the titles of the proposals a value was learned
from.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from .. import db
from . import catalog, store

TRUST_ORDER = {"contested": 0, "derived": 1, "confirmed": 2, "stale": 3}


def iso(v: datetime | None) -> str | None:
    return v.astimezone(UTC).isoformat() if v else None


def _scope_labels(conn, rows: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    refs = {(r["scope_kind"], r["scope_ref"]) for r in rows}
    ids: dict[str, set[str]] = {"project": set(), "person": set(), "task": set()}
    for _, ref in refs:
        if ":" in ref:
            kind, ident = ref.split(":", 1)
            if kind in ids:
                ids[kind].add(ident)
    names: dict[str, str] = {}

    def _lookup(sql: str, keys: set[str], prefix: str) -> None:
        valid = [k for k in keys if _is_uuid(k)]
        if valid:
            for row in db.query(conn, sql, (valid,)):
                names[f"{prefix}:{row['id']}"] = row["label"]

    _lookup("SELECT id, name AS label FROM projects WHERE id = ANY(%s::uuid[])", ids["project"], "project")
    _lookup("SELECT id, name AS label FROM people WHERE id = ANY(%s::uuid[])", ids["person"], "person")
    _lookup(
        """
        SELECT t.id, p.key || '-' || t.seq || ' ' || t.title AS label
        FROM tasks t JOIN projects p ON p.tenant_id = t.tenant_id AND p.id = t.project_id
        WHERE t.id = ANY(%s::uuid[])
        """,
        ids["task"],
        "task",
    )
    out = {}
    for kind, ref in refs:
        if kind == "org":
            out[(kind, ref)] = "Whole organisation"
        elif kind == "party_class" and ref.startswith("kind:"):
            out[(kind, ref)] = f"{ref.split(':', 1)[1].capitalize()} tasks"
        else:
            out[(kind, ref)] = names.get(ref, ref or kind)
    return out


def _is_uuid(s: str) -> bool:
    try:
        UUID(s)
        return True
    except ValueError:
        return False


def _evidence(conn, rows: list[dict[str, Any]]) -> dict[str, str]:
    ids = {str(e) for r in rows for e in (r["derived_evidence"] or []) if _is_uuid(str(e))}
    if not ids:
        return {}
    found = db.query(
        conn, "SELECT id, title FROM proposals WHERE id = ANY(%s::uuid[])", (list(ids),)
    )
    return {str(p["id"]): p["title"] for p in found}


def prior_fields(
    conn,
    *,
    facet: str | None = None,
    field_id: Any = None,
    include_forgotten: bool = False,
) -> list[dict[str, Any]]:
    """PriorField dicts for this tenant (optionally one facet or one field).
    Forgotten fields are omitted unless ``include_forgotten``."""
    rows = db.query(
        conn,
        """
        SELECT ff.*, f.key AS facet, f.label AS facet_label
        FROM facet_fields ff JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE (%s OR ff.forgotten_at IS NULL)
          AND (%s::text IS NULL OR f.key = %s)
          AND (%s::uuid IS NULL OR ff.id = %s::uuid)
        """,
        (
            include_forgotten,
            facet,
            facet,
            str(field_id) if field_id else None,
            str(field_id) if field_id else None,
        ),
    )
    return serialize_fields(conn, rows)


def prior_fields_by_id(conn, ids: list[str]) -> dict[str, dict[str, Any]]:
    """PriorField dicts for these field ids (forgotten included), keyed by id."""
    valid = [i for i in ids if _is_uuid(i)]
    if not valid:
        return {}
    rows = db.query(
        conn,
        """
        SELECT ff.*, f.key AS facet, f.label AS facet_label
        FROM facet_fields ff JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE ff.id = ANY(%s::uuid[])
        """,
        (valid,),
    )
    return {f["id"]: f for f in serialize_fields(conn, rows)}


def serialize_field(conn, row: dict[str, Any]) -> dict[str, Any]:
    """One facet_fields row (joined with ``facet``/``facet_label``, or not) →
    PriorField."""
    if "facet" not in row:
        row = store.get_field(conn, row["id"]) or row
    return serialize_fields(conn, [row])[0]


def serialize_fields(conn, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """facet_fields rows (with ``facet`` and ``facet_label`` joined in) →
    PriorField dicts, sorted by facet, then contested/derived/confirmed/stale."""
    scopes = _scope_labels(conn, rows)
    titles = _evidence(conn, rows)
    out = []
    for r in rows:
        out.append(
            {
                "id": str(r["id"]),
                "facet": r["facet"],
                "facet_label": r["facet_label"] or catalog.facet_label(r["facet"])[0],
                "field": r["field"],
                "label": r["label"] or catalog.field_label(r["facet"], r["field"]),
                "mode": r["mode"],
                "scope_kind": r["scope_kind"],
                "scope_ref": r["scope_ref"],
                "scope_label": scopes[(r["scope_kind"], r["scope_ref"])],
                "value": store.effective_value(r),
                "derived_value": r["derived_value"],
                "confirmed_value": r["confirmed_value"],
                "trust": r["trust"],
                "support": r["derived_support"],
                "total": r["derived_total"],
                "reason": r["derived_reason"],
                "evidence": [
                    {"proposal_id": str(e), "title": titles[str(e)]}
                    for e in (r["derived_evidence"] or [])
                    if str(e) in titles
                ],
                "compiled_at": iso(r["compiled_at"]),
                "confirmed_at": iso(r["confirmed_at"]),
                "source": r["source"],
                "forgotten": r["forgotten_at"] is not None,
            }
        )
    out.sort(key=lambda f: (f["facet"], TRUST_ORDER.get(f["trust"], 9), f["label"]))
    return out
