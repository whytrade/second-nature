"""Task state transitions. The audited tools in ``backend/tools/tasks.py`` and
the worker both go through these, so there is one definition of each move."""

from __future__ import annotations

from typing import Any

from .. import db
from . import STAGES
from .projects import refresh_milestone_status

TASK_WITH_REF = """
    SELECT t.*, p.key || '-' || t.seq AS ref, p.key AS project_key, p.name AS project_name
    FROM tasks t JOIN projects p ON p.id = t.project_id
"""


def get_task(conn, task_id, *, lock: bool = False) -> dict | None:
    sql = TASK_WITH_REF + " WHERE t.id = %s"
    if lock:
        sql += " FOR UPDATE OF t"
    return db.query_one(conn, sql, (task_id,))


def require_task(conn, task_id, *, lock: bool = False) -> dict:
    task = get_task(conn, task_id, lock=lock)
    if task is None:
        raise LookupError(f"task {task_id} not found")
    return task


# Who asked for a task (``t``, a tasks row), as a users.id: the person who created
# it (``spec.asked_by``, set by ``tasks.create``; before that, the signed-in person
# who typed it into the app, ``spec.origin``), else the person who accepted the
# proposal it came from (a step of a plan they accepted). NULL: nobody did.
ASKER_SQL = """coalesce(
    CASE WHEN t.spec ->> 'asked_by' ~ '^[0-9a-f-]{36}$' THEN (t.spec ->> 'asked_by')::uuid END,
    (SELECT u.id FROM users u WHERE t.spec -> 'origin' ->> 'channel' = 'web'
        AND u.email = lower(t.spec -> 'origin' ->> 'sender')),
    (SELECT o.decided_by_user_id FROM proposals o WHERE o.id = t.origin_proposal_id))"""


def asker(conn, task_id) -> dict | None:
    """The person who asked for the task (``id``, ``name``), when known by name."""
    row = db.query_one(
        conn,
        f"SELECT u.id, u.name FROM tasks t JOIN users u ON u.id = {ASKER_SQL} WHERE t.id = %s",
        (task_id,),
    )
    return row if row and (row["name"] or "").strip() else None


def complete(conn, task_id) -> dict:
    task = db.query_one(
        conn,
        """
        UPDATE tasks SET status = 'done', stage = 'done', done_at = now(), waiting_on = NULL
        WHERE id = %s RETURNING *
        """,
        (task_id,),
    )
    if task is None:
        raise LookupError(f"task {task_id} not found")
    refresh_milestone_status(conn, task["milestone_id"])
    return task


def requeue(
    conn,
    task_id,
    *,
    stage: str | None = None,
    answer: dict | None = None,
    spec_patch: dict | None = None,
    gate_passed: str | None = None,
) -> dict:
    """Back to ``queued`` (the worker picks it up). ``answer`` is appended to
    ``spec.answers`` so the next run sees it; ``gate_passed`` records that a
    human cleared that gate (``spec.gates_passed``)."""
    task = require_task(conn, task_id, lock=True)
    if task["status"] == "running":
        raise ValueError(f"task {task['ref']} is running")
    spec: dict[str, Any] = dict(task["spec"] or {})
    if spec_patch:
        # who holds the task (``engine/outside.py``) is not a patch's to change
        spec.update({k: v for k, v in spec_patch.items() if k != "agent"})
    if answer is not None:
        spec["answers"] = [*(spec.get("answers") or []), answer]
    if gate_passed:
        passed = list(spec.get("gates_passed") or [])
        if gate_passed not in passed:
            passed.append(gate_passed)
        spec["gates_passed"] = passed
    if stage is not None and stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    new_stage = stage or (
        task["stage"] if task["stage"] not in ("done", "review", "approve") else "run"
    )
    row = db.query_one(
        conn,
        """
        UPDATE tasks SET status = 'queued', stage = %s, spec = %s, waiting_on = NULL, done_at = NULL
        WHERE id = %s RETURNING *
        """,
        (new_stage, db.Jsonb(spec), task_id),
    )
    if task["milestone_id"]:
        refresh_milestone_status(conn, task["milestone_id"])
    return row


def cancel(conn, task_id) -> dict:
    """Cancel a task. A step of a plan takes the steps after it along: they
    were waiting on it, and the plan ends there (``engine.chain``)."""
    task = require_task(conn, task_id, lock=True)
    if task["status"] in ("done", "cancelled"):
        raise ValueError(f"task {task['ref']} is already {task['status']}")
    row = _cancel_one(conn, task)
    if task["source"] == "plan" and task["origin_proposal_id"]:
        later = db.query(
            conn,
            """
            SELECT id FROM tasks WHERE origin_proposal_id = %s AND source = 'plan' AND seq > %s
              AND status NOT IN ('done', 'cancelled')
            ORDER BY seq FOR UPDATE
            """,
            (task["origin_proposal_id"], task["seq"]),
        )
        from . import add_checkpoint  # noqa: PLC0415

        for r in later:
            _cancel_one(conn, require_task(conn, r["id"]))
            add_checkpoint(conn, kind="note", summary="Cancelled with an earlier step",
                           task_id=r["id"])  # fmt: skip
    return row


