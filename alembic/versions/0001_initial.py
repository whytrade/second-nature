"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-23

Every business table:
  * ``tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE``
  * RLS enabled + FORCED with the canonical policy (``apply_tenant_rls``)
  * ``UNIQUE (tenant_id, id)`` (``apply_tenant_compound_key``) so other tables
    reference it through a composite FK ``(tenant_id, x_id)`` — cross-tenant
    references are structurally impossible, not merely hidden.
  * ``updated_at`` + trigger where the row is mutable.

Platform tables (``auth_sessions``, ``magic_links``) carry no RLS and app_user
has no grants on them: only ``admin_conn`` (role app_admin) touches them.

Append-only tables (``checkpoints``, ``tool_call_log``, ``llm_calls``): app_user
gets INSERT/SELECT only.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from migration_helpers import (
    apply_tenant_compound_key,
    apply_tenant_rls,
    attach_updated_at,
    grant_app_user,
    revoke_tenant_rls,
)

revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _x(sql: str) -> None:
    # exec_driver_sql, not op.execute: op.execute wraps in text(), which would
    # read ':true' inside a JSON default as a bind parameter.
    op.get_bind().exec_driver_sql(sql)


def _in(col: str, *values: str) -> str:
    vals = ", ".join(f"'{v}'" for v in values)
    return f"CHECK ({col} IN ({vals}))"


def _ref(col: str, table: str, *, required: bool = False) -> str:
    """Composite FK. A required parent cascades; an optional one nulls only
    the referencing column (PG15+ column list) — never tenant_id."""
    action = "CASCADE" if required else f"SET NULL ({col})"
    return f"FOREIGN KEY (tenant_id, {col}) REFERENCES {table} (tenant_id, id) ON DELETE {action}"


ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid()"
TENANT = "tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE"
CREATED = "created_at timestamptz NOT NULL DEFAULT now()"
UPDATED = "updated_at timestamptz NOT NULL DEFAULT now()"
# Append-only journals/audit rows order by wall clock, not txn start: several
# rows written in one transaction must still sort in the order they happened.
LOGGED = "created_at timestamptz NOT NULL DEFAULT clock_timestamp()"

SCOPE_KINDS = ("org", "party_class", "party", "work_item")
TASK_STAGES = ("plan", "run", "review", "approve", "done")
DEFAULT_GATE_POLICY = '{"plan": true, "run": false, "review": true, "approve": false}'

