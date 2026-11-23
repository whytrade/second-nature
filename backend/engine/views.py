"""Read models: the JSON shapes the web app is typed against (SPEC "HTTP API").

Every list is built with a fixed number of queries (no per-row lookups), so
Home stays fast with hundreds of tasks.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any
from uuid import UUID

from .. import db
from ..config import settings

# --- small helpers ------------------------------------------------------------


def iso(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


def sid(v: Any) -> str | None:
    return str(v) if v is not None else None


DEFERRED_SQL = "coalesce(t.spec -> 'deferred' = 'true'::jsonb, false)"
# Silence = time since the task's latest journal line (progress lines from a
# running tool are written on their own connection and do not touch the task
# row, so the latest checkpoint is read directly — ``cp`` in _TASK_SQL).
LAST_SIGNAL_SQL = (
    "coalesce(greatest(t.last_checkpoint_at,"
    " CASE WHEN cp.data ? 'progress' THEN cp.created_at END), t.created_at)"
)
# Silent for STALE_MINUTES — or, for a task whose spec names a tool that sends
# no heartbeats, for max(STALE_MINUTES, the tool's timeout + 1 min). A tool
# with heartbeats is judged on real silence.
STALE_SQL = (
    # an outside agent's task is done elsewhere: its silence is not this system's
    f"(t.status IN ('queued', 'running') AND NOT {DEFERRED_SQL} AND NOT (t.spec ? 'agent') "
    f"AND {LAST_SIGNAL_SQL} < now() - make_interval(mins => greatest("
    "%(stale)s, coalesce((%(stale_tools)s::jsonb ->> (t.spec ->> 'tool'))::int, 0))))"
)


def stale_params() -> dict[str, Any]:
    """Parameters for STALE_SQL: the global threshold and per-tool minutes."""
    from .. import tools  # noqa: PLC0415

    per_tool = {
        t.name: math.ceil(t.timeout_seconds / 60) + 1
        for t in tools.registry._registry.values()  # incl. test-only "_" tools
        if t.timeout_seconds
        and not t.heartbeat
        and math.ceil(t.timeout_seconds / 60) + 1 > settings.stale_minutes
    }
    return {"stale": settings.stale_minutes, "stale_tools": db.Jsonb(per_tool)}


def checkpoint_view(r: dict, *, task_ref: str | None = None) -> dict:
    out = {
        "id": str(r["id"]),
        "kind": r["kind"],
        "summary": r["summary"],
        "data": r.get("data") or {},
        "created_at": iso(r["created_at"]),
    }
    if r.get("task_id") is not None:
        out["task_id"] = str(r["task_id"])
    if task_ref or r.get("task_ref"):
        out["task_ref"] = task_ref or r.get("task_ref")
    if r.get("run_id") is not None:
        out["run_id"] = str(r["run_id"])
    return out


# --- tasks ----------------------------------------------------------------------

_TASK_SQL = f"""
SELECT t.*, p.key AS project_key, p.name AS project_name, p.key || '-' || t.seq AS ref,
    {STALE_SQL} AS stale, {DEFERRED_SQL} AS deferred,
    floor(extract(epoch FROM now() - {LAST_SIGNAL_SQL}) / 60)::int AS minutes_silent,
    cp.id AS cp_id, cp.kind AS cp_kind, cp.summary AS cp_summary, cp.data AS cp_data,
    cp.created_at AS cp_created_at, cp.run_id AS cp_run_id,
    ms.name AS milestone_name, coalesce(t.place, ms.place) AS at_place, who.name AS who_name
    {{extra_cols}}
