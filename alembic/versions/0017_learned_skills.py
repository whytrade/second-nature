"""learned skills: how a chore was done in a person's own good session, proven by redoing it

Revision ID: 0017_learned_skills
Revises: 0016_workspace_logo
Create Date: 2026-11-27

A person points at one of their own agent sessions where a chore was done
well ("Learn from this"). The worker then, step by step and never on a clock:
writes what done means for that chore (4–10 observable criteria) and a first
skill from the session; has the agent redo the chore from the same opening
request with a frozen copy of the skill, three times; judges each try against
the criteria and the session's result (same / nearly / differs / did not
run, and where it first differed); revises the skill for what was missed and
goes back to the better version when a revision did worse; stops when all
three tries match or after a bounded number of rounds; then waits for the
person, who accepts, sends back with their own words, or drops it. Only an
accepted skill is given to the agents, for matching work.

* ``distillations`` — one per session learned from: the opening request
  verbatim, the session's finished result (kept to compare and to make sure
  no skill copies it), the criteria, where the loop is (``status``, ``wants``
  = the next step the worker should take, NULL = nothing to do), the version
  the person is shown and the one accepted, the person's words for the next
  revision, and a plain reason when it stopped or cannot be tried here.
  ``claimed_by`` / ``claimed_at`` is the worker's claim on a step.
* ``distill_versions`` — each skill version: its structured body and text,
  who made it (``model`` or ``person``), what it was made from and what
  changed, the person's words it answered, and ``worse`` (it did worse than
  the version before it: the next revision starts from the better one).
* ``distill_trials`` — each try of a version (three per version): what came
  out, what it was given and what code checked (``trace``), the verdict, each
  criterion's pass or miss, and the first divergence in plain words.
* ``distill_ledger`` — append-only: every step and every decision, and every
  task a skill was used on (``task_id``).

``proposals.kind`` gains ``skill``: the waiting skill is a proposal, decided
only by a person; accepting it is a tool call (audited).

Every table: ``tenant_id NOT NULL``, ``UNIQUE (tenant_id, id)``, composite
FKs, forced RLS with the canonical policy; ``app_user`` gets only what it
needs (the ledger INSERT/SELECT; nothing here is ever deleted by it).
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

revision: str = "0017_learned_skills"
down_revision: str | Sequence[str] | None = "0016_workspace_logo"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS_OLD = ("plan", "change", "scope", "insight", "risk", "blocker", "question", "fact")
_KINDS_NEW = (*_KINDS_OLD, "skill")


def _kinds(kinds: tuple[str, ...]) -> str:
    return "kind IN (" + ", ".join(f"'{k}'" for k in kinds) + ")"


def upgrade() -> None:
    op.execute("ALTER TABLE proposals DROP CONSTRAINT IF EXISTS proposals_kind_check")
    op.execute(f"ALTER TABLE proposals ADD CONSTRAINT proposals_kind_check CHECK ({_kinds(_KINDS_NEW)})")

    op.execute(
        """
        CREATE TABLE distillations (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            session_id uuid,
            kind text NOT NULL CHECK (kind IN ('text', 'repo')),
            name text NOT NULL DEFAULT '' CHECK (char_length(name) <= 120),
            use_when text NOT NULL DEFAULT '' CHECK (char_length(use_when) <= 300),
            words text[] NOT NULL DEFAULT '{}',
            source jsonb NOT NULL DEFAULT '{}'::jsonb,
            opener text NOT NULL CHECK (char_length(opener) BETWEEN 1 AND 20000),
            reference text NOT NULL DEFAULT '' CHECK (char_length(reference) <= 40000),
            criteria jsonb NOT NULL DEFAULT '[]'::jsonb,
            status text NOT NULL DEFAULT 'working'
                CHECK (status IN ('working', 'waiting', 'accepted', 'dropped', 'cannot', 'stopped')),
            wants text CHECK (wants IS NULL OR wants IN ('write', 'try', 'judge', 'revise')),
            round int NOT NULL DEFAULT 0 CHECK (round >= 0),
            shown_version_id uuid,
            accepted_version_id uuid,
            instruction text CHECK (instruction IS NULL OR char_length(instruction) <= 2000),
            reason text NOT NULL DEFAULT '' CHECK (char_length(reason) <= 400),
            proposal_id uuid,
            claimed_by text,
            claimed_at timestamptz,
            created_by uuid,
            accepted_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, session_id) REFERENCES agent_sessions (tenant_id, id)
                ON DELETE SET NULL (session_id),
            FOREIGN KEY (tenant_id, created_by) REFERENCES users (tenant_id, id)
                ON DELETE SET NULL (created_by),
            FOREIGN KEY (tenant_id, proposal_id) REFERENCES proposals (tenant_id, id)
                ON DELETE SET NULL (proposal_id)
        )
        """
    )
    apply_tenant_compound_key("distillations")
    # one live learning per session: pressing "Learn from this" again finds it
    op.execute(
        "CREATE UNIQUE INDEX distillations_one_per_session ON distillations (tenant_id, session_id)"
        " WHERE session_id IS NOT NULL AND status <> 'dropped'"
    )
    op.execute("CREATE INDEX distillations_wanted ON distillations (wants, claimed_at) WHERE wants IS NOT NULL")
    op.execute(
        "CREATE INDEX distillations_in_use ON distillations (tenant_id) WHERE status = 'accepted'"
    )

    op.execute(
        """
        CREATE TABLE distill_versions (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            distillation_id uuid NOT NULL,
            n int NOT NULL CHECK (n >= 1),
            body jsonb NOT NULL DEFAULT '{}'::jsonb,
            text text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 20000),
            made_by text NOT NULL CHECK (made_by IN ('model', 'person')),
            basis_id uuid,
            change text NOT NULL DEFAULT '' CHECK (char_length(change) <= 600),
            instruction text CHECK (instruction IS NULL OR char_length(instruction) <= 2000),
            worse boolean NOT NULL DEFAULT false,
            created_by uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, distillation_id, n),
            FOREIGN KEY (tenant_id, distillation_id) REFERENCES distillations (tenant_id, id)
                ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, created_by) REFERENCES users (tenant_id, id)
                ON DELETE SET NULL (created_by)
        )
        """
    )
    apply_tenant_compound_key("distill_versions")
    op.execute(
        "ALTER TABLE distill_versions ADD CONSTRAINT distill_versions_basis_fkey"
        " FOREIGN KEY (tenant_id, basis_id) REFERENCES distill_versions (tenant_id, id)"
        " ON DELETE SET NULL (basis_id)"
    )
    for col in ("shown_version_id", "accepted_version_id"):
        op.execute(
            f"ALTER TABLE distillations ADD CONSTRAINT distillations_{col}_fkey"
            f" FOREIGN KEY (tenant_id, {col}) REFERENCES distill_versions (tenant_id, id)"
            f" ON DELETE SET NULL ({col})"
        )

    op.execute(
        """
        CREATE TABLE distill_trials (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            distillation_id uuid NOT NULL,
            version_id uuid NOT NULL,
            k int NOT NULL CHECK (k BETWEEN 1 AND 3),
            output text NOT NULL DEFAULT '' CHECK (char_length(output) <= 40000),
            trace jsonb NOT NULL DEFAULT '{}'::jsonb,
            verdict text CHECK (verdict IS NULL OR verdict IN ('match', 'close', 'miss', 'broken')),
            checks jsonb NOT NULL DEFAULT '[]'::jsonb,
            divergence text NOT NULL DEFAULT '' CHECK (char_length(divergence) <= 600),
            note text NOT NULL DEFAULT '' CHECK (char_length(note) <= 600),
            created_at timestamptz NOT NULL DEFAULT now(),
            judged_at timestamptz,
            UNIQUE (tenant_id, version_id, k),
            FOREIGN KEY (tenant_id, distillation_id) REFERENCES distillations (tenant_id, id)
                ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, version_id) REFERENCES distill_versions (tenant_id, id)
                ON DELETE CASCADE
        )
        """
    )
    apply_tenant_compound_key("distill_trials")

    op.execute(
        """
        CREATE TABLE distill_ledger (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            distillation_id uuid NOT NULL,
            version_id uuid,
            task_id uuid,
            user_id uuid,
            kind text NOT NULL CHECK (kind ~ '^[a-z_]+$'),
            summary text NOT NULL DEFAULT '' CHECK (char_length(summary) <= 400),
            data jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (tenant_id, distillation_id) REFERENCES distillations (tenant_id, id)
                ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, version_id) REFERENCES distill_versions (tenant_id, id)
                ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, task_id) REFERENCES tasks (tenant_id, id) ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id)
                ON DELETE SET NULL (user_id)
        )
        """
    )
    apply_tenant_compound_key("distill_ledger")
    op.execute("CREATE INDEX distill_ledger_by_run ON distill_ledger (tenant_id, distillation_id, created_at)")
    op.execute("CREATE INDEX distill_ledger_by_task ON distill_ledger (tenant_id, task_id) WHERE task_id IS NOT NULL")

    for table in ("distillations", "distill_versions", "distill_trials", "distill_ledger"):
        apply_tenant_rls(table)
        op.execute(f"GRANT ALL ON {table} TO app_admin")
    attach_updated_at("distillations")
    # what the app changes on each, and nothing more: nothing is deleted from a tenant connection
    op.execute("GRANT SELECT, INSERT, UPDATE ON distillations, distill_versions, distill_trials TO app_user")
    grant_app_user("distill_ledger", append_only=True)


def downgrade() -> None:
    for table in ("distill_ledger", "distill_trials"):
        revoke_tenant_rls(table)
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("ALTER TABLE distillations DROP CONSTRAINT IF EXISTS distillations_shown_version_id_fkey")
    op.execute("ALTER TABLE distillations DROP CONSTRAINT IF EXISTS distillations_accepted_version_id_fkey")
    for table in ("distill_versions", "distillations"):
        revoke_tenant_rls(table)
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DELETE FROM proposals WHERE kind = 'skill'")
    op.execute("ALTER TABLE proposals DROP CONSTRAINT IF EXISTS proposals_kind_check")
    op.execute(f"ALTER TABLE proposals ADD CONSTRAINT proposals_kind_check CHECK ({_kinds(_KINDS_OLD)})")
