"""Shared helpers for the ENGINE tests (projects, proposals, worker, home)."""

from __future__ import annotations

from typing import Any

from backend import auth, db, tools
from backend.tools import _test_tool  # noqa: F401 — registers "_test"


def client_for(session):
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from backend.main import app  # noqa: PLC0415

    c = TestClient(app)
    c.cookies.set(auth.COOKIE, auth.create_session(session.user_id, session.tenant_id))
    return c


def load_tools() -> None:
    tools.load_all()


def checkpoints(session, task_id) -> list[dict[str, Any]]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn, "SELECT * FROM checkpoints WHERE task_id = %s ORDER BY seq", (task_id,)
        )


def kinds(session, task_id) -> list[str]:
    return [c["kind"] for c in checkpoints(session, task_id)]


def task(session, task_id) -> dict[str, Any]:
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT * FROM tasks WHERE id = %s", (task_id,))


def pending(session, task_id=None, kind=None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM proposals WHERE status = 'pending'"
    params: list[Any] = []
    if task_id is not None:
        sql += " AND task_id = %s"
        params.append(task_id)
    if kind is not None:
        sql += " AND kind = %s"
        params.append(kind)
    with db.tenant_conn(session) as conn:
        return db.query(conn, sql + " ORDER BY created_at", tuple(params))


def make_prior(
    session,
    *,
    facet: str,
    field: str,
    value: Any,
    confirmed: bool,
    scope_kind: str = "org",
    scope_ref: str = "",
    label: str | None = None,
) -> str:
    """Insert a facet field directly (independent of the compiler)."""
    with db.tenant_conn(session) as conn:
        f = db.query_one(
            conn,
            """
            INSERT INTO facets (tenant_id, key, label) VALUES (%s, %s, %s)
            ON CONFLICT (tenant_id, key) DO UPDATE SET label = facets.label RETURNING id
            """,
            (conn.tenant_id, facet, facet.title()),
        )
        row = db.query_one(
            conn,
            """
            INSERT INTO facet_fields (tenant_id, facet_id, field, label, scope_kind, scope_ref,
                mode, derived_value, derived_support, derived_total, compiled_at,
                confirmed_value, confirmed_at, trust)
            VALUES (%s, %s, %s, %s, %s, %s, 'hard', %s, 5, 5, now(), %s, %s, %s)
            RETURNING id
            """,
            (
                conn.tenant_id,
                f["id"],
                field,
                label or field,
                scope_kind,
                scope_ref,
                db.Jsonb(value),
                db.Jsonb(value) if confirmed else None,
                _now(conn) if confirmed else None,
                "confirmed" if confirmed else "derived",
            ),
        )
    return str(row["id"])


def _now(conn):
    return db.query_one(conn, "SELECT now() AS n")["n"]
