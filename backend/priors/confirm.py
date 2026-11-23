"""The confirm door — the ONLY writer of ``confirmed_value`` /
``confirmed_at`` / ``confirmed_by_user_id`` (a meta test greps ``backend/`` to
keep it that way).

Reached through the audited tools ``priors.confirm`` / ``priors.forget`` /
``priors.unconfirm`` / ``priors.undo`` (``backend/tools/priors.py``); the
router never calls these directly.

* ``confirm(conn, session, field_id, value=None)`` — value given =
  edit-then-confirm; omitted = confirm the current derived value (for a
  contested field: adopt the new derived value). Runs the facet's
  ``on_confirm`` hooks in the same transaction and accepts any pending
  ``fact`` proposal for the field.
* ``forget(conn, session, field_id)`` — drops both values, sets
  ``forgotten_at``, zeroes the backing correction counts (so a recompile needs
  fresh evidence gathered after the forget) and rejects pending fact
  proposals.
* ``resolve_contest(conn, session, field_id, keep=…)`` — keep the confirmed
  value (dismiss the disagreeing recompile) or adopt the derived one.
* ``unconfirm(conn, session, field_id)`` — take a confirmation back: the field
  reads what was learned again (what a confirm hook already did stays, and the
  result says so).
* ``undo(conn, session, action_id)`` — take one of the above back.

Undo. Every press above returns an ``undo`` record (``field_id``, an
``action_id``, the field's door-owned columns ``before`` and ``after``, the
fact proposals it closed, the correction counts it zeroed, what the confirm
hooks changed). The tool layer stores it in the audit row
(``tool_call_log.output``), so the audit row is what an undo reads back:

* after confirm / edit / a contest choice / unconfirm → the confirmed columns
  and trust as they were (a recompile in between keeps its derived value; the
  trust is then worked out against it), fact proposals it closed reopened,
  what its hooks changed put back (the workspace name; a pack it turned on is
  turned off again).
* after forget (or removing a "how" row) → every column as it was, the
  correction counts added back, fact proposals it rejected reopened. Refused
  once fresh evidence has brought the field back (there is nothing to put
  back then).
* What cannot be reversed is returned as plain sentences (``kept``): gates
  that passed without asking, reviewer decisions made under the
  confirmation, steps a pack ran while it was on. Policy history is
  append-only: an undo appends the version that matches the restored state.

An undo is refused when the field changed since (another press, not undone)
or it was undone already; only the latest press on a field can be taken back,
then the one before it, and so on. ``restorable(conn)`` lists forgotten fields
whose forget can still be put back (the page's "Forgotten" fold).

Only a human session may use the door: the worker/compiler (system session)
can never confirm, forget or undo anything.
"""

from __future__ import annotations

import inspect
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from .. import db
from . import confirm_hooks, store
from .diff import same

log = logging.getLogger(__name__)

# Audited door tools whose output carries an ``undo`` record, and the undo tool.
DOOR_TOOLS = ("priors.confirm", "priors.forget", "priors.unconfirm")
UNDO_TOOL = "priors.undo"


class ConfirmError(ValueError):
    pass


def _require_human(session) -> None:
    if session is None or getattr(session, "is_system", False) or session.user_id is None:
        raise PermissionError("only a person can confirm or forget a prior")


def _load(conn, field_id) -> dict[str, Any]:
    row = store.get_field(conn, field_id, lock=True)
    if row is None:
        raise LookupError(f"prior {field_id} not found")
    return row


