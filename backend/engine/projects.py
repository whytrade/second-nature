"""Projects, milestones, people lookups."""

from __future__ import annotations

import re
from typing import Any

from .. import db
from . import INBOX_KEY, add_checkpoint

_STOP = {"the", "a", "an", "of", "and", "for", "to", "in", "on", "with", "our", "my"}


def key_candidates(name: str) -> list[str]:
    """Candidate project keys (2–5 upper-case letters) derived from a name,
    best first: initials of the significant words, then the first word."""
    words = [w for w in re.findall(r"[A-Za-z]+", name)]
    significant = [w for w in words if w.lower() not in _STOP] or words
    out: list[str] = []
    if len(significant) >= 2:
        initials = "".join(w[0] for w in significant).upper()
        out.append(initials[:5])
        # initials + the next letters of the first word (SLF → SPLF …)
        first = significant[0].upper()
        for n in range(2, 4):
            out.append((first[:n] + initials[1:])[:5])
    if significant:
        first = significant[0].upper()
        out += [first[:3], first[:4], first[:5], first[:2]]
    return [c for c in dict.fromkeys(out) if 2 <= len(c) <= 5]


def derive_key(conn, name: str) -> str:
    """A key unique within the tenant: candidates first, then a letter suffix."""
    taken = {r["key"] for r in db.query(conn, "SELECT key FROM projects")}
    taken.add(INBOX_KEY)
    cands = key_candidates(name) or ["PRJ"]
    for c in cands:
        if c not in taken:
            return c
    base = cands[0][:4] if len(cands[0]) >= 2 else "PRJ"
    for a in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if base + a not in taken:
            return base + a
    for a in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if base[:3] + a + b not in taken:
                return base[:3] + a + b
    raise ValueError("no free project key")


def create_project(conn, *, name: str, goal: str = "", key: str | None = None) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("project name is required")
    key = key or derive_key(conn, name)
    row = db.query_one(
        conn,
        """
        INSERT INTO projects (tenant_id, key, name, goal)
        VALUES (%s, %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, key, name, goal.strip()),
    )
    add_checkpoint(conn, kind="note", summary="Project created", project_id=row["id"])
    return row


def get_project(conn, project_id) -> dict | None:
    return db.query_one(conn, "SELECT * FROM projects WHERE id = %s", (project_id,))


def create_milestone(
    conn, *, project_id, name: str, position: int | None = None, place: str | None = None
) -> dict:
    if position is None:
        row = db.query_one(
            conn,
            "SELECT coalesce(max(position), -1) + 1 AS p FROM milestones WHERE project_id = %s",
            (project_id,),
        )
        position = row["p"]
    return db.query_one(
        conn,
        """
        INSERT INTO milestones (tenant_id, project_id, name, position, place)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, project_id, name, position, (place or "").strip() or None),
    )


def current_milestone(conn, project_id) -> dict | None:
    """The first open milestone by position (what "this milestone" means)."""
    return db.query_one(
        conn,
        """
        SELECT * FROM milestones WHERE project_id = %s AND status = 'open'
        ORDER BY position, created_at LIMIT 1
        """,
        (project_id,),
    )


def refresh_milestone_status(conn, milestone_id) -> None:
    """A milestone is done when every non-cancelled task in it is done."""
    if milestone_id is None:
        return
    db.execute(
        conn,
        """
        UPDATE milestones m SET status = CASE WHEN EXISTS (
            SELECT 1 FROM tasks t WHERE t.milestone_id = m.id
              AND t.status NOT IN ('done', 'cancelled')) OR NOT EXISTS (
            SELECT 1 FROM tasks t WHERE t.milestone_id = m.id AND t.status = 'done')
          THEN 'open' ELSE 'done' END
        WHERE m.id = %s
        """,
        (milestone_id,),
    )


def owner_name(conn) -> str:
    """Display name of the tenant's owner (who "Waiting on" points at)."""
    row = db.query_one(
        conn,
        """
        SELECT coalesce(p.name, u.name, u.email) AS name
        FROM users u LEFT JOIN people p ON p.user_id = u.id
        WHERE u.role = 'owner' ORDER BY u.created_at LIMIT 1
        """,
    )
    return (row or {}).get("name") or "the owner"


def person_for_user(conn, session) -> dict:
    """The ``people`` row for the signed-in user, created if missing."""
    row = db.query_one(conn, "SELECT * FROM people WHERE user_id = %s", (session.user_id,))
    if row is None:
        row = db.query_one(
            conn,
            """
            INSERT INTO people (tenant_id, name, kind, email, user_id)
            VALUES (%s, %s, 'human', %s, %s) RETURNING *
            """,
            (conn.tenant_id, session.name or session.email, session.email, session.user_id),
        )
    return row


def list_people(conn) -> list[dict[str, Any]]:
    """The team; a person who signs in here carries ``user_id``, their ``role``
    (owner | member) and the colour they chose (``color``, None when none)."""
    rows = db.query(
        conn,
        """
        SELECT p.id, p.name, p.title, p.kind, p.user_id, u.color, u.role
        FROM people p LEFT JOIN users u ON u.id = p.user_id
        ORDER BY p.kind, p.name
        """,
    )
    return [
        {"id": str(r["id"]), "name": r["name"], "title": r["title"], "kind": r["kind"],
         "user_id": str(r["user_id"]) if r["user_id"] else None, "role": r["role"],
         "color": r["color"]}
        for r in rows
    ]  # fmt: skip