FROM tasks t
JOIN projects p ON p.id = t.project_id
LEFT JOIN milestones ms ON ms.id = t.milestone_id
LEFT JOIN people who ON who.id = t.assignee_person_id
LEFT JOIN LATERAL (
    SELECT c.id, c.kind, c.summary, c.data, c.created_at, c.run_id
    FROM checkpoints c WHERE c.task_id = t.id ORDER BY c.seq DESC LIMIT 1
) cp ON true
{{extra_joins}}
WHERE {{where}}
ORDER BY {{order}}
"""


def task_rows(
    conn,
    where: str = "true",
    params: dict | None = None,
    *,
    order: str = "t.created_at",
    extra_cols: str = "",
    extra_joins: str = "",
    limit: int | None = None,
) -> list[dict]:
    """Raw task rows (with ref, stale, latest checkpoint columns)."""
    sql = _TASK_SQL.format(where=where, order=order, extra_cols=extra_cols, extra_joins=extra_joins)
    if limit:
        sql += f" LIMIT {int(limit)}"
    return db.query(conn, sql, {**stale_params(), **(params or {})})


def _agent(spec: Any) -> dict | None:
    """``{id, name}`` of the outside agent holding a task (``engine/outside.py``)."""
    a = spec.get("agent") if isinstance(spec, dict) else None
    if not (isinstance(a, dict) and a.get("key_id")):
        return None
    return {"id": str(a["key_id"]), "name": str(a.get("name") or "agent")}


def task_view(r: dict) -> dict:
    latest = None
    if r.get("cp_id") is not None:
        latest = {
            "id": str(r["cp_id"]),
            "kind": r["cp_kind"],
            "summary": r["cp_summary"],
            "data": r["cp_data"] or {},
            "created_at": iso(r["cp_created_at"]),
            "task_id": str(r["id"]),
            "task_ref": r["ref"],
        }
        if r.get("cp_run_id") is not None:
            latest["run_id"] = str(r["cp_run_id"])
    return {
        "id": str(r["id"]),
        "ref": r["ref"],
        "kind": r["kind"],
        "title": r["title"],
        "status": r["status"],
        "stage": r["stage"],
        "project": {"id": str(r["project_id"]), "key": r["project_key"], "name": r["project_name"]},
        "milestone_id": sid(r["milestone_id"]),
        "milestone_name": r.get("milestone_name"),
        # the optional facts a lens reads: when, where (its own place, else its
        # milestone's) and who; all null for most work
        "day": r["on_day"].isoformat() if r.get("on_day") else None,
        # a person said this one first (``tasks.set_urgent``)
        "urgent": bool(r.get("urgent")),
        "from_time": r["from_time"].strftime("%H:%M") if r.get("from_time") else None,
        "to_time": r["to_time"].strftime("%H:%M") if r.get("to_time") else None,
        "place": r.get("at_place"),
        "who": (
            {"id": str(r["assignee_person_id"]), "name": r["who_name"]}
            if r.get("assignee_person_id") and r.get("who_name")
            else None
        ),
        "latest_checkpoint": latest,
        "created_at": iso(r["created_at"]),
        "done_at": iso(r["done_at"]),
        "tokens": int(r["tokens_in"] or 0) + int(r["tokens_out"] or 0),
        "cost_micros": int(r["cost_micros"] or 0),
        "waiting_on": r["waiting_on"],
        "stale": bool(r["stale"]),
        "gate_policy": r["gate_policy"] or {},
        "deferred": bool(r.get("deferred")),
        # the outside agent doing it (a named key), when it is not this app
        "agent": _agent(r.get("spec")),
    }


def tasks_by_ids(conn, ids: list) -> list[dict]:
    if not ids:
        return []
    rows = task_rows(conn, "t.id = ANY(%(ids)s)", {"ids": [UUID(str(i)) for i in ids]})
    by_id = {str(r["id"]): task_view(r) for r in rows}
    return [by_id[str(i)] for i in ids if str(i) in by_id]


def task_row(conn, task_id) -> dict | None:
    rows = tasks_by_ids(conn, [task_id])
    return rows[0] if rows else None


# --- proposals -----------------------------------------------------------------

_PROPOSAL_SQL = """
SELECT pr.*, p.key AS project_key, p.name AS project_name, m.name AS milestone_name,
    t.title AS task_title, tp.key || '-' || t.seq AS task_ref,
    t.source AS task_source, t.origin_proposal_id AS task_plan, t.seq AS task_seq,
    t.urgent AS task_urgent, t.on_day AS task_day