def _call_hook(fn, ctx: dict[str, Any]) -> Any:
    """Hooks receive ``(conn, session, field)`` positionally, or any of
    ``conn, session, field, value, field_id, facet, key`` by keyword name.
    ``field`` is the facet_fields row (dict incl. ``facet``, ``field``,
    ``value``); ``key`` is the part after the first dot (``pack.media`` →
    ``media``)."""
    order = ["conn", "session", "field"]
    args: list[Any] = []
    kwargs: dict[str, Any] = {}
    pos = 0
    for p in inspect.signature(fn).parameters.values():
        if p.kind is p.VAR_POSITIONAL:
            args.extend(ctx[n] for n in order[pos:])
            pos = len(order)
        elif p.kind is p.VAR_KEYWORD:
            kwargs.update({k: v for k, v in ctx.items() if k not in order[:pos] and k not in kwargs})
        elif p.name in ctx and p.kind is not p.POSITIONAL_ONLY:
            kwargs[p.name] = ctx[p.name]
        elif p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) and pos < len(order):
            if p.kind is p.POSITIONAL_ONLY:
                args.append(ctx[order[pos]])
            else:
                kwargs[p.name] = ctx[order[pos]]
            pos += 1
    # A name filled positionally must not also arrive as a keyword.
    for n in order[: len(args)]:
        kwargs.pop(n, None)
    return fn(*args, **kwargs)


def _run_hooks(conn, session, row: dict[str, Any]) -> None:
    # Hook owners register on import (PACKS registers ``capabilities`` when
    # ``backend.packs`` is imported); make sure that has happened.
    import backend.packs  # noqa: F401, PLC0415

    value = store.effective_value(row)
    field = {**row, "value": value}
    ctx = {
        "conn": conn,
        "session": session,
        "field": field,
        "value": value,
        "field_id": row["id"],
        "facet": row["facet"],
        "key": row["field"].split(".", 1)[1] if "." in row["field"] else row["field"],
    }
    for hook in confirm_hooks(row["facet"]):
        _call_hook(hook, ctx)


# --- what an undo needs ------------------------------------------------------

_DERIVED = (
    "derived_value", "derived_null", "derived_support", "derived_total", "derived_evidence",
    "derived_reason",
)  # fmt: skip
_HUMAN = (
    "confirmed_value", "confirmed_null", "confirmed_by_user_id", "confirmed_at", "forgotten_at",
)  # fmt: skip