# (table, columns/constraints, mutable, append_only). Order matters (FK targets first).
TABLES: list[tuple[str, list[str], bool, bool]] = [
    (
        "users",
        [
            ID,
            TENANT,
            "email text NOT NULL UNIQUE CHECK (email = lower(email) AND email <> '')",
            "name text NOT NULL DEFAULT ''",
            "role text NOT NULL DEFAULT 'member' " + _in("role", "owner", "member"),
            CREATED,
            UPDATED,
        ],
        True,
        False,
    ),
    (
        "secrets",
        [
            ID,
            TENANT,
            "key text NOT NULL CHECK (key <> '')",
            "value text NOT NULL",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, key)",
        ],
        True,
        False,
    ),
    (
        "people",
        [
            ID,
            TENANT,
            "name text NOT NULL",
            "title text",
            "kind text NOT NULL DEFAULT 'human' " + _in("kind", "human", "agent"),
            "email text",
            "user_id uuid",
            CREATED,
            UPDATED,
            _ref("user_id", "users"),
        ],
        True,
        False,
    ),
    (
        "projects",
        [
            ID,
            TENANT,
            "key text NOT NULL CHECK (key ~ '^[A-Z]{2,5}$')",
            "name text NOT NULL",
            "goal text NOT NULL DEFAULT ''",
            "status text NOT NULL DEFAULT 'active' "
            + _in("status", "active", "paused", "done", "archived"),
            "next_seq int NOT NULL DEFAULT 1 CHECK (next_seq >= 1)",
            "is_inbox boolean NOT NULL DEFAULT false",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, key)",
        ],
        True,
        False,
    ),
    (
        "milestones",
        [
            ID,
            TENANT,
            "project_id uuid NOT NULL",
            "name text NOT NULL",
            "position int NOT NULL DEFAULT 0",
            "status text NOT NULL DEFAULT 'open' " + _in("status", "open", "done"),
            CREATED,
            UPDATED,
            _ref("project_id", "projects", required=True),
        ],
        True,
        False,
    ),
    (
        "tasks",
        [
            ID,
            TENANT,
            "project_id uuid NOT NULL",
            "milestone_id uuid",
            "seq int NOT NULL CHECK (seq >= 1)",
            "kind text NOT NULL " + _in("kind", "research", "build", "ops", "chore"),
            "title text NOT NULL",
            "description text NOT NULL DEFAULT ''",
            "status text NOT NULL DEFAULT 'queued' "
            + _in("status", "queued", "running", "waiting", "done", "failed", "cancelled"),
            "stage text NOT NULL DEFAULT 'plan' " + _in("stage", *TASK_STAGES),
            f"gate_policy jsonb NOT NULL DEFAULT '{DEFAULT_GATE_POLICY}'::jsonb",
            "spec jsonb NOT NULL DEFAULT '{}'::jsonb",
            "waiting_on text",
            "assignee_person_id uuid",
            "source text NOT NULL DEFAULT 'manual'",
            "origin_proposal_id uuid",  # FK added after proposals exists
            "tokens_in int NOT NULL DEFAULT 0",
            "tokens_out int NOT NULL DEFAULT 0",
            "cost_micros bigint NOT NULL DEFAULT 0",
            "done_at timestamptz",
            "last_checkpoint_at timestamptz",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, project_id, seq)",
            _ref("project_id", "projects", required=True),
            _ref("milestone_id", "milestones"),
            _ref("assignee_person_id", "people"),
        ],
        True,
        False,
    ),
    (
        "runs",
        [
            ID,
            TENANT,
            "task_id uuid NOT NULL",
            "attempt int NOT NULL DEFAULT 1 CHECK (attempt >= 1)",
            "status text NOT NULL DEFAULT 'queued' "
            + _in("status", "queued", "running", "blocked", "succeeded", "failed", "cancelled"),
            "stage text CHECK (stage IS NULL OR stage IN ("
            + ", ".join(f"'{s}'" for s in TASK_STAGES)
            + "))",
            "started_at timestamptz",
            "finished_at timestamptz",
            "last_checkpoint_at timestamptz",
            "tokens_in int NOT NULL DEFAULT 0",
            "tokens_out int NOT NULL DEFAULT 0",
            "cost_micros bigint NOT NULL DEFAULT 0",
            "error text",
            "claimed_by text",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, task_id, attempt)",
            _ref("task_id", "tasks", required=True),
        ],
        True,
        False,
    ),
    (
        "proposals",
        [
            ID,
            TENANT,
            "project_id uuid",
            "milestone_id uuid",
            "task_id uuid",
            "run_id uuid",
            "kind text NOT NULL "
            + _in(
                "kind", "plan", "change", "scope", "insight", "risk", "blocker", "question", "fact"
            ),
            "title text NOT NULL",
            "body text NOT NULL DEFAULT ''",
            "category text",
            "payload jsonb NOT NULL DEFAULT '{}'::jsonb",
            "final_payload jsonb",
            "delta jsonb",
            "edited boolean",
            "status text NOT NULL DEFAULT 'pending' "
            + _in("status", "pending", "accepted", "rejected", "answered", "superseded"),
            "destination text CHECK (destination IS NULL"
            " OR destination IN ('this_milestone', 'later', 'not_doing')"
            " OR destination ~ '^project:[0-9a-f-]{36}$')",
            "options jsonb",
            "leaning text",
            "votes jsonb NOT NULL DEFAULT '[]'::jsonb",
            "answer text",
            "waiting_on text",
            "source_app text NOT NULL DEFAULT ''",
            "source jsonb",
            "signature text",
            "priors_used jsonb NOT NULL DEFAULT '[]'::jsonb",
            "decided_by_user_id uuid",
            "decided_at timestamptz",
            "decision_note text",
            # Who decided: a person, the reviewer (handed over by a person), or
            # the reviewer under a confirmed prior. NULL while pending.
            "decided_via text CHECK (decided_via IS NULL"
            " OR decided_via IN ('human', 'delegate', 'prior'))",
            # The reviewer's note when it escalated the item back to a person.
            "delegate_note jsonb",
            # A person took a reviewer decision back: never handed over again.
            "reopened_at timestamptz",
            CREATED,
            UPDATED,
            _ref("project_id", "projects"),
            _ref("milestone_id", "milestones"),
            _ref("task_id", "tasks"),
            _ref("run_id", "runs"),
            _ref("decided_by_user_id", "users"),
        ],
        True,
        False,
    ),
    (
        "checkpoints",
        [
            ID,
            TENANT,
            "run_id uuid",
            "task_id uuid",
            "project_id uuid",
            "seq bigserial NOT NULL",
            # Open vocabulary (started|plan_proposed|tool|test|artifact|question|
            # blocked|unblocked|spend|note|review_requested|auto_approved|
            # accepted|rejected|finished|failed|…) — not CHECKed on purpose so
            # the engine can add kinds without a migration.
            "kind text NOT NULL CHECK (kind ~ '^[a-z_]+$')",
            "summary text NOT NULL DEFAULT ''",
            "data jsonb NOT NULL DEFAULT '{}'::jsonb",
            LOGGED,
            # Journal rows belong to their task: deleting the task (rare,
            # admin-only) takes its journal with it.
            "FOREIGN KEY (tenant_id, run_id) REFERENCES runs (tenant_id, id) ON DELETE CASCADE",
            "FOREIGN KEY (tenant_id, task_id) REFERENCES tasks (tenant_id, id) ON DELETE CASCADE",
            "FOREIGN KEY (tenant_id, project_id) REFERENCES projects (tenant_id, id)"
            " ON DELETE CASCADE",
        ],
        False,
        True,
    ),
    (
        "corrections",
        [
            ID,
            TENANT,
            "signature text NOT NULL",
            "facet text NOT NULL",
            "field text NOT NULL",
            "scope_kind text NOT NULL DEFAULT 'org' " + _in("scope_kind", *SCOPE_KINDS),
            "scope_ref text NOT NULL DEFAULT ''",
            "kind text NOT NULL",
            "from_value jsonb",
            "to_value jsonb",
            "support int NOT NULL DEFAULT 1",
            "total int NOT NULL DEFAULT 1",
            "first_seen_at timestamptz NOT NULL DEFAULT now()",
            "last_seen_at timestamptz NOT NULL DEFAULT now()",
            "evidence jsonb NOT NULL DEFAULT '[]'::jsonb",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, signature, scope_kind, scope_ref)",
        ],
        True,
        False,
    ),
    (
        "facets",
        [
            ID,
            TENANT,
            "key text NOT NULL",
            "label text NOT NULL DEFAULT ''",
            "description text NOT NULL DEFAULT ''",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, key)",
        ],
        True,
        False,
    ),
    (
        "facet_fields",
        [
            ID,
            TENANT,
            "facet_id uuid NOT NULL",
            "field text NOT NULL",
            "label text NOT NULL DEFAULT ''",
            "scope_kind text NOT NULL DEFAULT 'org' " + _in("scope_kind", *SCOPE_KINDS),
            "scope_ref text NOT NULL DEFAULT ''",
            "mode text NOT NULL DEFAULT 'soft' " + _in("mode", "hard", "soft"),
            # derived_* is compiler-owned; confirmed_* is human-owned and
            # written only by the confirm door (backend/priors/confirm.py).
            "derived_value jsonb",
            "derived_support int NOT NULL DEFAULT 0",
            "derived_total int NOT NULL DEFAULT 0",
            "derived_evidence jsonb NOT NULL DEFAULT '[]'::jsonb",
            "derived_reason text",
            "compiled_at timestamptz",
            "confirmed_value jsonb",
            "confirmed_by_user_id uuid",
            "confirmed_at timestamptz",
            "trust text NOT NULL DEFAULT 'derived' "
            + _in("trust", "derived", "confirmed", "contested", "stale"),
            "forgotten_at timestamptz",
            "source text NOT NULL DEFAULT 'compiler' "
            + _in("source", "compiler", "onboarding", "manual"),
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, facet_id, field, scope_kind, scope_ref)",
            _ref("facet_id", "facets", required=True),
            _ref("confirmed_by_user_id", "users"),
        ],
        True,
        False,
    ),
    (
        "packs_installed",
        [
            ID,
            TENANT,
            "pack_key text NOT NULL",
            "version text NOT NULL DEFAULT ''",
            "installed_by_user_id uuid",
            "installed_at timestamptz NOT NULL DEFAULT now()",
            CREATED,
            UPDATED,
            "UNIQUE (tenant_id, pack_key)",
            _ref("installed_by_user_id", "users"),
        ],
        True,
        False,
    ),
    (
        "artifacts",
        [
            ID,
            TENANT,
            "project_id uuid",
            "task_id uuid",
            "run_id uuid",
            "kind text NOT NULL " + _in("kind", "file", "finding", "note"),
            "title text NOT NULL DEFAULT ''",
            "path text",
            "content text",
            "mime text",
            "bytes bigint",
            "meta jsonb NOT NULL DEFAULT '{}'::jsonb",
            CREATED,
            UPDATED,
            _ref("project_id", "projects"),
            _ref("task_id", "tasks"),
            _ref("run_id", "runs"),
        ],
        True,
        False,
    ),
    (
        # Audit rows outlive what they mention and may be written from a
        # separate connection while the referenced run/proposal is still
        # uncommitted (validation/error logging), so user_id/run_id/
        # proposal_id are plain uuids, not FKs. They are never joined
        # cross-tenant: reads go through RLS on both sides.
        "tool_call_log",
        [
            ID,
            TENANT,
            "tool text NOT NULL",
            "input jsonb",
            "output jsonb",
            "status text NOT NULL "
            + _in("status", "ok", "validation_error", "tool_error", "timeout", "gate_denied"),
            "error text",
            "duration_ms int NOT NULL DEFAULT 0",
            "user_id uuid",
            "run_id uuid",
            "proposal_id uuid",
            LOGGED,
        ],
        False,
        True,
    ),
    (
        "llm_calls",
        [
            ID,
            TENANT,
            "app text NOT NULL",
            "model text NOT NULL DEFAULT ''",
            "tokens_in int NOT NULL DEFAULT 0",
            "tokens_out int NOT NULL DEFAULT 0",
            "cost_micros bigint NOT NULL DEFAULT 0",
            "run_id uuid",  # plain uuid: same reasoning as tool_call_log
            "duration_ms int NOT NULL DEFAULT 0",
            LOGGED,
        ],
        False,
        True,
    ),
    (
        # The reviewer's own call on a review/approve gate. ``mode`` shadow =
        # predicted before a person decided (``actual``/``agreed`` filled after);
        # delegated = the reviewer decided (``actual`` set only if a person
        # later reopened it). Trust is earned from these rows alone.
        "reviewer_predictions",
        [
            ID,
            TENANT,
            "proposal_id uuid NOT NULL",
            "project_id uuid",
            "task_id uuid",
            "kind text NOT NULL",  # the task kind (research|build|ops|chore)
            "stage text NOT NULL " + _in("stage", "review", "approve"),
            "mode text NOT NULL DEFAULT 'shadow' " + _in("mode", "shadow", "delegated"),
            "predicted text NOT NULL " + _in("predicted", "accept", "reject", "escalate"),
            "pmf jsonb NOT NULL DEFAULT '{}'::jsonb",
            "review_text text NOT NULL DEFAULT ''",
            "reason text NOT NULL DEFAULT ''",
            "evidence jsonb NOT NULL DEFAULT '{}'::jsonb",
            "actual text CHECK (actual IS NULL OR actual IN ('accept', 'reject', 'reopened'))",
            "agreed boolean",
            "actual_note text",
            "decided_at timestamptz",
            CREATED,
            UPDATED,
            _ref("proposal_id", "proposals", required=True),
            _ref("project_id", "projects"),
            _ref("task_id", "tasks"),
        ],
        True,
        False,
    ),
    (
        "channel_messages",
        [
            ID,
            TENANT,
            "channel text NOT NULL",
            "direction text NOT NULL " + _in("direction", "in", "out"),
            "sender text NOT NULL DEFAULT ''",
            "text text NOT NULL DEFAULT ''",
            "proposal_id uuid",
            "task_id uuid",
            "meta jsonb NOT NULL DEFAULT '{}'::jsonb",
            CREATED,
            UPDATED,
            _ref("proposal_id", "proposals"),
            _ref("task_id", "tasks"),
        ],
        True,
        False,
    ),
    (
        # Written policy rules: free text a PERSON typed (tools policy.add_rule /
        # policy.retire_rule; a model never writes here). ``applies_to`` lists
        # task kinds or tool names (empty = everything in the scope). ``require``
        # can only make the system ask more, never less.
        "policy_rules",
        [
            ID,
            TENANT,
            "scope_kind text NOT NULL " + _in("scope_kind", "org", "project"),
            "scope_ref text NOT NULL DEFAULT ''",
            "project_id uuid",
            "text text NOT NULL CHECK (length(text) BETWEEN 3 AND 500)",
            "applies_to text[] NOT NULL DEFAULT '{}'",
            "enforce text NOT NULL DEFAULT 'advise' " + _in("enforce", "advise", "require"),
            "status text NOT NULL DEFAULT 'active' " + _in("status", "active", "retired"),
            "created_by_user_id uuid NOT NULL",
            CREATED,
            "retired_at timestamptz",
            UPDATED,
            "CHECK ((scope_kind = 'org' AND project_id IS NULL AND scope_ref = '')"
            " OR (scope_kind = 'project' AND project_id IS NOT NULL"
            " AND scope_ref = project_id::text))",
            "CHECK ((status = 'retired') = (retired_at IS NOT NULL))",
            _ref("project_id", "projects", required=True),
            _ref("created_by_user_id", "users", required=True),
        ],
        True,
        False,
    ),
    (
        # The effective policy of a scope as a versioned document: one row each
        # time it changed (append-only). ``rules`` = the rendered rule list.
        "policy_versions",
        [
            ID,
            TENANT,
            "scope_kind text NOT NULL " + _in("scope_kind", "org", "project"),
            "scope_ref text NOT NULL DEFAULT ''",
            "project_id uuid",
            "version int NOT NULL CHECK (version >= 1)",
            "rendered text NOT NULL DEFAULT ''",
            "rules jsonb NOT NULL DEFAULT '[]'::jsonb",
            "cause text NOT NULL "
            + _in(
                "cause", "confirm", "forget", "rule_added", "rule_retired", "reviewer_earned",
                "reviewer_demoted", "contested",
            ),
            "cause_ref text",
            LOGGED,
            "UNIQUE (tenant_id, scope_kind, scope_ref, version)",
            "CHECK ((scope_kind = 'org' AND project_id IS NULL AND scope_ref = '')"
            " OR (scope_kind = 'project' AND project_id IS NOT NULL"
            " AND scope_ref = project_id::text))",
            _ref("project_id", "projects", required=True),
        ],
        False,
        True,
    ),
]

