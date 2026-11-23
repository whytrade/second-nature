"""Agent sessions a person brought, kept to be read again (``agent_sessions``).

Each session is one row, however often it is brought (``history.read_turns``:
its own id, else a fingerprint of its opening): a second batch from the same
computer, or the same sessions from a second computer, adds what is new,
replaces a session that grew, and says what was already here. Each computer's
summary (the profile on ``tenants.onboarding``, the only thing a model is
given) is made again from all of that computer's sessions here, so bringing
more never replaces what came before. Rows carry the project each session ran
in as that summary groups them, so a person reads them by computer, then
project, then the session itself.

Written only on a person's own drop (``onboarding.read_history``), in the
same transaction as the summary; read by the Files screen and Home.
"""

from __future__ import annotations

from typing import Any

from . import db

LIST_MAX = 500


def keep(conn, read: list[dict[str, Any]], *, key: str, machine: str) -> dict[str, Any]:
    """Keep these sessions (``history.read_turns`` results) as this computer's
    (``key``/``machine``). A session already here stays where it is (under the
    computer it first came from); one that grew since gets its new turns.
    ``{new, grown, again, keys}``: how many were new, longer than before, or
    already here as they are, and the computers they are under now."""
    new = grown = again = 0
    keys: list[str] = []
    seen: set[str] = set()
    for r in read:
        if r["ident"] in seen:
            again += 1
            continue
        seen.add(r["ident"])
        rec = r["record"]
        fields = {
            "digest": r["digest"], "title": str(rec.get("title") or "")[:200],
            "opener": str(rec.get("opener") or "")[:400], "started_at": r["started"] or None,
            "turn_count": len(r["turns"]), "cut": bool(r["cut"]),
            "turns": db.Jsonb(r["turns"]), "record": db.Jsonb(rec),
        }  # fmt: skip
        have = db.query_one(conn, "SELECT id, digest, machine_key FROM agent_sessions WHERE ident = %s",
                            (r["ident"],))  # fmt: skip
        if have is None:
            db.execute(
                conn,
                """
                INSERT INTO agent_sessions (tenant_id, ident, machine_key, machine, digest, title,
                    opener, started_at, turn_count, cut, turns, record, created_at)
                VALUES (%(t)s, %(ident)s, %(key)s, %(machine)s, %(digest)s, %(title)s, %(opener)s,
                    %(started_at)s, %(turn_count)s, %(cut)s, %(turns)s, %(record)s,
                    clock_timestamp())
                """,
                {"t": conn.tenant_id, "ident": r["ident"], "key": key, "machine": machine[:80], **fields},
            )
            new += 1
            keys.append(key)
            continue
        keys.append(have["machine_key"])
        if have["digest"] == r["digest"]:
            again += 1
            continue
        db.execute(
            conn,
            """
            UPDATE agent_sessions SET digest = %(digest)s, title = %(title)s, opener = %(opener)s,
                started_at = coalesce(%(started_at)s, started_at), turn_count = %(turn_count)s,
                cut = %(cut)s, turns = %(turns)s, record = %(record)s
            WHERE id = %(id)s
            """,
            {"id": have["id"], **fields},
        )
        grown += 1
    return {"new": new, "grown": grown, "again": again, "keys": list(dict.fromkeys(keys))}


def records(conn, key: str) -> list[tuple[str, dict[str, Any]]]:
    """``(id, record)`` of every session kept as this computer's, oldest first
    (a summary keeps the newest openers)."""
    rows = db.query(
        conn,
        "SELECT id, record FROM agent_sessions WHERE machine_key = %s"
        " ORDER BY started_at ASC NULLS LAST, created_at, id",
        (key,),
    )
    return [(str(r["id"]), dict(r["record"] or {})) for r in rows]


def place(conn, ids_by_project: dict[str, list[str]], names: dict[str, str]) -> None:
    """Each session under the project its computer's summary puts it in."""
    for project, ids in ids_by_project.items():
        name = str(names.get(project) or "")[:200]
        db.execute(
            conn,
            "UPDATE agent_sessions SET project_key = %s, project = %s"
            " WHERE id = ANY(%s::uuid[]) AND (project_key <> %s OR project <> %s)",
            (project[:200], name, ids, project[:200], name),
        )


def stored(conn) -> dict[str, dict[str, int]]:
    """How many sessions are kept, by computer and then project."""
    out: dict[str, dict[str, int]] = {}
    for r in db.query(conn, "SELECT machine_key, project_key, count(*) AS n FROM agent_sessions GROUP BY 1, 2"):
        out.setdefault(r["machine_key"], {})[r["project_key"]] = int(r["n"])
    return out


def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


def listing(conn, key: str, project: str) -> list[dict[str, Any]]:
    """One project's sessions from one computer, newest first."""
    rows = db.query(
        conn,
        """
        SELECT id, title, opener, started_at, turn_count, created_at FROM agent_sessions
        WHERE machine_key = %s AND project_key = %s
        ORDER BY coalesce(started_at, created_at) DESC, id LIMIT %s
        """,
        (key, project, LIST_MAX),
    )
    return [{"id": str(r["id"]), "title": r["title"], "opener": r["opener"],
             "started_at": _iso(r["started_at"] or r["created_at"]), "turns": r["turn_count"]}
            for r in rows]  # fmt: skip


def one(conn, session_id: str) -> dict[str, Any] | None:
    """One session as it is read: who said what, in order."""
    r = db.query_one(
        conn,
        "SELECT id, title, opener, machine, machine_key, project, project_key, started_at,"
        " created_at, turns, cut FROM agent_sessions WHERE id = %s",
        (session_id,),
    )
    if r is None:
        return None
    return {"id": str(r["id"]), "title": r["title"], "opener": r["opener"], "machine": r["machine"],
            "machine_key": r["machine_key"], "project": r["project"], "project_key": r["project_key"],
            "started_at": _iso(r["started_at"] or r["created_at"]), "turns": r["turns"] or [],
            "cut": r["cut"]}  # fmt: skip
