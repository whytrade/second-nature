"""Cross-tenant isolation guard — the permanent CI fence around Law 1.

* A meta-test enumerates every table in the schema and asserts RLS is
  enabled + FORCED with the canonical policy, that the table carries the
  ``(tenant_id, id)`` compound key, and that every FK between business tables
  is composite on ``tenant_id``. Only the explicit platform allowlist is exempt.
* ``ROWS`` says how to insert one row into each business table; a meta-test
  fails if a table exists without an entry here, so a new table can't skip
  the behavioural checks below.

Tests commit on purpose — RLS only matters when one transaction can see what
another committed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from uuid import UUID

import psycopg
import pytest

from backend import db, engine

# No RLS, no app_user grants, admin_conn only. Each holds secrets' hashes that
# are looked up BEFORE a tenant is known (a session token, a sign-in link, an
# access key, a join link), so there is no tenant GUC to filter by yet.
PLATFORM_TABLES = {
    "alembic_version", "auth_sessions", "magic_links", "access_keys", "join_links", "device_asks",
    "app_ties",
}
APPEND_ONLY = {"checkpoints", "tool_call_log", "llm_calls", "policy_versions", "distill_ledger"}

Row = Callable[[UUID, Mapping[str, UUID]], tuple[str, tuple]]
_LETTERS = "upper(translate(substr(md5(random()::text), 1, 5), '0123456789', 'ghijklmnop'))"

ROWS: dict[str, Row] = {
    "users": lambda t, k: (
        "INSERT INTO users (tenant_id, email, name) "
        "VALUES (%s, 'u-' || gen_random_uuid() || '@x.test', 'U') RETURNING id",
        (t,),
    ),
    "secrets": lambda t, k: (
        "INSERT INTO secrets (tenant_id, key, value) VALUES (%s, 'k-' || gen_random_uuid(), 'v') RETURNING id",
        (t,),
    ),
    "people": lambda t, k: (
        "INSERT INTO people (tenant_id, name, user_id) VALUES (%s, 'P', %s) RETURNING id",
        (t, k["user_id"]),
    ),
    "projects": lambda t, k: (
        f"INSERT INTO projects (tenant_id, key, name) VALUES (%s, {_LETTERS}, 'P') RETURNING id",
        (t,),
    ),
    "milestones": lambda t, k: (
        "INSERT INTO milestones (tenant_id, project_id, name) VALUES (%s, %s, 'M') RETURNING id",
        (t, k["project_id"]),
    ),
    "tasks": lambda t, k: (
        "INSERT INTO tasks (tenant_id, project_id, milestone_id, seq, kind, title) "
        "VALUES (%s, %s, %s, 1000 + floor(random() * 1e8)::int, 'chore', 'T') RETURNING id",
        (t, k["project_id"], k["milestone_id"]),
    ),
    "runs": lambda t, k: (
        "INSERT INTO runs (tenant_id, task_id, attempt) "
        "VALUES (%s, %s, 100 + floor(random() * 1e8)::int) RETURNING id",
        (t, k["task_id"]),
    ),
    "proposals": lambda t, k: (
        "INSERT INTO proposals (tenant_id, kind, title, project_id, task_id, run_id) "
        "VALUES (%s, 'risk', 'R', %s, %s, %s) RETURNING id",
        (t, k["project_id"], k["task_id"], k["run_id"]),
    ),
    "checkpoints": lambda t, k: (
        "INSERT INTO checkpoints (tenant_id, task_id, run_id, kind, summary) "
        "VALUES (%s, %s, %s, 'note', 'n') RETURNING id",
        (t, k["task_id"], k["run_id"]),
    ),
    "corrections": lambda t, k: (
        "INSERT INTO corrections (tenant_id, signature, facet, field, kind) "
        "VALUES (%s, 's-' || gen_random_uuid(), 'f', 'x', 'edit') RETURNING id",
        (t,),
    ),
    "facets": lambda t, k: (
        "INSERT INTO facets (tenant_id, key) VALUES (%s, 'f-' || gen_random_uuid()) RETURNING id",
        (t,),
    ),
    "facet_fields": lambda t, k: (
        "INSERT INTO facet_fields (tenant_id, facet_id, field) "
        "VALUES (%s, %s, 'x-' || gen_random_uuid()) RETURNING id",
        (t, k["facet_id"]),
    ),
    "packs_installed": lambda t, k: (
        "INSERT INTO packs_installed (tenant_id, pack_key, installed_by_user_id) "
        "VALUES (%s, 'p-' || gen_random_uuid(), %s) RETURNING id",
        (t, k["user_id"]),
    ),
    "artifacts": lambda t, k: (
        "INSERT INTO artifacts (tenant_id, kind, title, task_id) VALUES (%s, 'note', 'A', %s) RETURNING id",
        (t, k["task_id"]),
    ),
    "tool_call_log": lambda t, k: (
        "INSERT INTO tool_call_log (tenant_id, tool, status) VALUES (%s, 'x', 'ok') RETURNING id",
        (t,),
    ),
    "llm_calls": lambda t, k: (
        "INSERT INTO llm_calls (tenant_id, app) VALUES (%s, 'x') RETURNING id",
        (t,),
    ),
    "reviewer_predictions": lambda t, k: (
        "INSERT INTO reviewer_predictions (tenant_id, proposal_id, project_id, task_id, kind,"
        " stage, predicted) VALUES (%s, %s, %s, %s, 'ops', 'review', 'accept') RETURNING id",
        (t, k["proposal_id"], k["project_id"], k["task_id"]),
    ),
    "channel_messages": lambda t, k: (
        "INSERT INTO channel_messages (tenant_id, channel, direction, text, proposal_id) "
        "VALUES (%s, 'web', 'in', 'hi', %s) RETURNING id",
        (t, k["proposal_id"]),
    ),
    "policy_rules": lambda t, k: (
        "INSERT INTO policy_rules (tenant_id, scope_kind, scope_ref, project_id, text,"
        " created_by_user_id) VALUES (%s, 'project', %s::text, %s, 'Keep it short', %s)"
        " RETURNING id",
        (t, k["project_id"], k["project_id"], k["user_id"]),
    ),
    "linked_servers": lambda t, k: (
        "INSERT INTO linked_servers (tenant_id, name, slug, url, created_by_user_id) VALUES "
        "(%s, 'S', 's' || substr(md5(random()::text), 1, 8), 'https://tools.example/mcp', %s)"
        " RETURNING id",
        (t, k["user_id"]),
    ),
    "linked_tools": lambda t, k: (
        "WITH s AS (INSERT INTO linked_servers (tenant_id, name, slug, url) VALUES "
        "(%s, 'S', 's' || substr(md5(random()::text), 1, 8), 'https://tools.example/mcp')"
        " RETURNING id, slug) "
        "INSERT INTO linked_tools (tenant_id, server_id, remote_name, name, fingerprint) "
        "SELECT %s, s.id, 'look', s.slug || '.look', 'f' FROM s RETURNING id",
        (t, t),
    ),
    "folder_links": lambda t, k: (
        "INSERT INTO folder_links (tenant_id, name, folder, token_hash, created_by) VALUES "
        "(%s, 'F', 'f' || substr(md5(random()::text), 1, 8), md5(random()::text), %s)"
        " RETURNING id",
        (t, k["user_id"]),
    ),
    "folder_link_files": lambda t, k: (
        "WITH l AS (INSERT INTO folder_links (tenant_id, name, folder, token_hash, created_by)"
        " VALUES (%s, 'F', 'f' || substr(md5(random()::text), 1, 8), md5(random()::text), %s)"
        " RETURNING id), "
        "a AS (INSERT INTO artifacts (tenant_id, kind, title) VALUES (%s, 'file', 'A') RETURNING id) "
        "INSERT INTO folder_link_files (tenant_id, link_id, direction, path, artifact_id, sha256) "
        "SELECT %s, l.id, 'in', 'p', a.id, 's' FROM l, a RETURNING id",
        (t, k["user_id"], t, t),
    ),
    "app_links": lambda t, k: (
        "INSERT INTO app_links (tenant_id, user_id, code_hash, expires_at) VALUES "
        "(%s, %s, md5(random()::text), now() + interval '15 minutes') RETURNING id",
        (t, k["user_id"]),
    ),
    "agent_sessions": lambda t, k: (
        "INSERT INTO agent_sessions (tenant_id, ident, digest, machine_key, machine) VALUES "
        "(%s, 's:' || md5(random()::text), 'd', 'agent_sessions:mac', 'Mac') RETURNING id",
        (t,),
    ),
    "workspace_logos": lambda t, k: (
        "INSERT INTO workspace_logos (tenant_id, png, sha256, width, height, set_by_user_id) VALUES "
        "(%s, decode(repeat('00', 40), 'hex'), md5(random()::text) || md5(random()::text), 8, 8, %s) "
        "RETURNING id",
        (t, k["user_id"]),
    ),
    "distillations": lambda t, k: (
        "INSERT INTO distillations (tenant_id, kind, opener) VALUES (%s, 'text', 'Write the notes') RETURNING id",
        (t,),
    ),
    "distill_versions": lambda t, k: (
        "WITH d AS (INSERT INTO distillations (tenant_id, kind, opener) VALUES (%s, 'text', 'R') RETURNING id) "
        "INSERT INTO distill_versions (tenant_id, distillation_id, n, text, made_by) "
        "SELECT %s, d.id, 1, '# S', 'model' FROM d RETURNING id",
        (t, t),
    ),
    "distill_trials": lambda t, k: (
        "WITH d AS (INSERT INTO distillations (tenant_id, kind, opener) VALUES (%s, 'text', 'R') RETURNING id), "
        "v AS (INSERT INTO distill_versions (tenant_id, distillation_id, n, text, made_by) "
        "SELECT %s, d.id, 1, '# S', 'model' FROM d RETURNING id, distillation_id) "
        "INSERT INTO distill_trials (tenant_id, distillation_id, version_id, k) "
        "SELECT %s, v.distillation_id, v.id, 1 FROM v RETURNING id",
        (t, t, t),
    ),
    "distill_ledger": lambda t, k: (
        "WITH d AS (INSERT INTO distillations (tenant_id, kind, opener) VALUES (%s, 'text', 'R') RETURNING id) "
        "INSERT INTO distill_ledger (tenant_id, distillation_id, kind, task_id) "
        "SELECT %s, d.id, 'used', %s FROM d RETURNING id",
        (t, t, k["task_id"]),
    ),
    "policy_versions": lambda t, k: (
        "INSERT INTO policy_versions (tenant_id, scope_kind, scope_ref, project_id, version,"
        " cause) VALUES (%s, 'project', %s::text, %s, 1 + floor(random() * 1e8)::int,"
        " 'rule_added') RETURNING id",
        (t, k["project_id"], k["project_id"]),
    ),
}


def _kit(session) -> dict[str, UUID]:
    with db.tenant_conn(session) as conn:
        inbox = engine.default_inbox_project(conn)
        ms = db.query_one(
            conn,
            "INSERT INTO milestones (tenant_id, project_id, name) VALUES (%s, %s, 'M1') RETURNING id",
            (session.tenant_id, inbox["id"]),
        )
        task = engine.create_task(
            conn, project_id=inbox["id"], milestone_id=ms["id"], title="T", kind="chore"
        )
        run = db.query_one(
            conn,
            "INSERT INTO runs (tenant_id, task_id) VALUES (%s, %s) RETURNING id",
            (session.tenant_id, task["id"]),
        )
        prop = engine.create_proposal(conn, kind="question", title="Q?", task_id=task["id"])
        facet = db.query_one(
            conn,
            "INSERT INTO facets (tenant_id, key, label) VALUES (%s, 'media', 'Media') RETURNING id",
            (session.tenant_id,),
        )
    return {
        "user_id": session.user_id,
        "project_id": inbox["id"],
        "milestone_id": ms["id"],
        "task_id": task["id"],
        "run_id": run["id"],
        "proposal_id": prop["id"],
        "facet_id": facet["id"],
    }


@pytest.fixture
def kits(two_tenants):
    a, b = two_tenants
    return (a, _kit(a)), (b, _kit(b))


def _rls_tables() -> list[str]:
    with db.admin_conn() as conn:
        rows = db.query(
            conn, "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        )
    return [r["tablename"] for r in rows if r["tablename"] not in PLATFORM_TABLES]


# --- Structural meta-tests ----------------------------------------------------


def test_every_business_table_has_forced_rls_and_policy():
    tables = _rls_tables()
    assert "tenants" in tables and "tasks" in tables
    with db.admin_conn() as conn:
        for table in tables:
            rel = db.query_one(
                conn,
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
                (table,),
            )
            assert rel["relrowsecurity"], f"{table}: RLS not enabled"
            assert rel["relforcerowsecurity"], f"{table}: RLS not FORCED"
            pol = db.query_one(
                conn,
                "SELECT pg_get_expr(polqual, polrelid) AS q, pg_get_expr(polwithcheck, polrelid) AS c "
                "FROM pg_policy WHERE polrelid = %s::regclass AND polname = 'tenant_isolation'",
                (table,),
            )
            assert pol, f"{table}: tenant_isolation policy missing (apply_tenant_rls?)"
            col = "id" if table == "tenants" else "tenant_id"
            for expr in (pol["q"], pol["c"]):
                assert (
                    expr.startswith(f"({col} = ")
                    and "NULLIF(current_setting('app.tenant_id'" in expr
                ), f"{table}: policy is not the canonical predicate: {expr}"
            n = db.query(
                conn, "SELECT count(*) AS n FROM pg_policy WHERE polrelid = %s::regclass", (table,)
            )
            assert n[0]["n"] == 1, f"{table}: unexpected extra policies"


def test_every_business_table_has_compound_key():
    with db.admin_conn() as conn:
        for table in _rls_tables():
            if table == "tenants":
                continue
            row = db.query_one(
                conn,
                "SELECT 1 AS ok FROM pg_constraint WHERE conrelid = %s::regclass AND conname = %s",
                (table, f"{table}_tenant_id_id_key"),
            )
            assert row, f"{table}: missing UNIQUE (tenant_id, id)"


def test_foreign_keys_between_business_tables_are_composite():
    with db.admin_conn() as conn:
        fks = db.query(
            conn,
            """
            SELECT c.conname, c.conrelid::regclass::text AS tbl, c.confrelid::regclass::text AS ref,
                   ARRAY(SELECT a.attname::text FROM unnest(c.conkey) k
                         JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k) AS cols
            FROM pg_constraint c
            WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace
            """,
        )
    assert fks
    for fk in fks:
        if fk["ref"] == "tenants":
            assert fk["cols"] == ["tenant_id"], fk
        else:
            assert "tenant_id" in fk["cols"] and len(fk["cols"]) >= 2, (
                f"{fk['tbl']}.{fk['conname']} -> {fk['ref']} is not composite on tenant_id"
            )


def test_row_specs_cover_every_business_table():
    assert set(_rls_tables()) - {"tenants"} == set(ROWS), (
        "add an insert spec to ROWS for every new business table"
    )


def test_platform_tables_have_no_app_user_grants():
    with db.admin_conn() as conn:
        for table in PLATFORM_TABLES - {"alembic_version"}:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                row = db.query_one(
                    conn, "SELECT has_table_privilege('app_user', %s, %s) AS ok", (table, priv)
                )
                assert row["ok"] is False, f"app_user has {priv} on platform table {table}"


@pytest.mark.parametrize("table", ["access_keys", "join_links", "device_asks"])
def test_a_tenant_connection_cannot_touch_keys_or_join_links(two_tenants, table):
    """Platform tables hold every tenant's rows with no RLS, so the tenant
    role must not reach them at all: a key or link of one workspace is never
    readable (or forgeable) from another's connection."""
    a, _ = two_tenants
    for stmt in (
        f"SELECT 1 FROM {table}",
        f"UPDATE {table} SET tenant_id = tenant_id",
        f"DELETE FROM {table}",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with db.tenant_conn(a) as conn:
                db.execute(conn, stmt)


def test_append_only_tables_grant_insert_select_only():
    with db.admin_conn() as conn:
        for table in APPEND_ONLY:
            privs = {
                p: db.query_one(
                    conn, "SELECT has_table_privilege('app_user', %s, %s) AS ok", (table, p)
                )["ok"]
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
            }
            assert privs == {
                "SELECT": True,
                "INSERT": True,
                "UPDATE": False,
                "DELETE": False,
                "TRUNCATE": False,
            }, f"{table}: {privs}"


# --- Behaviour: every business table ------------------------------------------


@pytest.mark.parametrize("table", sorted(ROWS))
def test_tenant_cannot_see_other_tenants_row(kits, table):
    (a, _), (b, b_kit) = kits
    sql, params = ROWS[table](b.tenant_id, b_kit)
    with db.admin_conn() as conn:
        b_id = db.query(conn, sql, params)[0]["id"]
    with db.tenant_conn(a) as conn:
        assert db.query(conn, f"SELECT id FROM {table} WHERE id = %s", (b_id,)) == []
        leaked = db.query(conn, f"SELECT id FROM {table} WHERE tenant_id <> %s", (a.tenant_id,))
        assert leaked == [], f"tenant A sees other tenants' rows in {table}"
    with db.tenant_conn(b) as conn:
        assert db.query(conn, f"SELECT id FROM {table} WHERE id = %s", (b_id,)), (
            f"tenant B can't see its own {table} row"
        )


@pytest.mark.parametrize("table", sorted(ROWS))
def test_tenant_cannot_insert_with_other_tenants_id(kits, table):
    (a, _), (b, b_kit) = kits
    sql, params = ROWS[table](b.tenant_id, b_kit)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant_conn(a) as conn:
            db.query(conn, sql, params)


def test_tenants_table_isolated(two_tenants):
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        rows = db.query(conn, "SELECT id FROM tenants")
        assert [r["id"] for r in rows] == [a.tenant_id]
        assert (
            db.execute(conn, "UPDATE tenants SET name = 'pwned' WHERE id = %s", (b.tenant_id,)) == 0
        )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant_conn(a) as conn:
            db.execute(conn, "INSERT INTO tenants (name, slug) VALUES ('x', 'x')")


def test_tenant_cannot_move_own_row_to_other_tenant(kits):
    (a, a_kit), (b, _) = kits
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant_conn(a) as conn:
            db.execute(
                conn,
                "UPDATE tasks SET tenant_id = %s WHERE id = %s",
                (b.tenant_id, a_kit["task_id"]),
            )


def test_app_user_without_guc_sees_no_rows(kits):
    """Default deny: an app_user connection that never sets app.tenant_id sees
    zero rows on every business table — and, after a GUC was set and reverted
    (current_setting returns ''), still zero rows rather than a cast error.
    Pins the NULLIF in the canonical predicate."""
    (a, _), _ = kits
    tables = _rls_tables()
    with db.tenant_conn(a) as conn:  # set + revert the GUC on this connection
        assert db.query(conn, "SELECT id FROM tasks")
    for _ in range(2):  # whichever pooled connection we get, both states
        with db.pool.connection() as raw:
            with raw.transaction():
                with raw.cursor() as cur:
                    cur.execute("SET LOCAL ROLE app_user")
                    for table in tables:
                        cur.execute(f"SELECT 1 FROM {table}")
                        assert cur.fetchall() == [], f"{table} visible without tenant GUC"


def test_composite_fk_blocks_cross_tenant_reference(kits):
    (a, _), (_, b_kit) = kits
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.tenant_conn(a) as conn:
            db.execute(
                conn,
                "INSERT INTO tasks (tenant_id, project_id, seq, kind, title) VALUES (%s, %s, 1, 'chore', 'x')",
                (a.tenant_id, b_kit["project_id"]),
            )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.tenant_conn(a) as conn:
            db.execute(
                conn,
                "INSERT INTO checkpoints (tenant_id, task_id, kind) VALUES (%s, %s, 'note')",
                (a.tenant_id, b_kit["task_id"]),
            )


@pytest.mark.parametrize("table", sorted(APPEND_ONLY))
@pytest.mark.parametrize("stmt", ["UPDATE {t} SET created_at = now()", "DELETE FROM {t}"])
def test_append_only_tables_reject_update_and_delete(kits, table, stmt):
    (a, a_kit), _ = kits
    sql, params = ROWS[table](a.tenant_id, a_kit)
    with db.tenant_conn(a) as conn:
        db.query(conn, sql, params)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant_conn(a) as conn:
            db.execute(conn, stmt.format(t=table))


# --- Roles --------------------------------------------------------------------


def test_tenant_conn_runs_as_app_user(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT current_user AS u")["u"] == "app_user"


def test_admin_conn_is_bypassrls_not_superuser(two_tenants):
    with db.admin_conn() as conn:
        who = db.query_one(conn, "SELECT current_user AS u")["u"]
        attrs = db.query_one(
            conn, "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (who,)
        )
        assert len(db.query(conn, "SELECT id FROM tenants")) == 2
    assert who == "app_admin"
    assert attrs == {"rolsuper": False, "rolbypassrls": True}


def test_role_reverts_after_tenant_txn(two_tenants):
    """SET LOCAL ROLE must revert so a recycled pooled connection isn't stuck
    as app_user."""
    a, _ = two_tenants
    with db.tenant_conn(a):
        pass
    with db.pool.connection() as raw:
        assert raw.execute("SELECT current_user").fetchone()[0] not in ("app_user", "app_admin")


def test_query_helpers_reject_raw_connections(db_ready):
    with db.pool.connection() as raw:
        with pytest.raises(TypeError):
            db.query(raw, "SELECT 1")
