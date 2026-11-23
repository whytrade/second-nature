"""The feed: every proposal resolution becomes deduped, atomic correction
signals in ``corrections`` (one row per signature × scope; ``support`` /
``total`` counts, ``last_seen_at``, capped ``evidence`` proposal ids).

Called by the engine inside the resolve transaction via
``priors.record_resolution``. Families:

* **Tool args** — for every ``{"tool": "<pack>.<name>", "args": {...}}`` in
  the resolved payload: signature ``arg:<tool>.<arg>=<canonical value>``,
  facet ``<pack>``, field ``<name>.<arg>``, scope org AND the proposal's
  project (``party``/``project:<id>``). A row is created when a
  human EDITS an arg to that value (kind ``edit``). Afterwards every
  resolution that contains the arg bumps ``total`` on all of that arg's value
  rows, and ``support`` on the row of the value it ended with (edited or
  accepted unchanged) — so ``support/total`` reads "chosen n of the N plans
  since you first picked it". Only where args are a decision: ``plan``-kind
  proposals (project plans, plan gates) and run gates (``gate:run:…``) —
  never review/approve payloads, which merely echo the args that ran. One
  task contributes once: a run gate for a task whose args were already
  decided in a plan adds nothing.
* **Gates** — a proposal with ``signature = "gate:<stage>:<kind>"``: accepted
  unedited → support+1 (kind ``accept_unchanged``); edited-accept or reject →
  total only. Facet ``gates``, field ``auto_pass.<stage>.<kind>``, scope
  ``party``/``project:<id>`` (org when the proposal has no project).
  A run gate raised because of the tool itself (a gated effect, or a tool
  from a linked server) also feeds ``auto_pass.tool.<tool>`` the same way.
* **Answers** — a ``question`` that declares what it settles
  (``payload.settles = "<facet>.<field>"``, a ``catalog.SETTLEABLE`` key),
  answered by a person with an option that carries a ``value`` (or, for a
  listed field, with text that is one of its values): signature
  ``answer:<facet>.<field>=<canonical value>``, kind ``answer``, scope org AND
  the proposal's project. Every such answer bumps ``total`` on all of the
  field's answer rows there and ``support`` on the chosen value's row. A
  dismissed question, or free text that is no listed value, feeds nothing.
* **Everything else** that was edited — stored generically under facet
  ``edits`` (signature ``edit:<kind>:<normalized path>[:added|:removed]``) so
  nothing is lost; not compiled into fields in v1.

``fact`` proposals are the compiler's own output, not a signal: they feed
nothing. The engine applies them through the tools ``priors.confirm`` /
``priors.forget``.
"""

from __future__ import annotations

import json
from typing import Any

from .. import db
from . import catalog, config, diff

ACCEPTING = ("accept", "answer")


def record_resolution(
    conn, *, proposal: dict, decision: str, final_payload: Any | None, session,
    answer: str | None = None,
) -> dict:  # fmt: skip
    payload = proposal.get("payload")
    if payload is None:
        payload = {}
    # A title rewritten only because an arg it names changed ("1080p" → "720p")
    # is a consequence of the arg edit, not a correction of its own.
    final_payload = _untitle(payload, final_payload)
    edited, delta = diff.compute(payload, final_payload)
    kind = proposal.get("kind")
    if not kind:
        return {"edited": edited, "delta": delta}
    pid = str(proposal["id"]) if proposal.get("id") else None

    if kind == "fact":
        # The compiler's own output, not a signal. Applying the decision is the
        # engine's job (accept → tool priors.confirm, reject → priors.forget).
        return {"edited": edited, "delta": delta}

    if kind == "question" and decision in ACCEPTING:
        _feed_answer(conn, proposal, answer, pid)

    # Not edited (by the one delta definition) → the payload as proposed, so a
    # pure reorder/swap of same-titled tasks can't read as positional arg edits.
    accepted_edit = decision in ACCEPTING and final_payload is not None and edited
    effective = final_payload if accepted_edit else payload
    consumed: set[str] = set()
    mode = _args_are_a_decision(conn, proposal)
    if mode:
        since, ran = None, None
        if mode == "replace":
            since = first_vote_at(conn, proposal.get("task_id"), proposal.get("id"))
            t = db.query_one(conn, "SELECT spec FROM tasks WHERE id = %s", (proposal["task_id"],))
            ran = ((t or {}).get("spec") or {}).get("args") or {}
        consumed = _feed_tool_args(conn, payload, effective, decision, pid,
                                   replace=mode == "replace", replaced_since=since,
                                   ran_args=ran, project_id=proposal.get("project_id"))  # fmt: skip
    elif kind == "plan" or (proposal.get("signature") or "").startswith("gate:run:"):
        consumed = set(diff.tool_args(payload)) | set(diff.tool_args(effective))
    _feed_gate(conn, proposal, decision, edited, pid)
    _feed_generic(conn, kind, delta, consumed, pid)
    return {"edited": edited, "delta": delta}


