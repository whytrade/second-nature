"""Database access layer.

Two ways in:

1. ``tenant_conn(session)`` — the default. Opens a connection, begins a
   transaction, switches role to the non-superuser ``app_user`` for the
   duration of the txn, and sets ``app.tenant_id`` via ``set_config(..., true)``
   *inside that same transaction*. Postgres RLS policies read the GUC and
   apply because ``app_user`` is non-super (superusers bypass RLS
   unconditionally). Both the role switch and the GUC die with the
   transaction, so the connection can be safely returned to the pool.

2. ``admin_conn()`` — explicit opt-out for migrations, seeding, auth lookup,
   tenant provisioning and the worker's cross-tenant "find work" query.
   Switches to the ``app_admin`` role (NOSUPERUSER BYPASSRLS). Loud to read,
   intentional to type.

``query()`` / ``query_one()`` / ``execute()`` only accept the typed wrappers
below, so a stray ``cursor.execute`` on a bare ``psycopg.Connection`` has to be
done deliberately.

Python ``dict`` parameters are sent as ``jsonb`` automatically on pooled
connections. Lists are NOT (they stay Postgres arrays so ``= ANY(%s)`` works):
wrap a list destined for a jsonb column in ``Jsonb(...)``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb, JsonbDumper
from psycopg_pool import ConnectionPool

from .config import settings
from .session import Session

__all__ = [
    "AdminConn",
    "Jsonb",
    "TenantConn",
    "admin_conn",
    "close_pool",
    "execute",
    "init_pool",
    "pool",
    "query",
    "query_one",
    "tenant_conn",
]


def _configure(conn: Connection) -> None:
    conn.adapters.register_dumper(dict, JsonbDumper)


pool = ConnectionPool(
    settings.database_url,
    min_size=1,
    # each task the worker runs at once holds one connection for its run
    max_size=max(10, 2 * settings.worker_concurrency + 6),
    open=False,
    configure=_configure,
)


def init_pool() -> None:
    if pool.closed:
        pool.open(wait=True)


def close_pool() -> None:
    if not pool.closed:
        pool.close()


# --- Typed connection wrappers ----------------------------------------------


@dataclass
class TenantConn:
    """A connection scoped to one tenant via a Postgres GUC + active txn.

    Do not stash this. The wrapping ``tenant_conn`` context manager owns the
    transaction lifecycle; the GUC is local to that transaction.
    """

    raw: Connection
    tenant_id: UUID


@dataclass
class AdminConn:
    """An unscoped connection. Migrations, seeding, platform-admin only."""

    raw: Connection


# --- Connection helpers -----------------------------------------------------


@contextmanager
def tenant_conn(session: Session, *, timeout: float | None = None) -> Iterator[TenantConn]:
    """Open a tenant-scoped, transactional connection.

    Two things happen inside the same transaction, in order:

    1. ``SET LOCAL ROLE app_user`` — drops privileges from the pool's
       connecting role to the non-super ``app_user``. Without this, RLS would
       be a no-op (superusers bypass policies). The role reverts at
       commit/rollback.
    2. ``set_config('app.tenant_id', <uuid>, true)`` — sets the GUC the RLS
       policies read. ``set_config`` (not ``SET LOCAL``) is used so the UUID
       flows through psycopg's parameter binding; no UUID ever touches a SQL
       string. The GUC dies with the transaction too.

    Never reuse the returned connection outside this block. ``timeout``: how
    long to wait for a free connection (the pool's own, 30 s, when None) before
    ``psycopg_pool.PoolTimeout``.
    """
    with pool.connection(timeout=timeout) as raw:
        with raw.transaction():
            with raw.cursor() as cur:
                cur.execute("SET LOCAL ROLE app_user")
                cur.execute(
                    "SELECT set_config('app.tenant_id', %s, true)",
                    (str(session.tenant_id),),
                )
            yield TenantConn(raw=raw, tenant_id=session.tenant_id)


@contextmanager
def admin_conn() -> Iterator[AdminConn]:
    """Open an unscoped (RLS-bypassing) connection.

    Switches to ``app_admin`` (NOSUPERUSER BYPASSRLS) for the duration of the
    transaction via ``SET LOCAL ROLE`` — symmetric with ``tenant_conn``. Admin
    work bypasses every policy but holds no superuser authority. The role
    switch reverts at commit/rollback, so the pooled connection is safe to
    recycle.
    """
    with pool.connection() as raw:
        with raw.transaction():
            with raw.cursor() as cur:
                cur.execute("SET LOCAL ROLE app_admin")
            yield AdminConn(raw=raw)


# --- Query helpers ----------------------------------------------------------


def _check(conn: Any, fn: str) -> None:
    if not isinstance(conn, (TenantConn, AdminConn)):
        raise TypeError(
            f"{fn}() requires TenantConn or AdminConn, got "
            f"{type(conn).__name__}. Open a connection via tenant_conn() or "
            "admin_conn()."
        )


def query(
    conn: TenantConn | AdminConn,
    sql: str,
    params: tuple[Any, ...] | dict[str, Any] = (),
) -> list[dict[str, Any]]:
    """Run a row-returning query (SELECT, or a write with RETURNING).

    Strict by design: calling this on a statement with no result set raises
    loudly rather than silently returning ``[]``; use ``execute()`` for those.
    """
    _check(conn, "query")
    with conn.raw.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return list(cur.fetchall())


def query_one(
    conn: TenantConn | AdminConn,
    sql: str,
    params: tuple[Any, ...] | dict[str, Any] = (),
) -> dict[str, Any] | None:
    """Like ``query()`` but returns the first row or None."""
    _check(conn, "query_one")
    with conn.raw.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def execute(
    conn: TenantConn | AdminConn,
    sql: str,
    params: tuple[Any, ...] | dict[str, Any] = (),
) -> int:
    """Run a write-style statement. Returns the affected row count."""
    _check(conn, "execute")
    with conn.raw.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount
