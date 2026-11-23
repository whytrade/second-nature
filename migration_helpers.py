"""Reusable Alembic migration primitives.

Single source of truth for security-critical SQL fragments. Every business
table goes through these helpers; copy-pasting the equivalent SQL into a
migration directly defeats the point.

The matching meta-test lives at
``tests/integration/test_rls.py::test_every_business_table_has_forced_rls_and_policy``
and enumerates every table in the schema to assert RLS is on, FORCED, and
carrying the canonical policy. If you add a table without going through
``apply_tenant_rls`` (and it is not an allowlisted platform table), that test
fails — which is the whole point.
"""

from __future__ import annotations

from alembic import op

# The canonical tenant-isolation predicate, expressed once. Used in both the
# USING and WITH CHECK clauses of every business table's policy.
#
# NULLIF(..., '') is load-bearing: when a custom GUC has been once-set with
# SET LOCAL on a connection and has since reverted, current_setting(..., true)
# returns '' (empty string), not NULL. Casting '' to uuid would raise
# invalid_text_representation. NULLIF folds '' back to NULL so the comparison
# evaluates NULL → false (default deny) instead of erroring.
#
# This is pinned by tests/integration/test_rls.py
# ::test_app_user_without_guc_sees_no_rows — do NOT "simplify" this away.
_POLICY_PREDICATE = "{column} = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def apply_tenant_rls(table: str, *, column: str = "tenant_id") -> None:
    """Enable + FORCE RLS and attach the canonical tenant-isolation policy.

    ``column`` defaults to ``tenant_id``; the ``tenants`` table itself
    overrides with ``id`` because the row's identity IS the tenant_id.
    """
    predicate = _POLICY_PREDICATE.format(column=column)
    op.execute(
        f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {table} FORCE  ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {table}
            USING ({predicate})
            WITH CHECK ({predicate});
        """
    )


def revoke_tenant_rls(table: str) -> None:
    """Undo apply_tenant_rls — use in downgrade()."""
    op.execute(
        f"""
        DROP POLICY IF EXISTS tenant_isolation ON {table};
        ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
        ALTER TABLE {table} DISABLE   ROW LEVEL SECURITY;
        """
    )


def apply_tenant_compound_key(table: str) -> None:
    """Add ``UNIQUE (tenant_id, id)`` so other tables can compositely FK via
    ``(tenant_id, <fk_col>) REFERENCES <table>(tenant_id, id)``.

    Why: a single-column FK like ``tasks.project_id -> projects.id`` allows a
    task to reference a project in a different tenant — RLS hides the row
    from queries but the FK check itself bypasses RLS. Composite FKs close
    that gap. Every table that other tables reference needs this constraint.

    DO NOT "simplify" the resulting composite FKs to single-column FKs in
    follow-up migrations. The awkwardness is the point — it's what makes
    cross-tenant reference structurally impossible.
    """
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT {table}_tenant_id_id_key UNIQUE (tenant_id, id);"
    )


def attach_updated_at(table: str) -> None:
    """Attach the standard ``set_updated_at()`` trigger. Skip on append-only
    tables (checkpoints, tool_call_log, llm_calls) — they have no updated_at."""
    op.execute(
        f"""
        CREATE TRIGGER {table}_set_updated_at
            BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION set_updated_at();
        """
    )


def grant_app_user(table: str, *, append_only: bool = False) -> None:
    """Grant the runtime role its table privileges.

    Append-only tables get INSERT/SELECT only, so history can't be rewritten
    from a tenant connection even by a buggy tool."""
    privs = "SELECT, INSERT" if append_only else "SELECT, INSERT, UPDATE, DELETE"
    op.execute(f"GRANT {privs} ON {table} TO app_user;")