def _untitle(payload: Any, final_payload: Any) -> Any:
    """``final_payload`` with every arg-explained title put back to the
    proposed one (plan payloads and plan-gate ``{"task": …}`` payloads)."""
    from ..engine.retitle import explained_title, plan_tasks  # noqa: PLC0415

    if not isinstance(payload, dict) or not isinstance(final_payload, dict):
        return final_payload
    if isinstance(payload.get("task"), dict) and isinstance(final_payload.get("task"), dict):
        if explained_title(payload["task"], final_payload["task"]):
            return {**final_payload, "task": {**final_payload["task"],
                                              "title": payload["task"].get("title")}}  # fmt: skip
        return final_payload
    before = {(mi, ti): t for mi, ti, t in plan_tasks(payload)}
    fixes = {
        (mi, ti): before[(mi, ti)].get("title")
        for mi, ti, t in plan_tasks(final_payload)
        if (mi, ti) in before and explained_title(before[(mi, ti)], t)
    }
    if not fixes:
        return final_payload
    out = json.loads(json.dumps(final_payload, default=str))
    for (mi, ti), title in fixes.items():
        out["milestones"][mi]["tasks"][ti]["title"] = title
    return out


# --- tool args ---------------------------------------------------------------


def split_tool(tool: str) -> tuple[str, str]:
    if "." in tool:
        pack, name = tool.split(".", 1)
        return pack, name
    return "tools", tool


def arg_prefix(tool: str, arg: str) -> str:
    return f"arg:{tool}.{arg}="


def _args_are_a_decision(conn, proposal: dict) -> str | None:
    """Tool args count only on plan-kind proposals and run gates, and only the
    first time a task's args are decided (plan → plan gate → run gate would
    otherwise count one task up to three times): ``"first"``. One exception:
    a person sent the task's result back and decides its args again at the
    plan gate — that REPLACES the task's earlier vote (``"replace"``): one
    task, one vote, and the last word is the one that counts."""
    sig = proposal.get("signature") or ""
    if proposal.get("kind") != "plan" and not sig.startswith("gate:run:"):
        return None
    task_id = proposal.get("task_id")
    if task_id is None:
        return "first"  # a project plan: its tasks do not exist yet
    task_spec = ((proposal.get("payload") or {}).get("task") or {}).get("spec") or {}
    sent_back = isinstance(task_spec, dict) and bool(task_spec.get("sent_back"))
    first = first_vote_at(conn, task_id, proposal.get("id"))
    if first is None:
        return "first"
    return "replace" if sent_back else None


def first_vote_at(conn, task_id, proposal_id):
    """When the task's args were first decided by a person (its plan, a plan
    gate or a run gate), or None if they never were."""
    row = db.query_one(
        conn,
        """
        SELECT least(
            (SELECT o.decided_at FROM tasks t JOIN proposals o ON o.id = t.origin_proposal_id
             WHERE t.id = %(t)s AND o.kind = 'plan' AND o.status = 'accepted'),
            (SELECT min(p.decided_at) FROM proposals p
             WHERE p.task_id = %(t)s AND p.id IS DISTINCT FROM %(p)s
               AND p.status IN ('accepted', 'rejected')
               AND (p.kind = 'plan' OR starts_with(p.signature, 'gate:run:')))) AS at
        """,
        {"t": task_id, "p": proposal_id},
    )
    return row["at"] if row else None