FROM proposals pr
LEFT JOIN projects p ON p.id = pr.project_id
LEFT JOIN milestones m ON m.id = pr.milestone_id
LEFT JOIN tasks t ON t.id = pr.task_id
LEFT JOIN projects tp ON tp.id = t.project_id
WHERE {where}
ORDER BY {order}
"""

ROUTABLE_KINDS = ("scope",)
INTERNAL_CATEGORIES = ("review_gate",)


def verb_for(row: dict) -> str:
    if row["kind"] == "question":
        return "Answer"
    if row["kind"] in ("change", "insight") and (row.get("signature") or "").startswith(
        "gate:review:"
    ):
        return "Review"
    return "Accept"


def _route_context(conn) -> dict:
    """Active projects with their current (first open) milestone — one query."""
    rows = db.query(
        conn,
        """
        SELECT p.id, p.name, p.key, p.is_inbox, cm.id AS milestone_id, cm.name AS milestone_name
        FROM projects p
        LEFT JOIN LATERAL (
            SELECT m.id, m.name FROM milestones m
            WHERE m.project_id = p.id AND m.status = 'open'
            ORDER BY m.position, m.created_at LIMIT 1
        ) cm ON true
        WHERE p.status = 'active'
        ORDER BY p.is_inbox, p.created_at
        """,
    )
    return {"projects": rows, "by_id": {r["id"]: r for r in rows}}


def destinations(row: dict, ctx: dict) -> list[dict]:
    if row["kind"] not in ROUTABLE_KINDS:
        return []
    out = []
    here = ctx["by_id"].get(row["project_id"]) if row["project_id"] else None
    if here and here["milestone_id"]:
        out.append(
            {"value": "this_milestone", "label": here["milestone_name"]}
        )
    out.append({"value": "later", "label": "Later"})
    out.append({"value": "not_doing", "label": "Not doing"})
    for p in ctx["projects"]:
        if p["id"] != row["project_id"]:
            out.append({"value": f"project:{p['id']}", "label": p["name"]})
    return out


def _chip(c: dict) -> dict:
    return {
        "field_id": sid(c.get("field_id")),
        "facet": c.get("facet"),
        "field": c.get("field"),
        "label": c.get("label") or c.get("field"),
        "value": c.get("value"),
        "trust": c.get("trust") or "derived",
    }


def proposal_view(r: dict, ctx: dict) -> dict:
    return {
        "id": str(r["id"]),
        "kind": r["kind"],
        "verb": verb_for(r),
        "title": r["title"],
        "body": r["body"] or "",
        # an internal marker (which gate raised it) is not a label to show
        "category": None if r["category"] in INTERNAL_CATEGORIES else r["category"],
        "status": r["status"],
        "project": (
            {"id": str(r["project_id"]), "key": r["project_key"], "name": r["project_name"]}
            if r["project_id"]
            else None
        ),
        "milestone": (
            {"id": str(r["milestone_id"]), "name": r["milestone_name"]}
            if r["milestone_id"]
            else None
        ),
        "task": (
            {
                "id": str(r["task_id"]),
                "ref": r["task_ref"],
                "title": r["task_title"],
                # what places it (engine/order.py): a person's urgency, the task's day
                "urgent": bool(r.get("task_urgent")),
                "day": r["task_day"].isoformat() if r.get("task_day") else None,
            }
            if r["task_id"]
            else None
        ),
        "payload": r["payload"],
        "final_payload": r["final_payload"],
        "edited": r["edited"],
        "options": r["options"],
        "leaning": r["leaning"],
        "votes": r["votes"] or [],
        "answer": r["answer"],
        "destination": r["destination"],
        "destinations": destinations(r, ctx),
        "waiting_on": r["waiting_on"],
        "source_app": r["source_app"],
        "source": r["source"],
        "priors_used": [_chip(c) for c in (r["priors_used"] or []) if isinstance(c, dict)],
        "created_at": iso(r["created_at"]),
        "decided_at": iso(r["decided_at"]),
        # human | delegate (the reviewer, handed over) | prior (the reviewer,
        # under a confirmed prior); null while pending
        "decided_via": r.get("decided_via"),
        # the reviewer's note when it left the item with you (escalated)
        "reviewer_note": r.get("delegate_note"),
        "reopened_at": iso(r.get("reopened_at")),
        # "later": hidden from NEEDS YOU until then (pending, not decided)
        "snoozed_until": iso(r.get("snoozed_until")),
    }


def proposals(
    conn,
    where: str = "true",
    params: dict | None = None,
    *,
    order: str = "pr.created_at",
    limit: int | None = None,
    ctx: dict | None = None,
) -> list[dict]:
    sql = _PROPOSAL_SQL.format(where=where, order=order)
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = db.query(conn, sql, params or {})
    if not rows:
        return []
    ctx = ctx or _route_context(conn)
    out = [proposal_view(r, ctx) for r in rows]
    _plan_steps(conn, rows, out)
    _enrich_facts(conn, out)
    changed = changed_files(conn, {v["id"]: v["payload"] for v in out})
    for v in out:
        if changed.get(v["id"]):
            v["changed_since"] = changed[v["id"]]
    return out


def _plan_steps(conn, rows: list[dict], views: list[dict]) -> None:
    """A result of a step of a plan carries the steps before it (``steps``:
    title and what each returned), so the plan's outcome is read in one place.
    One query for the plans, one for their results."""
    from . import chain  # noqa: PLC0415

    want = [(r, v) for r, v in zip(rows, views, strict=True)
            if v["verb"] == "Review" and r.get("task_source") == "plan" and r.get("task_plan")]  # fmt: skip
    if not want:
        return
    steps = db.query(
        conn,
        """
        SELECT t.id, t.seq, t.title, t.origin_proposal_id, p.key || '-' || t.seq AS ref
        FROM tasks t JOIN projects p ON p.id = t.project_id
        WHERE t.origin_proposal_id = ANY(%s) AND t.source = 'plan' AND t.status <> 'cancelled'
        ORDER BY t.seq
        """,
        (sorted({str(r["task_plan"]) for r, _ in want}),),
    )
    by_plan: dict[str, list[dict]] = {}
    for s in steps:
        by_plan.setdefault(str(s["origin_proposal_id"]), []).append(s)
    got = chain.results(conn, [s["id"] for s in steps])
    for r, v in want:
        plan = by_plan.get(str(r["task_plan"])) or []
        before = [s for s in plan if s["seq"] < r["task_seq"]]
        if len(plan) < 2 or not before:
            continue
        v["steps"] = [
            {"task_id": str(s["id"]), "ref": s["ref"], "title": s["title"],
             "result": str((got.get(str(s["id"])) or {}).get("text") or "")}
            for s in before
        ]  # fmt: skip


def changed_files(conn, payloads: dict[str, Any]) -> dict[str, list[str]]:
    """key → names of the person's files a result rests on whose content
    changed after the run read them (told by the fingerprint the run kept).
    One query for all of them; nothing for results that kept none."""
    want: dict[str, list[dict]] = {}
    for key, pl in payloads.items():
        files = pl.get("files") if isinstance(pl, dict) else None
        for f in files if isinstance(files, list) else []:
            if isinstance(f, dict) and f.get("read") and f.get("sha256") and f.get("artifact_id"):
                want.setdefault(key, []).append(f)
    ids = sorted({str(f["artifact_id"]) for fs in want.values() for f in fs})
    if not ids:
        return {}
    now = {
        str(r["id"]): r["sha256"]
        for r in db.query(conn, "SELECT id, sha256 FROM artifacts WHERE id = ANY(%s::uuid[])", (ids,))
    }
    out: dict[str, list[str]] = {}
    for key, fs in want.items():
        names = [str(f.get("name") or "").rsplit("/", 1)[-1] for f in fs
                 if now.get(str(f["artifact_id"])) and now[str(f["artifact_id"])] != f["sha256"]]  # fmt: skip
        if names:
            out[key] = list(dict.fromkeys(names))
    return out


def _enrich_facts(conn, views: list[dict]) -> None:
    """Fact payloads name a field; add what the card shows (scope label, mode)
    from the field itself — one query for the whole list."""
    facts = [v for v in views if v["kind"] == "fact" and isinstance(v["payload"], dict)]
    ids = {str(v["payload"].get("field_id")) for v in facts if v["payload"].get("field_id")}
    if not ids:
        return
    from ..priors.views import prior_fields_by_id  # noqa: PLC0415

    fields = prior_fields_by_id(conn, list(ids))
    for v in facts:
        f = fields.get(str(v["payload"].get("field_id")))
        if f is not None:
            v["payload"] = {
                **v["payload"],
                "scope_label": f["scope_label"],
                "mode": f["mode"],
                "trust": f["trust"],
            }


def proposal(conn, proposal_id) -> dict | None:
    rows = proposals(conn, "pr.id = %(id)s", {"id": proposal_id})
    return rows[0] if rows else None


# --- journal ---------------------------------------------------------------------


def journal(
    conn, *, project_id=None, task_id=None, run_id=None, limit: int = 50, newest_first=True
) -> list[dict]:
    conds, params = [], {}
    if project_id is not None:
        conds.append("c.project_id = %(project_id)s")
        params["project_id"] = project_id
    if task_id is not None:
        conds.append("c.task_id = %(task_id)s")
        params["task_id"] = task_id
    if run_id is not None:
        conds.append("c.run_id = %(run_id)s")
        params["run_id"] = run_id
    where = " AND ".join(conds) or "true"
    order = "DESC" if newest_first else "ASC"
    rows = db.query(
        conn,
        f"""
        SELECT * FROM (
            SELECT c.*, p.key || '-' || t.seq AS task_ref
            FROM checkpoints c
            LEFT JOIN tasks t ON t.id = c.task_id
            LEFT JOIN projects p ON p.id = t.project_id
            WHERE {where}
            ORDER BY c.seq DESC
            LIMIT {max(1, min(int(limit), 500))}
        ) x ORDER BY x.seq {order}
        """,
        params,
    )
    return [checkpoint_view(r) for r in rows]


# --- artifacts ------------------------------------------------------------------


def artifact_view(r: dict) -> dict:
    return {
        "id": str(r["id"]),
        "kind": r["kind"],
        "title": r["title"],
        "mime": r["mime"],
        "bytes": r["bytes"],
        "content": r["content"],
        "url": f"/api/artifacts/{r['id']}/download" if r.get("path") else None,
        "created_at": iso(r["created_at"]),
    }


# --- home ---------------------------------------------------------------------------


def home(conn) -> dict:
    ctx = _route_context(conn)
    pending = proposals(
        conn,
        f"pr.status = 'pending' AND pr.kind <> 'skill' AND NOT {SNOOZED_SQL}",
        order="(pr.kind IN ('blocker', 'question')) DESC, pr.created_at",
        ctx=ctx,
    )
    # One pass over live + today's tasks; split in Python.
    rows = task_rows(
        conn,
        """
        (t.status IN ('queued', 'running', 'waiting') AND NOT """
        + DEFERRED_SQL
        + """)
        OR (t.status = 'done' AND t.done_at >= date_trunc('day', now() AT TIME ZONE 'UTC')
                                                AT TIME ZONE 'UTC')
        """,
        extra_cols=""",
            EXISTS (SELECT 1 FROM proposals pp WHERE pp.task_id = t.id AND pp.status = 'pending')
                AS has_pending,
            r.kind AS receipt_kind, r.summary AS receipt_summary,
            coalesce(r.data ->> 'decided_via', 'human') IN ('delegate', 'prior') AS delegated,
            coalesce(r.data ->> 'decided_via', '') = 'voice' AS by_voice,
            r.data ->> 'proposal_id' AS receipt_proposal_id,
            r.data ->> 'note' AS receipt_note,
            aa.label AS auto_label, aa.id IS NOT NULL AS auto_passed,
            CASE WHEN t.status = 'done' THEN ARRAY(
                SELECT a.id::text FROM artifacts a
                WHERE a.task_id = t.id AND NOT coalesce(a.meta ? 'withdrawn', false)
                ORDER BY a.created_at) END AS artifact_ids""",
        extra_joins="""
        LEFT JOIN LATERAL (
            SELECT c.kind, c.summary, c.data FROM checkpoints c
            WHERE c.task_id = t.id AND t.status = 'done'
              AND c.kind IN ('finished', 'accepted', 'auto_approved')
            ORDER BY c.seq DESC LIMIT 1
        ) r ON true
        LEFT JOIN LATERAL (
            SELECT c.id, coalesce(c.data ->> 'label', '') AS label FROM checkpoints c
            WHERE c.task_id = t.id AND t.status = 'done' AND c.kind = 'auto_approved'
            ORDER BY c.seq DESC LIMIT 1
        ) aa ON true""",
        order="t.created_at",
    )
    stale, in_flight, done_today = [], [], []
    for r in rows:
        if r["status"] == "done":
            summary = r["receipt_summary"] or f"Done: {r['title']}"
            if r["auto_passed"] and r["auto_label"] and r["auto_label"] not in summary:
                summary = f"{summary} · auto: {r['auto_label']}"
            done_today.append(
                {
                    "task": task_view(r),
                    "summary": summary,
                    # only when a gate was passed for this task without a person
                    "auto": bool(r["auto_passed"]),
                    # the reviewer (not a person) made the last decision
                    "delegated": bool(r["delegated"]),
                    # a person said it (voice); ``reason`` is what they said
                    "voice": bool(r["by_voice"]),
                    "reason": r["receipt_note"] if (r["delegated"] or r["by_voice"]) else None,
                    "artifact_ids": list(r["artifact_ids"] or []),
                    "finished_at": iso(r["done_at"]),
                }
            )
        elif r["stale"] and not r["has_pending"]:
            stale.append(
                {"type": "stale", "task": task_view(r), "minutes_silent": r["minutes_silent"]}
            )
        elif not r["has_pending"]:
            in_flight.append(task_view(r))
    done_today.sort(key=lambda d: d["finished_at"] or "", reverse=True)
    _changed_since_accepted(conn, done_today)
    from . import order  # noqa: PLC0415

    # one rule places both lists (engine/order.py)
    fresh = _asked_and_new(conn, pending)
    needs = order.ordered(
        [{"type": "proposal", "proposal": p} for p in pending] + stale,
        lambda n: order.of_needs(n, fresh),
    )
    in_flight = order.ordered(in_flight, order.of_task)
    done_pids = {
        r["receipt_proposal_id"] for r in rows if r["status"] == "done" and r["receipt_proposal_id"]
    }
    later = later_list(conn)
    from . import lenses  # noqa: PLC0415

    return {
        **lenses.choice(conn),
        "needs_you": needs,
        "in_flight": in_flight,
        "done_today": done_today,
        "decided_today": [d for d in decided_by_voice_today(conn) if d["proposal_id"] not in done_pids],
        "later": later,
        "results": results(conn),
        "stats": stats(conn),
        "counts": {
            "needs_you": len(needs),
            "in_flight": len(in_flight),
            "done_today": len(done_today),
            "later": len(later),
        },
    }


FRESH_HOURS = 24  # how long a result someone asked for stays at the top of NEEDS YOU


def _asked_and_new(conn, pending: list[dict]) -> set[str]:
    """Ids of the results waiting (a review of a task's work) of tasks a person
    asked for (``engine.tasks.ASKER_SQL``) that came back in the last FRESH_HOURS."""
    from .tasks import ASKER_SQL  # noqa: PLC0415

    ids = [p["id"] for p in pending if p["verb"] == "Review" and p["task"]]
    if not ids:
        return set()
    rows = db.query(
        conn,
        f"""
        SELECT pr.id FROM proposals pr JOIN tasks t ON t.id = pr.task_id
        WHERE pr.id = ANY(%s::uuid[]) AND {ASKER_SQL} IS NOT NULL
          AND pr.created_at > now() - make_interval(hours => %s)
        """,
        (ids, FRESH_HOURS),
    )
    return {str(r["id"]) for r in rows}


def _changed_since_accepted(conn, items: list[dict]) -> None:
    """A finished task whose accepted result rests on files that changed since:
    their names, quietly (``changed_since``)."""
    ids = [d["task"]["id"] for d in items]
    if not ids:
        return
    rows = db.query(
        conn,
        """
        SELECT DISTINCT ON (task_id) task_id, coalesce(final_payload, payload) AS payload
        FROM proposals
        WHERE task_id = ANY(%s::uuid[]) AND status = 'accepted' AND starts_with(signature, 'gate:review:')
        ORDER BY task_id, decided_at DESC
        """,
        (ids,),
    )
    changed = changed_files(conn, {str(r["task_id"]): r["payload"] for r in rows})
    for d in items:
        if changed.get(d["task"]["id"]):
            d["changed_since"] = changed[d["task"]["id"]]


# --- later (snoozed) + spoken receipts ------------------------------------------------

SNOOZED_SQL = "coalesce(pr.snoozed_until > now(), false)"
LATER_LIMIT = 20
VOICE_RECEIPTS_LIMIT = 12


def later_list(conn) -> list[dict]:
    """Pending proposals a person parked for later, soonest back first (one query)."""
    rows = db.query(
        conn,
        f"""
        SELECT pr.id, pr.kind, pr.title, pr.snoozed_until, p.id AS project_id, p.name AS project_name
        FROM proposals pr LEFT JOIN projects p ON p.id = pr.project_id
        WHERE pr.status = 'pending' AND {SNOOZED_SQL}
        ORDER BY pr.snoozed_until, pr.created_at LIMIT {LATER_LIMIT}
        """,
    )
    return [
        {
            "proposal_id": str(r["id"]),
            "kind": r["kind"],
            "title": r["title"],
            "until": iso(r["snoozed_until"]),
            "project": {"id": str(r["project_id"]), "name": r["project_name"]}
            if r["project_id"]
            else None,
        }
        for r in rows
    ]


def decided_by_voice_today(conn) -> list[dict]:
    """Today's SPOKEN decisions, newest first: the receipt for an act no one
    clicked. (A decision that finished its task shows on that task's line.)"""
    rows = db.query(
        conn,
        f"""
        SELECT pr.id, pr.kind, pr.title, pr.status, pr.answer, pr.options, pr.decision_note,
               pr.destination, pr.decided_at, p.id AS project_id, p.name AS project_name
        FROM proposals pr LEFT JOIN projects p ON p.id = pr.project_id
        WHERE pr.decided_via = 'voice'
          AND pr.decided_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
        ORDER BY pr.decided_at DESC LIMIT {VOICE_RECEIPTS_LIMIT}
        """,
    )
    out = []
    for r in rows:
        if r["status"] == "answered":
            label = next((o.get("label") for o in (r["options"] or [])
                          if str(o.get("key")) == str(r["answer"])), r["answer"])  # fmt: skip
            summary = f"Answered: {label}"
        elif r["kind"] == "scope" and r["destination"] == "not_doing":
            summary = "Not doing"
        else:
            summary = "Accepted" if r["status"] == "accepted" else "Dismissed"
        out.append(
            {
                "proposal_id": str(r["id"]),
                "kind": r["kind"],
                "title": r["title"],
                "summary": summary,
                "reason": r["decision_note"],
                "decided_at": iso(r["decided_at"]),
                "project": {"id": str(r["project_id"]), "name": r["project_name"]}
                if r["project_id"]
                else None,
            }
        )
    return out


# --- results (the final stuff) ---------------------------------------------------

RESULTS_LIMIT = 12

_RESULTS_SQL = """
SELECT a.id, a.kind, a.title, a.mime, a.path, a.bytes, a.content, a.meta, a.created_at,
    t.id AS task_id, tp.key || '-' || t.seq AS task_ref, t.title AS task_title,
    coalesce(p.id, tp.id) AS project_id, coalesce(p.name, tp.name) AS project_name
FROM artifacts a
LEFT JOIN tasks t ON t.id = a.task_id
LEFT JOIN projects tp ON tp.id = t.project_id
LEFT JOIN projects p ON p.id = a.project_id
WHERE ((a.kind = 'file' AND a.path IS NOT NULL) OR a.kind = 'finding')
  -- a file the person dropped or linked is theirs, not work done here
  AND coalesce(a.origin, '') NOT IN ('dropped', 'linked')
  AND coalesce(a.meta ->> 'source', '') NOT IN ('intake', 'link')
  AND NOT coalesce(a.meta ? 'withdrawn', false)
  AND (t.id IS NULL OR t.status <> 'cancelled')
  -- an outside agent's files are its result's: shown once a person accepted it
  AND (t.id IS NULL OR t.status = 'done' OR NOT (t.spec ? 'agent'))
  -- an output a person (or the reviewer) sent back is not a result
  AND NOT EXISTS (
      SELECT 1 FROM proposals rp
      WHERE a.run_id IS NOT NULL AND rp.run_id = a.run_id AND rp.status = 'rejected'
        AND starts_with(rp.signature, 'gate:'))
ORDER BY a.created_at DESC
LIMIT %(limit)s
"""


def _result_summary(r: dict) -> str:
    meta = r.get("meta") or {}
    if r["kind"] == "finding":
        text = " ".join((r.get("content") or "").split())
        return text if len(text) <= 200 else text[:199].rstrip() + "…"
    probe = meta.get("probe") if isinstance(meta.get("probe"), dict) else {}
    parts = []
    if probe.get("width") and probe.get("height"):
        parts.append(f"{probe['width']}×{probe['height']}")
    if probe.get("duration_s"):
        parts.append(f"{float(probe['duration_s']):.1f}s")
    if r.get("bytes"):
        from ..packs.artifacts import human_bytes  # noqa: PLC0415

        parts.append(human_bytes(int(r["bytes"])))
    return ", ".join(parts)


def result_view(r: dict) -> dict:
    meta = r.get("meta") or {}
    mime = r.get("mime") or ""
    is_file = r["kind"] == "file" and r.get("path")
    url = f"/api/artifacts/{r['id']}/download" if is_file else None
    thumb = None
    if is_file and mime.startswith("image/"):
        thumb = url
    elif is_file and mime.startswith("video/") and meta.get("poster"):
        thumb = f"/api/artifacts/{r['id']}/poster"
    return {
        "id": str(r["id"]),
        "title": r["title"],
        "kind": r["kind"],
        "mime": r.get("mime"),
        "url": url,
        "thumb_url": thumb,
        "summary": _result_summary(r),
        "task": (
            {"id": str(r["task_id"]), "ref": r["task_ref"], "title": r["task_title"]}
            if r.get("task_id")
            else None
        ),
        "project": (
            {"id": str(r["project_id"]), "name": r["project_name"]} if r.get("project_id") else None
        ),
        "created_at": iso(r["created_at"]),
    }


def results(conn, limit: int = RESULTS_LIMIT) -> list[dict]:
    """The latest outputs (file artifacts + saved findings), newest first — one query."""
    return [result_view(r) for r in db.query(conn, _RESULTS_SQL, {"limit": int(limit)})]


# --- stats (the last 14 days) --------------------------------------------------------

STATS_DAYS = 14

_STATS_SQL = """
WITH days AS (
    SELECT d::date AS day,
           (d + interval '1 day') AT TIME ZONE 'UTC' AS day_end,
           d AT TIME ZONE 'UTC' AS day_start
    FROM generate_series(
        date_trunc('day', now() AT TIME ZONE 'UTC') - make_interval(days => %(n)s - 1),
        date_trunc('day', now() AT TIME ZONE 'UTC'), interval '1 day') d
)
SELECT days.day,
    (SELECT count(*) FROM proposals pr WHERE pr.decided_at >= days.day_start
        AND pr.decided_at < days.day_end) AS decided,
    (SELECT count(*) FROM proposals pr WHERE pr.decided_at >= days.day_start
        AND pr.decided_at < days.day_end AND pr.decided_via IN ('delegate', 'prior'))
        AS delegated,
    (SELECT count(*) FROM tasks t WHERE t.done_at >= days.day_start
        AND t.done_at < days.day_end) AS done,
    -- queue size at the end of the day: created by then, not decided by then
    -- (superseded items count until they were last touched)
    (SELECT count(*) FROM proposals pr WHERE pr.created_at < days.day_end
        AND coalesce(pr.decided_at,
                     CASE WHEN pr.status = 'superseded' THEN pr.updated_at END,
                     'infinity'::timestamptz) >= days.day_end) AS needs_you,
    (SELECT coalesce(sum(l.cost_micros), 0) FROM llm_calls l
        WHERE l.created_at >= days.day_start AND l.created_at < days.day_end) AS spend
FROM days ORDER BY days.day
"""


def stats(conn, days: int = STATS_DAYS) -> dict:
    rows = db.query(conn, _STATS_SQL, {"n": int(days)})
    from ..delegate_ai.stats import reviewer_summary  # noqa: PLC0415

    rev = reviewer_summary(conn)
    return {
        "days": [r["day"].isoformat() for r in rows],
        "decided": [int(r["decided"]) for r in rows],
        "done": [int(r["done"]) for r in rows],
        "needs_you": [int(r["needs_you"]) for r in rows],
        "spend_micros": [int(r["spend"]) for r in rows],
        "delegated": [int(r["delegated"]) for r in rows],
        "reviewer": {k: rev[k] for k in ("agreement", "samples", "by_kind")},
    }


# --- projects ----------------------------------------------------------------------


def project_list(conn) -> list[dict]:
    rows = db.query(
        conn,
        f"""
        SELECT p.*,
            (SELECT count(*) FROM tasks t WHERE t.project_id = p.id AND t.status = 'done') AS done,
            (SELECT count(*) FROM tasks t WHERE t.project_id = p.id AND t.status <> 'cancelled')
                AS total,
            (SELECT count(*) FROM proposals pr WHERE pr.project_id = p.id
                AND pr.status = 'pending') AS needs_you,
            (SELECT count(*) FROM tasks t WHERE t.project_id = p.id
                AND t.status IN ('queued', 'running', 'waiting') AND NOT {DEFERRED_SQL})
                AS in_flight
        FROM projects p
        WHERE p.status <> 'archived'
        ORDER BY p.is_inbox, p.created_at
        """,
    )
    return [
        {
            **project_ref(r),
            "goal": r["goal"],
            "status": r["status"],
            "progress": {"done": r["done"], "total": r["total"]},
            "needs_you": r["needs_you"],
            "in_flight": r["in_flight"],
            "is_inbox": r["is_inbox"],
        }
        for r in rows
    ]


def project_ref(r: dict) -> dict:
    return {"id": str(r["id"]), "key": r["key"], "name": r["name"]}


def project_head(r: dict) -> dict:
    return {**project_ref(r), "goal": r["goal"], "status": r["status"], "is_inbox": r["is_inbox"]}


def project_detail(conn, project_id) -> dict | None:
    p = db.query_one(conn, "SELECT * FROM projects WHERE id = %s", (project_id,))
    if p is None:
        return None
    milestones = db.query(
        conn,
        "SELECT * FROM milestones WHERE project_id = %s ORDER BY position, created_at",
        (project_id,),
    )
    tasks = [
        task_view(r)
        for r in task_rows(conn, "t.project_id = %(pid)s", {"pid": project_id}, order="t.seq")
    ]
    by_ms: dict[str | None, list[dict]] = {}
    for t in tasks:
        by_ms.setdefault(t["milestone_id"], []).append(t)
    ms_out = []
    for m in milestones:
        ts = by_ms.get(str(m["id"]), [])
        live = [t for t in ts if t["status"] != "cancelled"]
        ms_out.append(
            {
                "id": str(m["id"]),
                "name": m["name"],
                "place": m.get("place"),
                "position": m["position"],
                "status": m["status"],
                "progress": {
                    "done": sum(1 for t in live if t["status"] == "done"),
                    "total": len(live),
                },
                "tasks": ts,
            }
        )
    props = proposals(
        conn,
        """pr.project_id = %(pid)s AND (pr.status = 'pending'
            OR (pr.kind IN ('insight', 'risk') AND pr.status = 'accepted')
            OR (pr.kind = 'question' AND pr.status = 'answered'))""",
        {"pid": project_id},
        order="pr.created_at DESC",
    )
    pend = [x for x in props if x["status"] == "pending"]
    from . import lenses, order  # noqa: PLC0415

    # what needs you here and the work still open, placed by the one rule (engine/order.py)
    waiting = [x for x in pend if x["kind"] != "skill"]
    fresh = _asked_and_new(conn, waiting)
    needs = order.ordered(waiting, lambda x: order.of_proposal(x, fresh))
    in_flight = order.ordered(
        [t for t in tasks if t["status"] not in ("done", "cancelled")], order.of_task
    )

    return {
        **lenses.choice(conn, project=p),
        "project": project_head(p),
        "milestones": ms_out,
        "unsorted": by_ms.get(None, []),
        "needs_you": needs,
        "in_flight": in_flight,
        "to_decide": [x for x in pend if x["kind"] in ("plan", "change", "scope", "fact")],
        "insights": [x for x in props if x["kind"] == "insight"],
        "risks": [x for x in props if x["kind"] == "risk"],
        "blockers": [x for x in pend if x["kind"] == "blocker"],
        "questions": [x for x in props if x["kind"] == "question"][:20],
        "journal": journal(conn, project_id=project_id, limit=30),
    }


def task_detail(conn, task_id) -> dict | None:
    rows = task_rows(conn, "t.id = %(id)s", {"id": task_id})
    if not rows:
        return None
    r = rows[0]
    task = {**task_view(r), "description": r["description"], "spec": r["spec"],
            "source": r["source"]}  # fmt: skip
    runs = db.query(conn, "SELECT * FROM runs WHERE task_id = %s ORDER BY attempt", (task_id,))
    arts = db.query(
        conn, "SELECT * FROM artifacts WHERE task_id = %s ORDER BY created_at", (task_id,)
    )
    return {
        "task": task,
        "runs": [
            {
                "id": str(x["id"]),
                "attempt": x["attempt"],
                "status": x["status"],
                "started_at": iso(x["started_at"]),
                "finished_at": iso(x["finished_at"]),
                "tokens": int(x["tokens_in"]) + int(x["tokens_out"]),
                "cost_micros": int(x["cost_micros"]),
                "error": x["error"],
            }
            for x in runs
        ],
        "journal": journal(conn, task_id=task_id, limit=200, newest_first=False),
        "proposals": proposals(conn, "pr.task_id = %(id)s", {"id": task_id}),
        "artifacts": [artifact_view(a) for a in arts],
    }
