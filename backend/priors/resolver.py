"""Resolution: which value applies for facet.field at a set of scopes.

Ordering is trust BEFORE specificity: a confirmed value at ``org`` beats a
derived value at ``party``, so a guessed per-project value can never silently
override what the human confirmed. Within one trust rank the most specific
scope wins (work_item > party > party_class > org). ``contested`` ranks with
``confirmed`` and resolves to the confirmed value. ``stale`` and forgotten
fields never resolve.

``resolve_confirmed`` looks at confirmed values only — the ONLY call a gate may
use (law 4: a derived prior never gates or auto-passes anything).
"""

from __future__ import annotations

from typing import Any

from .. import db
from . import Resolved, Scope

TRUST_RANK = {"confirmed": 0, "contested": 0, "derived": 1}
SPECIFICITY = {"work_item": 0, "party": 1, "party_class": 2, "org": 3}


def applicable(scopes: list[Scope] | None) -> list[Scope]:
    out: list[Scope] = [("org", "")]
    for kind, ref in scopes or []:
        if kind in SPECIFICITY and (kind, ref or "") not in out:
            out.append((kind, ref or ""))
    return out


def _rows(conn, facet: str, field: str | None, scopes: list[Scope] | None) -> list[dict[str, Any]]:
    pairs = applicable(scopes)
    clauses = " OR ".join("(ff.scope_kind = %s AND ff.scope_ref = %s)" for _ in pairs)
    params: list[Any] = [facet]
    sql = """
        SELECT ff.*, f.key AS facet
        FROM facet_fields ff JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE f.key = %s AND ff.forgotten_at IS NULL AND ff.trust <> 'stale'
          AND (ff.confirmed_at IS NOT NULL OR ff.derived_value IS NOT NULL)
    """
    if field is not None:
        sql += " AND ff.field = %s"
        params.append(field)
    sql += f" AND ({clauses})"
    for kind, ref in pairs:
        params.extend([kind, ref])
    return db.query(conn, sql, tuple(params))


def _confirmed(row: dict[str, Any]) -> bool:
    return row["confirmed_at"] is not None and row["trust"] in ("confirmed", "contested")


def _to_resolved(row: dict[str, Any]) -> Resolved:
    confirmed = _confirmed(row)
    value = row["confirmed_value"] if confirmed else row["derived_value"]
    return Resolved(
        field_id=row["id"],
        facet=row["facet"],
        field=row["field"],
        value=value,
        trust=row["trust"] if confirmed else "derived",
        mode=row["mode"],
        scope_kind=row["scope_kind"],
        scope_ref=row["scope_ref"],
        support=row["derived_support"],
        total=row["derived_total"],
    )


def _sort_key(row: dict[str, Any]) -> tuple:
    confirmed = _confirmed(row)
    stamp = row["confirmed_at"] if confirmed else row["compiled_at"]
    return (
        0 if confirmed else 1,
        SPECIFICITY.get(row["scope_kind"], 9),
        -(stamp.timestamp() if stamp else 0),
    )


def _eligible(row: dict[str, Any]) -> bool:
    return _confirmed(row) or (row["trust"] == "derived" and row["derived_value"] is not None)


def resolve(conn, facet: str, field: str, scopes: list[Scope] | None = None) -> Resolved | None:
    rows = [r for r in _rows(conn, facet, field, scopes) if _eligible(r)]
    if not rows:
        return None
    return _to_resolved(min(rows, key=_sort_key))


def resolve_confirmed(
    conn, facet: str, field: str, scopes: list[Scope] | None = None
) -> Resolved | None:
    rows = [r for r in _rows(conn, facet, field, scopes) if _confirmed(r)]
    if not rows:
        return None
    return _to_resolved(min(rows, key=_sort_key))


def resolve_all(conn, facet: str, scopes: list[Scope] | None = None) -> list[Resolved]:
    best: dict[str, dict[str, Any]] = {}
    for r in _rows(conn, facet, None, scopes):
        if not _eligible(r):
            continue
        cur = best.get(r["field"])
        if cur is None or _sort_key(r) < _sort_key(cur):
            best[r["field"]] = r
    return [_to_resolved(best[k]) for k in sorted(best)]