def _feed_tool_args(
    conn, payload, effective, decision: str, pid: str | None, *, replace: bool = False,
    replaced_since=None, ran_args: dict | None = None, project_id=None,
) -> set[str]:  # fmt: skip
    """Counted at org scope AND, for a proposal in a project, at that
    project's scope (``party``/``project:<id>``): a value one project always
    ends with can be learned there even when the organisation as a whole
    disagrees. The compiler proposes a project value only where it differs
    from the org's."""
    before = diff.tool_args(payload)
    after = diff.tool_args(effective)
    consumed = set(before) | set(after)
    families: dict[tuple[str, str], dict[str, Any]] = {}
    for path, (tool, arg, value) in after.items():
        fam = families.setdefault((tool, arg), {"values": {}, "edits": {}})
        c = diff.canonical(value)
        fam["values"][c] = value
        prev = before.get(path)
        if replace:
            # the task's earlier vote is what it RAN with, not what this gate
            # showed (a re-plan gate re-proposes the args with priors applied)
            if decision in ACCEPTING and ran_args is not None and arg in ran_args:
                if not diff.same(ran_args[arg], value):
                    fam["edits"][c] = ran_args[arg]
        elif decision in ACCEPTING and prev is not None and prev[0] == tool:
            if not diff.same(prev[2], value):
                fam["edits"][c] = prev[2]
    scopes = [("org", "")] + ([("party", f"project:{project_id}")] if project_id else [])
    for (tool, arg), fam in families.items():
        facet, name = split_tool(tool)
        field = f"{name}.{arg}"
        prefix = arg_prefix(tool, arg)
        values = fam["values"]
        if replace:
            values = {c: v for c, v in values.items() if c in fam["edits"]}
        for scope in scopes:
            if replace:
                # This task already counted toward N for the values on record at
                # its first vote; a value row created since has not seen it yet.
                db.execute(
                    conn,
                    """
                    UPDATE corrections SET total = total + 1
                    WHERE facet = %s AND field = %s AND scope_kind = %s AND scope_ref = %s
                      AND starts_with(signature, %s) AND first_seen_at > %s
                    """,
                    (facet, field, *scope, prefix, replaced_since),
                )
                # Its earlier choice (the value it ran with, now changed) gives
                # its support back.
                if decision in ACCEPTING:
                    for old in fam["edits"].values():
                        db.execute(
                            conn,
                            """
                            UPDATE corrections SET support = greatest(support - 1, 0)
                            WHERE signature = %s AND scope_kind = %s AND scope_ref = %s
                            """,
                            (prefix + diff.canonical(old), *scope),
                        )
            else:
                # Every resolution that contained the arg counts toward N for all its values.
                db.execute(
                    conn,
                    """
                    UPDATE corrections SET total = total + 1
                    WHERE facet = %s AND field = %s AND scope_kind = %s AND scope_ref = %s
                      AND starts_with(signature, %s)
                    """,
                    (facet, field, *scope, prefix),
                )
            if decision not in ACCEPTING:
                continue
            for c, value in values.items():
                is_edit = c in fam["edits"]
                _bump(
                    conn,
                    signature=prefix + c,
                    facet=facet,
                    field=field,
                    kind="edit" if is_edit else None,
                    from_value=fam["edits"].get(c),
                    to_value=value,
                    support_inc=1,
                    total_inc=0,  # already counted above
                    proposal_id=pid,
                    create=is_edit,
                    scope=scope,
                )
    return consumed


# --- gates -------------------------------------------------------------------


def _feed_gate(conn, proposal: dict, decision: str, edited: bool, pid: str | None) -> None:
    sig = proposal.get("signature") or ""
    parts = sig.split(":")
    if len(parts) < 3 or parts[0] != "gate" or not parts[1] or not parts[2]:
        return
    stage, task_kind = parts[1], parts[2]
    project_id = proposal.get("project_id")
    scope = ("party", f"project:{project_id}") if project_id else ("org", "")
    unchanged = decision == "accept" and not edited
    _bump(
        conn,
        signature=f"gate:{stage}:{task_kind}:accept_unchanged",
        facet="gates",
        field=f"auto_pass.{stage}.{task_kind}",
        scope=scope,
        kind="accept_unchanged",
        to_value=True,
        support_inc=1 if unchanged else 0,
        total_inc=1,
        proposal_id=pid,
        create=True,
    )
    _feed_tool_gate(conn, proposal, stage, scope, unchanged, pid)


def _feed_tool_gate(conn, proposal: dict, stage: str, scope, unchanged: bool, pid) -> None:
    """A run gate that stopped because of the TOOL (its effect always asks:
    send/spend/delete/publish, or a tool from a linked server) also counts
    toward ``auto_pass.tool.<tool>`` — the only prior that can pass that gate,
    and only once a person confirms it."""
    from .. import tools  # noqa: PLC0415

    payload = proposal.get("payload")
    tool = payload.get("tool") if stage == "run" and isinstance(payload, dict) else None
    if not isinstance(tool, str) or not tool:
        return
    try:
        if tools.get(tool, conn).effect not in tools.GATED_EFFECTS:
            return
    except tools.ToolNotFound:
        return
    _bump(
        conn,
        signature=f"gate:tool:{tool}:accept_unchanged",
        facet="gates",
        field=f"auto_pass.tool.{tool}",
        scope=scope,
        kind="accept_unchanged",
        to_value=True,
        support_inc=1 if unchanged else 0,
        total_inc=1,
        proposal_id=pid,
        create=True,
    )


# --- answers -----------------------------------------------------------------


def answer_prefix(key: str) -> str:
    return f"answer:{key}="