def _cancel_one(conn, task: dict) -> dict:
    db.execute(
        conn,
        """
        UPDATE runs SET status = 'cancelled', finished_at = coalesce(finished_at, now())
        WHERE task_id = %s AND status IN ('queued', 'running', 'blocked')
        """,
        (task["id"],),
    )
    supersede_pending(conn, task["id"])
    row = db.query_one(
        conn,
        "UPDATE tasks SET status = 'cancelled', waiting_on = NULL WHERE id = %s RETURNING *",
        (task["id"],),
    )
    refresh_milestone_status(conn, task["milestone_id"])
    return row


def retry(conn, task_id) -> tuple[dict, int]:
    """Queue a parked/failed/cancelled task again — or a STALE running one,
    whose live run is cancelled first (its late outcome is then dropped by the
    worker, so the task never runs twice to completion). Every pending
    proposal of the task is superseded (blocker, gate, question…), and the
    task goes back to the stage it was parked at: a task cancelled at the plan
    gate faces the plan gate again. Returns ``(task_row, superseded)``."""
    from .views import task_row  # noqa: PLC0415 — read model, avoids an import cycle

    task = require_task(conn, task_id, lock=True)
    if task["status"] == "running":
        row = task_row(conn, task_id)
        if not (row and row["stale"]):
            raise ValueError(f"task {task['ref']} is running")
        db.execute(
            conn,
            """
            UPDATE runs SET status = 'cancelled', finished_at = now(),
                error = 'abandoned: no checkpoint for too long; retried'
            WHERE task_id = %s AND status IN ('queued', 'running')
            """,
            (task_id,),
        )
        db.execute(conn, "UPDATE tasks SET status = 'waiting' WHERE id = %s", (task_id,))
    elif task["status"] in ("queued", "done"):
        raise ValueError(f"task {task['ref']} is {task['status']}")
    n = supersede_pending(conn, task_id)
    stage = task["stage"] if task["stage"] in ("plan", "run") else "run"
    return requeue(conn, task_id, stage=stage), n


def supersede_pending(conn, task_id, *, kinds: tuple[str, ...] | None = None) -> int:
    sql = "UPDATE proposals SET status = 'superseded' WHERE task_id = %s AND status = 'pending'"
    params: tuple = (task_id,)
    if kinds:
        sql += " AND kind = ANY(%s)"
        params = (task_id, list(kinds))
    return db.execute(conn, sql, params)


def wait(conn, task_id, *, stage: str | None = None, waiting_on: str | None = None) -> dict:
    return db.query_one(
        conn,
        """
        UPDATE tasks SET status = 'waiting', stage = coalesce(%s, stage), waiting_on = %s
        WHERE id = %s RETURNING *
        """,
        (stage, waiting_on, task_id),
    )


_KEEP = object()


def person_id_for(conn, who: str):
    """The person a name means, or LookupError: a name nobody here has is a
    mistake to report, not a person to invent."""
    row = db.query_one(
        conn, "SELECT id FROM people WHERE lower(btrim(name)) = lower(btrim(%s)) LIMIT 1", (who,)
    )
    if row is None:
        raise LookupError(f"no person named {who.strip()!r}")
    return row["id"]


def update(
    conn,
    task_id,
    *,
    title=None,
    milestone_id=None,
    gate_policy=None,
    clear_milestone=False,
    on_day=_KEEP,
    from_time=_KEEP,
    to_time=_KEEP,
    place=_KEEP,
    assignee_person_id=_KEEP,
):
    """Change what a task is called, where it sits, who decides its gates, and
    the optional facts a lens reads (when, where, who). The when/where/who
    arguments keep the stored value unless given; ``None`` clears. Clearing the
    day clears its time range with it."""
    task = require_task(conn, task_id, lock=True)
    if milestone_id is not None:
        m = db.query_one(conn, "SELECT project_id FROM milestones WHERE id = %s", (milestone_id,))
        if m is None or m["project_id"] != task["project_id"]:
            raise ValueError("milestone does not belong to the task's project")
    policy = {**(task["gate_policy"] or {}), **(gate_policy or {})}
    day = task["on_day"] if on_day is _KEEP else on_day
    start = task["from_time"] if from_time is _KEEP else from_time
    end = task["to_time"] if to_time is _KEEP else to_time
    if day is None:
        if (from_time is not _KEEP and from_time) or (to_time is not _KEEP and to_time):
            raise ValueError("a time needs a day")
        start = end = None
    if start is None:
        if to_time is not _KEEP and to_time:
            raise ValueError("an end time needs a start time")
        end = None
    if end is not None and end <= start:
        raise ValueError("the end time must be after the start time")
    where = task["place"] if place is _KEEP else ((place or "").strip() or None)
    who = task["assignee_person_id"] if assignee_person_id is _KEEP else assignee_person_id
    row = db.query_one(
        conn,
        """
        UPDATE tasks SET title = coalesce(%s, title),
            milestone_id = CASE WHEN %s THEN NULL ELSE coalesce(%s, milestone_id) END,
            gate_policy = %s, on_day = %s, from_time = %s, to_time = %s, place = %s,
            assignee_person_id = %s
        WHERE id = %s RETURNING *
        """,
        (title, clear_milestone, milestone_id, db.Jsonb(policy), day, start, end, where, who,
         task_id),
    )  # fmt: skip
    for mid in {task["milestone_id"], row["milestone_id"]} - {None}:
        refresh_milestone_status(conn, mid)
    return row
