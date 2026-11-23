"""What is already known about a field a question says it settles.

A planner question may declare ``settles: "<facet>.<field>"`` (a key of
``catalog.SETTLEABLE``). Code — not the model — then decides what happens:

* ``confirmed`` — a person confirmed a value (``resolve_confirmed``, the only
  call that may silence a question): do not ask; plan with the value.
* ``derived`` — only an unconfirmed value is on record: ask, leaning to it.
* ``inferred`` — nothing on the field itself, but another field suggests a
  value (``catalog.INFERENCES``): ask, leaning to it. An inference is a
  suggestion even when its source is confirmed.
* ``open`` — nothing known: ask plainly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import db
from . import Resolved, Scope, catalog, resolve, resolve_confirmed

CONFIRMED, DERIVED, INFERRED, OPEN = "confirmed", "derived", "inferred", "open"


@dataclass
class Verdict:
    state: str
    key: str  # "<facet>.<field>" the question settles
    value: Any = None  # the known / suggested value of that field
    prior: Resolved | None = None  # the prior it rests on (inferred: the source field)
    label: str = ""  # that prior's label
    reason: str = ""

    def chip(self) -> dict | None:
        """The ``priors_used`` entry for the prior this rests on."""
        r = self.prior
        if r is None:
            return None
        return {
            "field_id": str(r.field_id),
            "facet": r.facet,
            "field": r.field,
            "label": self.label or f"{r.facet}.{r.field}",
            "value": r.value,
            "trust": r.trust,
        }


def _split(key: str) -> tuple[str, str]:
    facet, _, field = key.partition(".")
    return facet, field


def _about(conn, r: Resolved) -> tuple[str, str]:
    row = db.query_one(
        conn, "SELECT label, derived_reason FROM facet_fields WHERE id = %s", (str(r.field_id),)
    )
    label = (row or {}).get("label") or catalog.field_label(r.facet, r.field)
    return label, (row or {}).get("derived_reason") or ""


def _value(key: str, raw: Any) -> Any:
    v = catalog.choice(key, raw)
    return raw if v is None else v


def known(conn, key: str, scopes: list[Scope] | None = None) -> Verdict:
    if key not in catalog.SETTLEABLE:
        return Verdict(OPEN, key)
    facet, field = _split(key)
    r = resolve_confirmed(conn, facet, field, scopes)
    if r is not None and r.value is not None:
        label, _ = _about(conn, r)
        return Verdict(CONFIRMED, key, _value(key, r.value), r, label, "You confirmed it.")
    r = resolve(conn, facet, field, scopes)
    if r is not None and r.value is not None:
        label, why = _about(conn, r)
        why = why or f"Seen {r.support} of {r.total} times; not confirmed."
        return Verdict(DERIVED, key, _value(key, r.value), r, label, why)
    sources = {src: resolve(conn, *_split(src), scopes) for src, *_ in catalog.INFERENCES.get(key, [])}
    hit = catalog.suggestion(key, {k: r.value for k, r in sources.items() if r is not None})
    if hit is not None:
        src, value, why = hit
        label, _ = _about(conn, sources[src])
        return Verdict(INFERRED, key, value, sources[src], label, why)
    return Verdict(OPEN, key)


def confirmed_context(conn, scopes: list[Scope] | None = None) -> list[Verdict]:
    """Every settleable field a person confirmed at these scopes."""
    out = []
    for key in catalog.SETTLEABLE:
        r = resolve_confirmed(conn, *_split(key), scopes)
        if r is not None and r.value is not None:
            label, _ = _about(conn, r)
            out.append(Verdict(CONFIRMED, key, _value(key, r.value), r, label, "You confirmed it."))
    return out