def answered_value(proposal: dict, answer: Any) -> tuple[str, Any] | None:
    """(settled key, field value) a person's answer stands for, or None when
    the question settles nothing or the answer maps to no value."""
    payload = proposal.get("payload")
    key = payload.get("settles") if isinstance(payload, dict) else None
    spec = catalog.SETTLEABLE.get(key) if isinstance(key, str) else None
    if spec is None or answer is None:
        return None
    for o in proposal.get("options") or []:
        if isinstance(o, dict) and str(o.get("key")) == str(answer):
            value = catalog.choice(key, o.get("value"))
            return (key, value) if value is not None else None
    # typed instead of picked: only a listed value of a listed field counts
    value = catalog.choice(key, answer) if spec["values"] is not None else None
    return (key, value) if value is not None else None


def _feed_answer(conn, proposal: dict, answer: Any, pid: str | None) -> None:
    got = answered_value(proposal, answer)
    if got is None:
        return
    key, value = got
    facet, _, field = key.partition(".")
    prefix = answer_prefix(key)
    project_id = proposal.get("project_id")
    scopes = [("org", "")] + ([("party", f"project:{project_id}")] if project_id else [])
    for scope in scopes:
        db.execute(
            conn,
            """
            UPDATE corrections SET total = total + 1
            WHERE facet = %s AND field = %s AND scope_kind = %s AND scope_ref = %s
              AND starts_with(signature, %s)
            """,
            (facet, field, *scope, prefix),
        )
        _bump(
            conn,
            signature=prefix + diff.canonical(value),
            facet=facet,
            field=field,
            kind="answer",
            to_value=value,
            support_inc=1,
            total_inc=0,  # counted above
            proposal_id=pid,
            create=True,
            scope=scope,
        )


# --- generic edits -----------------------------------------------------------


def _feed_generic(conn, kind: str, delta: dict, consumed: set[str], pid: str | None) -> None:
    signals: dict[str, dict[str, Any]] = {}
    for ch in diff.atomic_changes(delta):
        path = ch["path"]
        if path in consumed or any(path.startswith(c + ".") for c in consumed):
            continue
        norm = diff.normalize_path(path)
        sig = f"edit:{kind}:{norm}" + ("" if ch["op"] == "changed" else f":{ch['op']}")
        signals[sig] = {"field": f"{kind}.{norm}", "from": ch["from"], "to": ch["to"]}
    for sig, s in signals.items():
        _bump(
            conn,
            signature=sig,
            facet="edits",
            field=s["field"],
            kind="edit",
            from_value=s["from"],
            to_value=s["to"],
            support_inc=1,
            total_inc=1,
            proposal_id=pid,
            create=True,
        )


# --- the upsert --------------------------------------------------------------


def _bump(
    conn,
    *,
    signature: str,
    facet: str,
    field: str,
    kind: str | None,
    to_value: Any,
    support_inc: int,
    total_inc: int,
    proposal_id: str | None,
    create: bool,
    from_value: Any = None,
    scope: tuple[str, str] = ("org", ""),
) -> None:
    cap = config.get().evidence_cap
    row = db.query_one(
        conn,
        """
        SELECT * FROM corrections
        WHERE signature = %s AND scope_kind = %s AND scope_ref = %s FOR UPDATE
        """,
        (signature, scope[0], scope[1]),
    )
    if row is None:
        if not create:
            return
        evidence = [proposal_id] if proposal_id and support_inc else []
        db.execute(
            conn,
            """
            INSERT INTO corrections
                (tenant_id, signature, facet, field, scope_kind, scope_ref, kind,
                 from_value, to_value, support, total, evidence)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, signature, scope_kind, scope_ref) DO UPDATE SET
                support = corrections.support + EXCLUDED.support,
                total = corrections.total + EXCLUDED.total,
                last_seen_at = now()
            """,
            (
                conn.tenant_id,
                signature,
                facet,
                field,
                scope[0],
                scope[1],
                kind or "edit",
                db.Jsonb(from_value) if from_value is not None else None,
                db.Jsonb(to_value),
                support_inc,
                max(total_inc, support_inc),
                db.Jsonb(evidence),
            ),
        )
        return
    evidence = [e for e in (row["evidence"] or []) if e != proposal_id]
    if proposal_id and support_inc:
        evidence.append(proposal_id)
    evidence = evidence[-cap:] if cap > 0 else []
    db.execute(
        conn,
        """
        UPDATE corrections SET
            support = support + %s, total = total + %s,
            last_seen_at = CASE WHEN %s > 0 THEN now() ELSE last_seen_at END,
            evidence = %s, kind = %s,
            from_value = coalesce(%s, from_value), to_value = %s
        WHERE id = %s
        """,
        (
            support_inc,
            total_inc,
            support_inc,
            db.Jsonb(evidence),
            kind or row["kind"],
            db.Jsonb(from_value) if from_value is not None else None,
            db.Jsonb(to_value),
            row["id"],
        ),
    )
