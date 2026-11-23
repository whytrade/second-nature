"""Reviewer read model: per-scope trust (from ``reviewer_predictions``) and
the summary Home and ``GET /api/reviewer`` show. Fixed number of queries."""

from __future__ import annotations

from typing import Any

from .. import db
from . import config, trust

FIELD_PREFIX = "delegate.review."


def thresholds() -> trust.Thresholds:
    c = config.get()
    return trust.Thresholds(
        min_samples=c.min_samples,
        min_agreement=c.min_agreement,
        miss_window=c.miss_window,
        window=c.window,
        half_life_days=c.half_life_days,
    )


def field_for(kind: str) -> str:
    return f"{FIELD_PREFIX}{kind}"


def scope_ref(project_id) -> str:
    return f"project:{project_id}"


def _samples(conn, where: str = "true", params: dict | None = None) -> list[dict]:
    return db.query(
        conn,
        f"""
        SELECT rp.kind, rp.project_id, rp.predicted, rp.actual,
            extract(epoch FROM now() - coalesce(rp.decided_at, rp.created_at)) / 86400.0 AS age
        FROM reviewer_predictions rp
        WHERE rp.actual IS NOT NULL AND {where}
        ORDER BY coalesce(rp.decided_at, rp.created_at) DESC
        """,
        params or {},
    )


def _confirmed_scopes(conn) -> set[tuple[str, str]]:
    """(kind, project_id) whose reviewer prior a person confirmed (trust
    exactly ``confirmed``: a contested prior hands nothing over)."""
    rows = db.query(
        conn,
        """
        SELECT ff.field, ff.scope_ref FROM facet_fields ff
        JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE f.key = 'gates' AND starts_with(ff.field, %s) AND ff.scope_kind = 'party'
          AND ff.trust = 'confirmed' AND ff.forgotten_at IS NULL
          AND ff.confirmed_value IS NOT DISTINCT FROM 'true'::jsonb
        """,
        (FIELD_PREFIX,),
    )
    out = set()
    for r in rows:
        if r["scope_ref"].startswith("project:"):
            out.add((r["field"][len(FIELD_PREFIX) :], r["scope_ref"].split(":", 1)[1]))
    return out


def scope_states(conn) -> list[dict[str, Any]]:
    """Every scope with settled samples or a confirmed prior, with its state."""
    rows = _samples(conn)
    confirmed = _confirmed_scopes(conn)
    by: dict[tuple[str, str], list[trust.Sample]] = {}
    for r in rows:
        key = (r["kind"], str(r["project_id"]) if r["project_id"] else "")
        by.setdefault(key, []).append(trust.Sample(r["predicted"], r["actual"], float(r["age"])))
    for c in confirmed:
        by.setdefault(c, [])
    names = {str(r["id"]): r["name"] for r in db.query(conn, "SELECT id, name FROM projects")}
    t = thresholds()
    out = []
    for (kind, pid), samples in sorted(by.items()):
        a = trust.assess(samples, prior_confirmed=(kind, pid) in confirmed, t=t)
        out.append({
            "kind": kind,
            "project": {"id": pid, "name": names.get(pid, "")} if pid else None,
            "state": a.state,
            "agreement": a.agreement,
            "samples": a.samples,
            "weight": a.weight,
            "misses": a.misses,
            "demoted": a.demoted,
        })  # fmt: skip
    return out


def scope_state(conn, kind: str, project_id) -> dict[str, Any]:
    pid = str(project_id) if project_id else ""
    for s in scope_states(conn):
        if s["kind"] == kind and ((s["project"] or {}).get("id") or "") == pid:
            return s
    return {"kind": kind, "project": None, "state": "shadow", "agreement": None, "samples": 0,
            "weight": 0.0, "misses": 0, "demoted": False}  # fmt: skip


def _agg(rows: list[dict]) -> tuple[float | None, int]:
    if not rows:
        return None, 0
    t = thresholds()
    w = [(trust.weight(float(r["age"]), t.half_life_days, t.grace_days), r) for r in rows]
    total = sum(x for x, _ in w)
    agree = sum(x for x, r in w if r["predicted"] == r["actual"])
    return (round(agree / total, 4) if total else None), len(rows)


def reviewer_summary(conn, *, recent: int = 0) -> dict[str, Any]:
    rows = _samples(conn)
    agreement, samples = _agg(rows)
    kinds: dict[str, list[dict]] = {}
    for r in rows:
        kinds.setdefault(r["kind"], []).append(r)
    by_kind = []
    for k in sorted(kinds):
        a, n = _agg(kinds[k])
        by_kind.append({"kind": k, "agreement": a, "samples": n})
    scopes = scope_states(conn)
    out: dict[str, Any] = {
        "agreement": agreement,
        "samples": samples,
        "by_kind": by_kind,
        "trust": trust.overall([s["state"] for s in scopes]),
        "scopes": scopes,
    }
    if recent:
        out["recent"] = [
            {
                "proposal_id": str(r["proposal_id"]),
                "title": r["title"],
                "kind": r["kind"],
                "mode": r["mode"],
                "predicted": r["predicted"],
                "actual": r["actual"],
                "agreed": r["agreed"],
                "pmf": r["pmf"] or {},
                "review": r["review_text"],
                "reason": r["reason"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in db.query(
                conn,
                """
                SELECT rp.*, pr.title FROM reviewer_predictions rp
                JOIN proposals pr ON pr.id = rp.proposal_id
                ORDER BY rp.created_at DESC LIMIT %s
                """,
                (int(recent),),
            )
        ]
    return out
