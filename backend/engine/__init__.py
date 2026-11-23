# OWNER: ENGINE — created by FOUNDATION with real minimal bodies because every
# module depends on them. Keep these exact signatures; extend the bodies.
"""Task/decision engine primitives.

All functions take an already tenant-scoped ``conn: TenantConn`` and return
the inserted/selected row as a dict. ``tenant_id`` always comes from the conn.
"""

from __future__ import annotations

from typing import Any

from .. import db

DEFAULT_GATE_POLICY = {"plan": True, "run": False, "review": True, "approve": False}
INBOX_KEY = "INBOX"
KINDS = ("research", "build", "ops", "chore")
STAGES = ("plan", "run", "review", "approve", "done")


class Blocked(Exception):  # noqa: N818 — a state, not an error
    """Raised by an executor/tool when a run cannot proceed until a person acts
    (missing API key, missing system dependency…). The worker turns it into a
    ``blocked`` checkpoint + a blocker proposal "Waiting on <owner>"."""

    def __init__(self, reason: str, *, waiting_on: str | None = None, needs: str | None = None):
        self.reason = reason
        self.waiting_on = waiting_on
        self.needs = needs
        super().__init__(reason)


def create_proposal(
    conn,
    *,
    kind,
    title,
    body="",
    payload=None,
    project_id=None,
    milestone_id=None,
    task_id=None,
    run_id=None,
    options=None,
    leaning=None,
    waiting_on=None,
    source_app="",
    source=None,
    category=None,
    signature=None,
    priors_used=None,
    destination=None,
) -> dict:
    return db.query_one(
        conn,
        """
        INSERT INTO proposals
            (tenant_id, kind, title, body, payload, project_id, milestone_id,
             task_id, run_id, options, leaning, waiting_on, source_app, source,
             category, signature, priors_used, destination)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            conn.tenant_id,
            kind,
            title,
            body,
            db.Jsonb(payload if payload is not None else {}),
            project_id,
            milestone_id,
            task_id,
            run_id,
            db.Jsonb(options) if options is not None else None,
            leaning,
            waiting_on,
            source_app,
            db.Jsonb(source) if source is not None else None,
            category,
            signature,
            db.Jsonb(priors_used or []),
            destination,
        ),
    )


def add_checkpoint(
    conn, *, kind, summary, data=None, run_id=None, task_id=None, project_id=None
) -> dict:
    """Append a journal entry. Fills task_id from the run and project_id from
    the task when omitted, and bumps last_checkpoint_at (stale detection)."""
    if run_id is not None and task_id is None:
        row = db.query_one(conn, "SELECT task_id FROM runs WHERE id = %s", (run_id,))
        task_id = row["task_id"] if row else None
    if task_id is not None and project_id is None:
        row = db.query_one(conn, "SELECT project_id FROM tasks WHERE id = %s", (task_id,))
        project_id = row["project_id"] if row else None

    cp = db.query_one(
        conn,
        """
        INSERT INTO checkpoints (tenant_id, run_id, task_id, project_id, kind, summary, data)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (conn.tenant_id, run_id, task_id, project_id, kind, summary, db.Jsonb(data or {})),
    )
    if task_id is not None:
        db.execute(
            conn,
            "UPDATE tasks SET last_checkpoint_at = %s WHERE id = %s",
            (cp["created_at"], task_id),
        )
    if run_id is not None:
        db.execute(
            conn,
            "UPDATE runs SET last_checkpoint_at = %s WHERE id = %s",
            (cp["created_at"], run_id),
        )
    return cp


