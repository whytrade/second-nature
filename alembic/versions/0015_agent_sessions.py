"""agent sessions, kept to be read

Revision ID: 0015_agent_sessions
Revises: 0014_app_links
Create Date: 2026-11-27

``agent_sessions``: each agent session a person brought, from any computer,
kept so they can read it again: who said what in the part that was sent (a
browser sends each session file's opening part), with anything that looks
like a sign-in or a key masked before it is kept.

* ``ident``       the session's own id where it records one, else a
  fingerprint of its opening lines: the same session brought again (a second
  batch, a second computer) is one row. ``digest`` is what was sent: the same
  again adds nothing; a session that grew since replaces its turns.
* ``machine_key`` / ``machine`` the computer it came from
  (``intake_ai.history.key_of``: ``agent_sessions:<computer>``).
* ``project_key`` / ``project`` the project it ran in, as that computer's
  summary groups its sessions (``history.group``); ``~…`` keys are places that
  are no project.
* ``record``      the reader's record of it (title, day, opening request, tool
  names, working directory, repository address): each computer's summary on
  ``tenants.onboarding`` is made again from all of that computer's records,
  so a second batch adds to the first instead of replacing it.
* ``turns``       ``[{role: user|assistant, text, tools?}]``.

Nothing here is sent to a model: the summary is. Written only by
``backend/onboarding.py`` on a person's own drop (as the summary is).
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

revision: str = "0015_agent_sessions"
down_revision: str | Sequence[str] | None = "0014_app_links"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE agent_sessions (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            ident text NOT NULL CHECK (char_length(ident) BETWEEN 1 AND 200),
            digest text NOT NULL CHECK (char_length(digest) <= 80),
            machine_key text NOT NULL CHECK (char_length(machine_key) BETWEEN 1 AND 120),
            machine text NOT NULL CHECK (char_length(machine) <= 80),
            project_key text NOT NULL DEFAULT '~none' CHECK (char_length(project_key) <= 200),
            project text NOT NULL DEFAULT '' CHECK (char_length(project) <= 200),
            title text NOT NULL DEFAULT '' CHECK (char_length(title) <= 200),
            opener text NOT NULL DEFAULT '' CHECK (char_length(opener) <= 400),
            started_at timestamptz,
            turn_count int NOT NULL DEFAULT 0 CHECK (turn_count >= 0),
            cut boolean NOT NULL DEFAULT false,
            turns jsonb NOT NULL DEFAULT '[]'::jsonb,
            record jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, ident)
        )
        """
    )
    apply_tenant_compound_key("agent_sessions")
    op.execute(
        "CREATE INDEX agent_sessions_by_project"
        " ON agent_sessions (tenant_id, machine_key, project_key, started_at DESC)"
    )
    apply_tenant_rls("agent_sessions")
    attach_updated_at("agent_sessions")
    grant_app_user("agent_sessions")
    op.execute("GRANT ALL ON agent_sessions TO app_admin")


def downgrade() -> None:
    revoke_tenant_rls("agent_sessions")
    op.execute("DROP TABLE IF EXISTS agent_sessions")