INDEXES = [
    "CREATE UNIQUE INDEX projects_one_inbox_per_tenant ON projects (tenant_id) WHERE is_inbox",
    "CREATE INDEX people_tenant_user ON people (tenant_id, user_id)",
    "CREATE INDEX milestones_project ON milestones (tenant_id, project_id, position)",
    "CREATE INDEX tasks_tenant_status ON tasks (tenant_id, status)",
    "CREATE INDEX tasks_tenant_milestone ON tasks (tenant_id, milestone_id)",
    "CREATE INDEX tasks_tenant_done_at ON tasks (tenant_id, done_at)",
    "CREATE INDEX runs_status ON runs (status, created_at)",
    "CREATE INDEX runs_tenant_task ON runs (tenant_id, task_id)",
    "CREATE INDEX proposals_tenant_status ON proposals (tenant_id, status)",
    "CREATE INDEX proposals_tenant_project ON proposals (tenant_id, project_id)",
    "CREATE INDEX proposals_tenant_task ON proposals (tenant_id, task_id)",
    "CREATE INDEX proposals_tenant_signature ON proposals (tenant_id, signature)",
    "CREATE INDEX checkpoints_tenant_task_seq ON checkpoints (tenant_id, task_id, seq)",
    "CREATE INDEX checkpoints_tenant_project_seq ON checkpoints (tenant_id, project_id, seq)",
    "CREATE INDEX checkpoints_tenant_run_seq ON checkpoints (tenant_id, run_id, seq)",
    "CREATE INDEX checkpoints_tenant_created ON checkpoints (tenant_id, created_at)",
    "CREATE INDEX corrections_tenant_facet ON corrections (tenant_id, facet, field)",
    "CREATE INDEX facet_fields_tenant_facet ON facet_fields (tenant_id, facet_id)",
    "CREATE INDEX artifacts_tenant_project ON artifacts (tenant_id, project_id)",
    "CREATE INDEX artifacts_tenant_task ON artifacts (tenant_id, task_id)",
    "CREATE INDEX tool_call_log_tenant_created ON tool_call_log (tenant_id, created_at)",
    "CREATE INDEX tool_call_log_tenant_run ON tool_call_log (tenant_id, run_id)",
    "CREATE INDEX llm_calls_tenant_created ON llm_calls (tenant_id, created_at)",
    "CREATE INDEX llm_calls_tenant_run ON llm_calls (tenant_id, run_id)",
    "CREATE INDEX channel_messages_tenant_created ON channel_messages (tenant_id, created_at)",
    "CREATE INDEX proposals_tenant_decided ON proposals (tenant_id, decided_at)",
    "CREATE INDEX reviewer_predictions_tenant_scope ON reviewer_predictions"
    " (tenant_id, kind, project_id, decided_at)",
    "CREATE INDEX reviewer_predictions_tenant_proposal ON reviewer_predictions"
    " (tenant_id, proposal_id)",
    "CREATE INDEX artifacts_tenant_created ON artifacts (tenant_id, created_at)",
    "CREATE INDEX policy_rules_tenant_scope ON policy_rules (tenant_id, scope_kind, scope_ref)",
    "CREATE INDEX auth_sessions_user ON auth_sessions (user_id)",
    "CREATE INDEX magic_links_email ON magic_links (email)",
]


