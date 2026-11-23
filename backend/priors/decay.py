"""Recency decay.

A correction's weight halves every ``PRIORS_HALF_LIFE_DAYS`` (30) since it was
last seen (after a ``PRIORS_DECAY_GRACE_DAYS`` grace window, default 1 day, in
which it counts fully). Decay is applied at read time to the aggregate row (support ×
weight), so the stored counts stay honest raw counts ("3 of 4 plans") while
old habits lose their pull.

A derived, unconfirmed, compiler-sourced field whose backing evidence decays
below ``PRIORS_STALE_SUPPORT`` turns ``stale`` (excluded from resolution).
Confirmed/contested fields never decay away: a human said so. Onboarding
fields have no correction evidence and are not decayed either.

A skill (facet ``how``) rests on runs, not on correction rows: its support is
``net_support`` — the same weight over the runs that went through as first
handed in, minus the runs made with it that a person sent back. The skill
compiler (``backend/priors_ai/skills.py``) applies it with the same
``PRIORS_STALE_SUPPORT`` threshold; ``refresh_stale`` leaves those fields to it.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from .. import db
from . import config
from .diff import same


def weight(
    last_seen_at: datetime | None,
    now: datetime | None = None,
    half_life_days: float | None = None,
    grace_days: float | None = None,
) -> float:
    if last_seen_at is None:
        return 0.0
    cfg = config.get()
    now = now or datetime.now(UTC)
    half = half_life_days if half_life_days is not None else cfg.half_life_days
    grace = grace_days if grace_days is not None else cfg.grace_days
    age_days = max((now - last_seen_at).total_seconds() / 86400.0 - grace, 0.0)
    return 0.5 ** (age_days / half)


def decayed_support(
    support: int, last_seen_at: datetime | None, now: datetime | None = None, half_life_days=None
) -> float:
    return support * weight(last_seen_at, now, half_life_days)


def net_support(
    for_: Iterable[datetime], against: Iterable[datetime] = (), now: datetime | None = None
) -> float:
    """Decayed support of evidence for a value minus evidence against it, each
    piece weighed by ``weight(at)``. Floored at 0."""
    now = now or datetime.now(UTC)
    total = sum(weight(at, now) for at in for_) - sum(weight(at, now) for at in against)
    return max(total, 0.0)


def backing_corrections(conn, field: dict[str, Any]) -> list[dict[str, Any]]:
    """Correction rows whose value is the field's derived value."""
    rows = db.query(
        conn,
        """
        SELECT * FROM corrections
        WHERE facet = %s AND field = %s AND scope_kind = %s AND scope_ref = %s
        """,
        (field["facet"], field["field"], field["scope_kind"], field["scope_ref"]),
    )
    return [r for r in rows if same(r["to_value"], field["derived_value"])]


def field_decayed_support(conn, field: dict[str, Any], now: datetime | None = None) -> float:
    return sum(
        decayed_support(r["support"], r["last_seen_at"], now)
        for r in backing_corrections(conn, field)
    )


def refresh_stale(conn, now: datetime | None = None) -> list[dict[str, Any]]:
    """Mark decayed-out derived fields stale. Returns the fields marked."""
    threshold = config.get().stale_support
    fields = db.query(
        conn,
        """
        SELECT ff.*, f.key AS facet
        FROM facet_fields ff JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE ff.trust = 'derived' AND ff.source = 'compiler' AND ff.forgotten_at IS NULL
          AND ff.derived_value IS NOT NULL
          -- reviewer trust has its own evidence (reviewer_predictions) and its
          -- own decay (delegate_ai.trust); the compiler retracts it there
          AND NOT (f.key = 'gates' AND starts_with(ff.field, 'delegate.review.'))
          -- skills rest on runs (net_support); the skill compiler decays them
          AND f.key <> 'how'
        """,
    )
    marked = []
    for f in fields:
        if field_decayed_support(conn, f, now) < threshold:
            db.execute(
                conn,
                "UPDATE facet_fields SET trust = 'stale' WHERE id = %s AND trust = 'derived'",
                (f["id"],),
            )
            marked.append(f)
    return marked