def add_checkpoint_now(
    tenant_id, *, kind, summary, data=None, run_id=None, task_id=None, project_id=None
) -> dict | None:
    """Append a journal line on an INDEPENDENT short connection, so it is
    visible (and kept) the moment it happens, whatever the caller's
    transaction does next — a journal line is a fact about what happened.

    INSERT only: it never updates ``tasks``/``runs`` rows the caller's
    transaction may hold, so it cannot wait on them (stale detection reads
    the latest checkpoint's time directly). Returns None when the row cannot
    be written independently (e.g. it references a run the caller has not
    committed yet); the caller then writes it in its own transaction."""
    import psycopg  # noqa: PLC0415

    from ..session import Session  # noqa: PLC0415

    try:
        with db.tenant_conn(Session.system(tenant_id)) as own:
            if task_id is not None and project_id is None:
                row = db.query_one(own, "SELECT project_id FROM tasks WHERE id = %s", (task_id,))
                if row is None:
                    return None  # the task itself is not committed yet
                project_id = row["project_id"]
            return db.query_one(
                own,
                """
                INSERT INTO checkpoints (tenant_id, run_id, task_id, project_id, kind, summary, data)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (tenant_id, run_id, task_id, project_id, kind, summary, db.Jsonb(data or {})),
            )
    except psycopg.errors.ForeignKeyViolation:
        return None


def create_task(
    conn,
    *,
    project_id,
    title,
    kind,
    milestone_id=None,
    description="",
    spec=None,
    gate_policy=None,
    source="manual",
) -> dict:
    """Insert a queued task. ``seq`` comes from ``projects.next_seq`` under a
    row lock so concurrent creators never collide. The returned dict carries
    ``ref`` = ``<project.key>-<seq>``."""
    return insert_task(
        conn,
        project_id=project_id,
        title=title,
        kind=kind,
        milestone_id=milestone_id,
        description=description,
        spec=spec,
        gate_policy=gate_policy,
        source=source,
    )


def insert_task(
    conn,
    *,
    project_id,
    title,
    kind,
    milestone_id=None,
    description="",
    spec=None,
    gate_policy=None,
    source="manual",
    stage="plan",
    origin_proposal_id=None,
    assignee_person_id=None,
    on_day=None,
    from_time=None,
    to_time=None,
    place=None,
) -> dict:
    """``create_task`` plus the fields the engine sets itself (stage, origin)
    and the optional facts a lens reads: when (``on_day``, a time range), where
    (``place``) and who (``assignee_person_id``)."""
    project = db.query_one(
        conn,
        "SELECT key, next_seq FROM projects WHERE id = %s FOR UPDATE",
        (project_id,),
    )
    if project is None:
        raise LookupError(f"project {project_id} not found")
    seq = project["next_seq"]
    db.execute(conn, "UPDATE projects SET next_seq = next_seq + 1 WHERE id = %s", (project_id,))
    task = db.query_one(
        conn,
        """
        INSERT INTO tasks
            (tenant_id, project_id, milestone_id, seq, kind, title, description,
             spec, gate_policy, source, stage, origin_proposal_id, assignee_person_id,
             on_day, from_time, to_time, place)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            conn.tenant_id,
            project_id,
            milestone_id,
            seq,
            kind,
            title,
            description,
            # ``agent`` (an outside agent holds the task) is set only by engine/outside.py
            db.Jsonb({k: v for k, v in (spec or {}).items() if k != "agent"}),
            db.Jsonb({**DEFAULT_GATE_POLICY, **(gate_policy or {})}),
            source,
            stage,
            origin_proposal_id,
            assignee_person_id,
            on_day,
            from_time,
            to_time,
            (place or "").strip() or None,
        ),
    )
    task["ref"] = f"{project['key']}-{seq}"
    return task


def default_inbox_project(conn) -> dict:
    """The tenant's Inbox project (for one-offs), created if missing."""
    row = _inbox(conn)
    if row is None:
        db.execute(
            conn,
            """
            INSERT INTO projects (tenant_id, key, name, goal, is_inbox)
            VALUES (%s, %s, 'Inbox', 'One-off tasks', true)
            ON CONFLICT DO NOTHING
            """,
            (conn.tenant_id, INBOX_KEY),
        )
        row = _inbox(conn)
    return row


def _inbox(conn) -> dict[str, Any] | None:
    return db.query_one(conn, "SELECT * FROM projects WHERE is_inbox")