def _plain(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.astimezone(UTC).isoformat()
    if isinstance(v, UUID):
        return str(v)
    return v


def _state(conn, field_id) -> dict[str, Any]:
    """The columns a door action may change, JSON-ready (SQL NULL kept apart
    from a JSON null)."""
    row = db.query_one(
        conn,
        """
        SELECT derived_value, derived_value IS NULL AS derived_null, derived_support,
            derived_total, derived_evidence, derived_reason,
            confirmed_value, confirmed_value IS NULL AS confirmed_null, confirmed_by_user_id,
            confirmed_at, trust, forgotten_at
        FROM facet_fields WHERE id = %s
        """,
        (str(field_id),),
    )
    return {k: _plain(v) for k, v in (row or {}).items()}


def _open_facts(conn, field_id) -> list[dict[str, Any]]:
    """Pending fact proposals for the field, as they are before a press closes them."""
    return [
        {
            "id": str(p["id"]),
            "decision_note": p["decision_note"],
            "final_payload": p["final_payload"],
            "edited": p["edited"],
            "delta": p["delta"],
        }
        for p in store.pending_fact_proposals(conn, field_id)
    ]


def _outside(conn) -> dict[str, Any]:
    """What a confirm hook can change outside the field: the workspace name
    (``identity``) and the packs turned on (``capabilities``)."""
    t = db.query_one(conn, "SELECT name FROM tenants WHERE id = %s", (conn.tenant_id,))
    packs = db.query(conn, "SELECT pack_key FROM packs_installed ORDER BY pack_key")
    return {"name": (t or {}).get("name"), "packs": [r["pack_key"] for r in packs]}


def _hook_effects(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if before["name"] != after["name"]:
        out["name"] = [before["name"], after["name"]]
    added = [k for k in after["packs"] if k not in before["packs"]]
    if added:
        out["packs"] = added
    return out


def _record(
    kind: str,
    row: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    facts: list[dict[str, Any]] | None = None,
    closed_as: str | None = None,
    corrections: list[dict[str, Any]] | None = None,
    effects: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "action_id": str(uuid4()),
        "kind": kind,
        "field_id": str(row["id"]),
        "label": row.get("label") or "",
        "before": before,
        "after": after,
        "facts": facts or [],
        "closed_as": closed_as,
        "corrections": corrections or [],
        "effects": effects or {},
    }


# --- presses -----------------------------------------------------------------


def _confirm(conn, session, row: dict[str, Any], value: Any) -> dict[str, Any]:
    """Write a confirmation and what follows from it. The row comes back with
    ``_effects``: what the hooks changed outside the field."""
    if value is None:
        if row["derived_value"] is not None and row["forgotten_at"] is None:
            value = row["derived_value"]
        elif row["confirmed_at"] is not None:
            value = row["confirmed_value"]
        else:
            raise ConfirmError("nothing to confirm: the prior has no value")
    db.execute(
        conn,
        """
        UPDATE facet_fields SET
            confirmed_value = %s, confirmed_by_user_id = %s, confirmed_at = now(),
            trust = 'confirmed', forgotten_at = NULL
        WHERE id = %s
        """,
        (db.Jsonb(value), session.user_id, row["id"]),
    )
    row = store.get_field(conn, row["id"])
    outside = _outside(conn)
    _run_hooks(conn, session, row)
    effects = _hook_effects(outside, _outside(conn))
    store.close_fact_proposals(
        conn,
        row["id"],
        "accepted",
        user_id=session.user_id,
        final_value=value,
        has_final=True,
    )
    _record_policy(conn, "confirm", row["id"])
    return {**row, "_effects": effects}


def confirm(conn, session, field_id: UUID | str, value: Any = None) -> dict[str, Any]:
    """Confirm a field (value None = as derived). Returns the updated row,
    with its ``undo`` record."""
    _require_human(session)
    row = _load(conn, field_id)
    before, facts = _state(conn, row["id"]), _open_facts(conn, row["id"])
    out = _confirm(conn, session, row, value)
    effects = out.pop("_effects")
    out["undo"] = _record("confirm", out, before, _state(conn, row["id"]), facts=facts,
                          closed_as="accepted", effects=effects)  # fmt: skip
    return out


def _record_policy(conn, cause: str, field_id) -> None:
    """The policy changed: append a version (savepoint; never undoes the decision)."""
    from .. import policy  # noqa: PLC0415

    policy.record_quietly(conn, cause=cause, cause_ref=str(field_id))


_OF_FIELD = " WHERE facet = %s AND field = %s AND scope_kind = %s AND scope_ref = %s"


def forget(conn, session, field_id: UUID | str) -> dict[str, Any]:
    """Forget a field: both values cleared, evidence counters zeroed."""
    _require_human(session)
    row = _load(conn, field_id)
    key = (row["facet"], row["field"], row["scope_kind"], row["scope_ref"])
    before, facts = _state(conn, row["id"]), _open_facts(conn, row["id"])
    counts = [
        {"id": str(c["id"]), "support": c["support"], "total": c["total"]}
        for c in db.query(conn, "SELECT id, support, total FROM corrections" + _OF_FIELD, key)
        if c["support"] or c["total"]
    ]
    db.execute(
        conn,
        """
        UPDATE facet_fields SET
            derived_value = NULL, derived_support = 0, derived_total = 0,
            derived_evidence = '[]'::jsonb, derived_reason = NULL,
            confirmed_value = NULL, confirmed_by_user_id = NULL, confirmed_at = NULL,
            trust = 'derived', forgotten_at = now()
        WHERE id = %s
        """,
        (row["id"],),
    )
    # Fresh evidence only: what was learned before the forget no longer counts.
    db.execute(conn, "UPDATE corrections SET support = 0, total = 0" + _OF_FIELD, key)
    store.close_fact_proposals(
        conn, row["id"], "rejected", user_id=session.user_id, note="forgotten"
    )
    _record_policy(conn, "forget", row["id"])
    out = store.get_field(conn, row["id"])
    out["undo"] = _record("forget", out, before, _state(conn, row["id"]), facts=facts,
                          closed_as="rejected", corrections=counts)  # fmt: skip
    return out


def resolve_contest(
    conn, session, field_id: UUID | str, *, keep: str = "confirmed", value: Any = None
) -> dict[str, Any]:
    """Settle a contested field. ``keep="confirmed"`` re-confirms the human
    value (the disagreeing derived value stays recorded, so the same
    recompile does not re-contest); ``keep="derived"`` adopts the derived
    value; a ``value`` confirms that value instead."""
    _require_human(session)
    row = _load(conn, field_id)
    if value is not None:
        return confirm(conn, session, row["id"], value)
    if keep == "derived":
        return confirm(conn, session, row["id"], row["derived_value"])
    if keep != "confirmed":
        raise ConfirmError("keep must be 'confirmed' or 'derived'")
    if row["confirmed_at"] is None:
        raise ConfirmError("nothing confirmed to keep")
    before, facts = _state(conn, row["id"]), _open_facts(conn, row["id"])
    db.execute(
        conn,
        "UPDATE facet_fields SET trust = 'confirmed' WHERE id = %s",
        (row["id"],),
    )
    store.close_fact_proposals(
        conn, row["id"], "rejected", user_id=session.user_id, note="kept the confirmed value"
    )
    _record_policy(conn, "confirm", row["id"])
    out = store.get_field(conn, row["id"])
    out["undo"] = _record("keep", out, before, _state(conn, row["id"]), facts=facts,
                          closed_as="rejected")  # fmt: skip
    return out


def unconfirm(conn, session, field_id: UUID | str) -> dict[str, Any]:
    """Take a confirmation back: the field reads what was learned again
    (``derived``). Pending fact proposals stay as they are. What a confirm
    hook did stays done; ``kept`` says so."""
    _require_human(session)
    row = _load(conn, field_id)
    if row["confirmed_at"] is None or row["forgotten_at"] is not None:
        raise ConfirmError("nothing confirmed to take back")
    before = _state(conn, row["id"])
    db.execute(
        conn,
        """
        UPDATE facet_fields SET
            confirmed_value = NULL, confirmed_by_user_id = NULL, confirmed_at = NULL,
            trust = 'derived'
        WHERE id = %s
        """,
        (row["id"],),
    )
    _record_policy(conn, "confirm", row["id"])
    out = store.get_field(conn, row["id"])
    out["undo"] = _record("unconfirm", out, before, _state(conn, row["id"]))
    out["kept"] = _stays_on(conn, out)
    return out


def _stays_on(conn, row: dict[str, Any]) -> list[str]:
    """A capability confirmation turned its pack on; taking the confirmation
    back leaves the pack on (the Packs page turns it off)."""
    if row["facet"] != "capabilities" or not row["field"].startswith("pack."):
        return []
    key = row["field"].removeprefix("pack.")
    if not db.query_one(conn, "SELECT 1 AS x FROM packs_installed WHERE pack_key = %s", (key,)):
        return []
    return [f"{_pack_name(key)} stays on"]


def _pack_name(key: str) -> str:
    from .. import packs  # noqa: PLC0415

    try:
        return packs.get(key).name
    except LookupError:
        return key


# --- undo --------------------------------------------------------------------


def _action(conn, action_id: str) -> dict[str, Any] | None:
    """The audit row of a door press (RLS: this tenant's only)."""
    return db.query_one(
        conn,
        """
        SELECT * FROM tool_call_log
        WHERE status = 'ok' AND tool = ANY(%s) AND output -> 'undo' ->> 'action_id' = %s
        """,
        (list(DOOR_TOOLS), action_id),
    )


_NOT_UNDONE = f"""
    NOT EXISTS (
        SELECT 1 FROM tool_call_log u
        WHERE u.tool = '{UNDO_TOOL}' AND u.status = 'ok'
          AND u.output ->> 'undid' = l.output -> 'undo' ->> 'action_id'
    )
"""


def _undone(conn, action_id: str) -> bool:
    return db.query_one(
        conn,
        "SELECT 1 AS x FROM tool_call_log WHERE tool = %s AND status = 'ok'"
        " AND output ->> 'undid' = %s",
        (UNDO_TOOL, action_id),
    ) is not None


def _later_presses(conn, field_id: str, action: dict[str, Any]) -> bool:
    """Is there a press on this field after ``action`` that was not undone?"""
    return db.query_one(
        conn,
        f"""
        SELECT 1 AS x FROM tool_call_log l
        WHERE l.status = 'ok' AND l.tool = ANY(%s)
          AND l.output -> 'undo' ->> 'field_id' = %s
          AND l.created_at > %s AND l.id <> %s
          AND {_NOT_UNDONE}
        """,
        (list(DOOR_TOOLS), field_id, action["created_at"], action["id"]),
    ) is not None


def _trust(state: dict[str, Any], derived_value: Any, derived_null: bool) -> str:
    """Trust for restored confirmed columns against a derived value that a
    recompile changed since the press."""
    if state["confirmed_at"] is None:
        return "derived"
    if derived_null or same(state["confirmed_value"], derived_value):
        return "confirmed"
    return "contested"


def _write(conn, field_id: str, s: dict[str, Any], *, derived: bool) -> None:
    sets = [
        "confirmed_value = %s", "confirmed_by_user_id = %s", "confirmed_at = %s::timestamptz",
        "trust = %s", "forgotten_at = %s::timestamptz",
    ]  # fmt: skip
    params: list[Any] = [
        None if s["confirmed_null"] else db.Jsonb(s["confirmed_value"]),
        s["confirmed_by_user_id"],
        s["confirmed_at"],
        s["trust"],
        s["forgotten_at"],
    ]
    if derived:
        sets += [
            "derived_value = %s", "derived_support = %s", "derived_total = %s",
            "derived_evidence = %s", "derived_reason = %s",
        ]  # fmt: skip
        params += [
            None if s["derived_null"] else db.Jsonb(s["derived_value"]),
            s["derived_support"],
            s["derived_total"],
            db.Jsonb(s["derived_evidence"] if s["derived_evidence"] is not None else []),
            s["derived_reason"],
        ]
    db.execute(
        conn, f"UPDATE facet_fields SET {', '.join(sets)} WHERE id = %s", (*params, field_id)
    )


def _reopen(conn, facts: list[dict[str, Any]], closed_as: str | None) -> int:
    """Put the fact proposals a press closed back to pending, exactly as they
    were. Returns how many were decided again since (left as they are)."""
    left = 0
    for p in facts:
        n = db.execute(
            conn,
            """
            UPDATE proposals SET status = 'pending', decided_at = NULL, decided_by_user_id = NULL,
                decision_note = %s, final_payload = %s, edited = %s, delta = %s
            WHERE id = %s AND status = %s
            """,
            (
                p["decision_note"],
                db.Jsonb(p["final_payload"]) if p["final_payload"] is not None else None,
                p["edited"],
                db.Jsonb(p["delta"]) if p["delta"] is not None else None,
                p["id"],
                closed_as,
            ),
        )
        left += 0 if n else 1
    return left


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _put_back_effects(conn, effects: dict[str, Any], since) -> list[str]:
    """Reverse what the confirm hooks changed; say what cannot be reversed."""
    kept: list[str] = []
    if "name" in effects:
        was, became = effects["name"]
        n = db.execute(
            conn,
            "UPDATE tenants SET name = %s WHERE id = %s AND name = %s",
            (was, conn.tenant_id, became),
        )
        if not n:
            kept.append("The workspace name was changed since")
    from .. import packs  # noqa: PLC0415

    for key in effects.get("packs") or []:
        db.execute(conn, "DELETE FROM packs_installed WHERE pack_key = %s", (key,))
        names = [t.name for t in packs.pack_tools(key)]
        ran = db.query_one(
            conn,
            "SELECT count(*) AS n FROM tool_call_log"
            " WHERE status = 'ok' AND created_at > %s AND tool = ANY(%s)",
            (since, names),
        )["n"] if names else 0  # fmt: skip
        if ran:
            kept.append(f"{_n(ran, 'step', 'steps')} already ran with {_pack_name(key)}")
    return kept


def _acted_since(conn, field_id: str, since) -> list[str]:
    """What already went through on this confirmation (cannot be reversed)."""
    row = db.query_one(
        conn,
        """
        SELECT
            count(*) FILTER (WHERE kind = 'auto_approved' AND (data ->> 'field_id' = %(f)s
                OR coalesce(data -> 'args_from', '[]'::jsonb)
                   @> jsonb_build_array(jsonb_build_object('field_id', %(f)s::text)))) AS passed,
            count(*) FILTER (WHERE kind = 'delegated' AND data -> 'prior' ->> 'field_id' = %(f)s)
                AS decided
        FROM checkpoints WHERE created_at > %(since)s
        """,
        {"f": field_id, "since": since},
    )
    kept = []
    if row["passed"]:
        kept.append(f"{row['passed']} already passed without asking")
    if row["decided"]:
        kept.append(f"{row['decided']} already decided by the reviewer")
    return kept


def undo(
    conn, session, action_id: UUID | str, field_id: UUID | str | None = None
) -> dict[str, Any]:
    """Take a press back (see the module docstring). Returns the restored row
    with ``undid`` (the action id) and ``kept`` (what stays as it is)."""
    _require_human(session)
    action_id = str(action_id)
    action = _action(conn, action_id)
    if action is None:
        raise LookupError("nothing to undo")
    rec = action["output"]["undo"]
    if field_id is not None and str(field_id) != rec["field_id"]:
        raise LookupError("nothing to undo")
    row = _load(conn, rec["field_id"])
    fid = str(row["id"])
    if _undone(conn, action_id):
        raise ConfirmError("already undone")
    now, before, after = _state(conn, fid), rec["before"], rec["after"]
    if rec["kind"] == "forget" and now["forgotten_at"] is None:
        raise ConfirmError("learned again since: nothing to put back")
    if _later_presses(conn, fid, action) or any(now[k] != after[k] for k in _HUMAN):
        raise ConfirmError("changed since: undo the later change first")
    kept: list[str] = []
    if rec["kind"] == "forget":
        _write(conn, fid, before, derived=True)
        for c in rec["corrections"]:
            # added back to whatever fresh evidence has come in since
            db.execute(
                conn,
                "UPDATE corrections SET support = support + %s, total = total + %s WHERE id = %s",
                (c["support"], c["total"], c["id"]),
            )
    else:
        restored = dict(before)
        if any(now[k] != after[k] for k in _DERIVED):
            restored["trust"] = _trust(before, now["derived_value"], now["derived_null"])
        _write(conn, fid, restored, derived=False)
        kept += _put_back_effects(conn, rec.get("effects") or {}, action["created_at"])
        if after["confirmed_at"] is not None:
            kept += _acted_since(conn, fid, action["created_at"])
    left = _reopen(conn, rec.get("facts") or [], rec.get("closed_as"))
    if left:
        kept.append(f"{_n(left, 'proposal', 'proposals')} decided since stay decided")
    _record_policy(conn, "forget" if rec["kind"] == "forget" else "confirm", fid)
    out = store.get_field(conn, fid)
    out["undid"], out["kept"] = action_id, kept
    return out


def restorable(conn) -> list[dict[str, Any]]:
    """Forgotten fields whose latest forget can still be put back:
    ``{row, action_id, held}`` (``held`` = the value it had)."""
    rows = db.query(
        conn,
        f"""
        SELECT DISTINCT ON (l.output -> 'undo' ->> 'field_id')
            l.output -> 'undo' AS rec, ff.forgotten_at
        FROM tool_call_log l
        JOIN facet_fields ff ON ff.id::text = l.output -> 'undo' ->> 'field_id'
        WHERE l.tool = 'priors.forget' AND l.status = 'ok' AND ff.forgotten_at IS NOT NULL
          AND l.output -> 'undo' ->> 'kind' = 'forget'
          AND {_NOT_UNDONE}
        ORDER BY l.output -> 'undo' ->> 'field_id', l.created_at DESC
        """,
    )
    out = []
    for r in rows:
        rec = r["rec"]
        if rec["after"]["forgotten_at"] != _plain(r["forgotten_at"]):
            continue  # forgotten again some other way since: nothing exact to put back
        b = rec["before"]
        held = b["confirmed_value"] if b["confirmed_at"] is not None else b["derived_value"]
        out.append({"field_id": rec["field_id"], "action_id": rec["action_id"], "held": held})
    return out
