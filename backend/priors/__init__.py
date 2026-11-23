# OWNER: PRIORS. Public interface (signatures fixed by the build contract);
# implementations live in the submodules and are imported lazily so that
# ``backend.priors`` stays import-cycle free for the engine, packs and tools.
"""Compiled priors: derived-vs-confirmed facts with provenance.

Two-column rule: ``derived_value`` is compiler-owned; ``confirmed_value`` is
human-owned and written ONLY by the confirm door (``backend/priors/confirm.py``).
A derived (unconfirmed) prior may never gate a send/spend/delete/publish action
or auto-pass a human gate — gates use ``resolve_confirmed`` only.

Modules: ``diff`` (the one delta/``edited`` definition), ``feed``
(``record_resolution`` → ``corrections``), ``store`` (``upsert_derived``),
``resolve``, ``settle`` (what is known about a field a question settles),
``confirm`` (the confirm door), ``decay``, ``render``
(``render_soft``), ``skills`` (facet ``how``: how a kind of job gets done
here, from runs that went through as first handed in; soft guidance only,
never a gate), ``config`` (env tunables). The compiler AI app is
``backend/priors_ai``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

Scope = tuple[str, str]  # (scope_kind, scope_ref): org|party_class|party|work_item


@dataclass
class Resolved:
    field_id: UUID
    facet: str
    field: str
    value: Any
    trust: str
    mode: str
    scope_kind: str
    scope_ref: str
    support: int
    total: int


def resolve(conn, facet: str, field: str, scopes: list[Scope] | None = None) -> Resolved | None:
    """Most trusted, then most specific, value for facet.field (org implied).
    Sort: trust (confirmed > derived; contested → the confirmed value wins;
    stale/forgotten excluded) BEFORE specificity (work_item > party >
    party_class > org)."""
    from .resolver import resolve as _resolve  # noqa: PLC0415

    return _resolve(conn, facet, field, scopes)


def resolve_confirmed(
    conn, facet: str, field: str, scopes: list[Scope] | None = None
) -> Resolved | None:
    """Only trust in (confirmed, contested) — the ONLY call gates may use."""
    from .resolver import resolve_confirmed as _resolve_confirmed  # noqa: PLC0415

    return _resolve_confirmed(conn, facet, field, scopes)


def resolve_all(conn, facet: str, scopes: list[Scope] | None = None) -> list[Resolved]:
    """Best value per field of a facet (same ordering as ``resolve``)."""
    from .resolver import resolve_all as _resolve_all  # noqa: PLC0415

    return _resolve_all(conn, facet, scopes)


def record_resolution(
    conn, *, proposal: dict, decision: str, final_payload: Any | None, session,
    answer: str | None = None,
) -> dict:  # fmt: skip
    """Called by the engine inside the resolve txn. Returns
    ``{"edited": bool, "delta": ...}`` and upserts ``corrections``.

    ``proposal`` is the proposals row as a dict (``id, kind, payload,
    signature, project_id`` are read). ``final_payload=None`` means "as
    proposed". ``answer`` is a person's answer to a ``question`` (option key or
    text); it teaches only when the question declares what it settles. See
    ``backend/priors/feed.py`` for the signal families."""
    from .feed import record_resolution as _record  # noqa: PLC0415

    return _record(
        conn, proposal=proposal, decision=decision, final_payload=final_payload, session=session,
        answer=answer,
    )  # fmt: skip


def render_soft(
    conn, facets: list[str], scopes: list[Scope] | None = None, token_budget: int = 400
) -> tuple[str, list[Resolved]]:
    """Prompt block for soft priors + the priors used (token-budgeted;
    confirmed first, derived marked unconfirmed, corrections as diffs)."""
    from .render import render_soft as _render  # noqa: PLC0415

    return _render(conn, facets, scopes, token_budget)


def skill_for(conn, task: dict) -> dict | None:
    """The skill (``{field_id, when, steps, avoid}``) for a task the runner
    takes, or None. Shapes a draft only; never read by a gate."""
    from .skills import match  # noqa: PLC0415

    return match(conn, task)


def render_skill(skill: dict | None) -> str:
    """A matched skill as a fenced prompt block ("" for none)."""
    from .render import render_skill as _render  # noqa: PLC0415

    return _render(skill)


def render_skills(conn, scopes: list[Scope] | None = None, token_budget: int = 300) -> str:
    """Every skill that applies at these scopes, fenced, token-budgeted."""
    from .render import render_skills as _render  # noqa: PLC0415

    return _render(conn, scopes, token_budget)


_confirm_hooks: dict[str, list[Callable[..., Any]]] = {}


def on_confirm(facet_key: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator registry: hooks run (same txn) when a field of ``facet_key`` is
    confirmed. Hooks are called as ``hook(conn, session, field)`` where
    ``field`` is the facet_fields row dict (``id, facet, field, value, …``);
    a hook may instead declare any of ``conn, session, field, value,
    field_id, facet, key`` by name (``key`` = the field name after the first
    dot, e.g. ``pack.media`` → ``media``). A hook that raises aborts the
    confirm."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        _confirm_hooks.setdefault(facet_key, []).append(fn)
        return fn

    return decorator


def confirm_hooks(facet_key: str) -> list[Callable[..., Any]]:
    return list(_confirm_hooks.get(facet_key, []))


def maybe_compile(conn, session, *, reason: str) -> None:
    """Trigger after resolutions/onboarding; decides whether to run the
    compiler (always for reason ``onboarding``/``manual``; otherwise only when
    corrections changed since the last compile). Never raises: a compiler
    failure is logged and rolled back to a savepoint so the caller's
    transaction (e.g. the proposal resolve) still commits."""
    from ..priors_ai.agent import maybe_compile as _maybe  # noqa: PLC0415

    _maybe(conn, session, reason=reason)
    return None