def upgrade() -> None:
    _x("CREATE EXTENSION IF NOT EXISTS pgcrypto")  # gen_random_uuid on any PG
    _x(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
                CREATE ROLE app_user NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_admin') THEN
                CREATE ROLE app_admin NOLOGIN NOSUPERUSER BYPASSRLS NOINHERIT;
            END IF;
        END
        $$;
        """
    )
    # The connecting role must be able to SET ROLE to both (no-op for a superuser).
    _x("GRANT app_user TO CURRENT_USER")
    _x("GRANT app_admin TO CURRENT_USER")
    _x("GRANT USAGE ON SCHEMA public TO app_user, app_admin")

    _x(
        """
        CREATE FUNCTION set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END
        $$;
        """
    )

    # --- tenants: the RLS key is the row's own id -------------------------
    _x(
        """
        CREATE TABLE tenants (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            name text NOT NULL,
            slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]*$'),
            settings jsonb NOT NULL DEFAULT '{}'::jsonb,
            onboarding jsonb NOT NULL DEFAULT '{}'::jsonb,
            onboarded_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    apply_tenant_rls("tenants", column="id")
    attach_updated_at("tenants")
    # Tenants are minted only by signup/provisioning (admin_conn).
    _x("GRANT SELECT, UPDATE ON tenants TO app_user")

    for table, cols, mutable, append_only in TABLES:
        _x(f"CREATE TABLE {table} (\n    " + ",\n    ".join(cols) + "\n)")
        apply_tenant_compound_key(table)
        apply_tenant_rls(table)
        if mutable:
            attach_updated_at(table)
        grant_app_user(table, append_only=append_only)
        if table == "users":
            _create_platform_tables()
        if table == "proposals":
            _x(
                "ALTER TABLE tasks ADD CONSTRAINT tasks_origin_proposal_fk "
                + _ref("origin_proposal_id", "proposals")
            )

    for stmt in INDEXES:
        _x(stmt)

    _x("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_user")
    _x("GRANT ALL ON ALL TABLES IN SCHEMA public TO app_admin")
    _x("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO app_admin")


def _create_platform_tables() -> None:
    # No RLS, no app_user grants: looked up by token hash via admin_conn only.
    _x(
        """
        CREATE TABLE auth_sessions (
            token_hash text PRIMARY KEY,
            user_id uuid NOT NULL,
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            expires_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    _x(
        """
        CREATE TABLE magic_links (
            token_hash text PRIMARY KEY,
            email text NOT NULL,
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            -- pending signup {name, org_name}: the tenant is minted only when
            -- the link is consumed (the email is proven)
            payload jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    _x("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_origin_proposal_fk")
    for table, _cols, _mutable, _append in reversed(TABLES):
        if table == "users":
            _x("DROP TABLE magic_links")
            _x("DROP TABLE auth_sessions")
        revoke_tenant_rls(table)
        _x(f"DROP TABLE {table}")
    revoke_tenant_rls("tenants")
    _x("DROP TABLE tenants")
    _x("DROP FUNCTION set_updated_at()")
    # Roles are cluster-wide (another database may use them), so they stay;
    # only this database's privileges are removed.
    _x("REVOKE USAGE ON SCHEMA public FROM app_user, app_admin")
