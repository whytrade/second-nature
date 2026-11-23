"""connect: access keys (an outside agent), join links (a person, a second device)

Revision ID: 0005_connect
Revises: 0004_artifact_provenance
Create Date: 2026-11-24

``access_keys`` and ``join_links`` are PLATFORM tables, like ``auth_sessions``
and ``magic_links``: a bearer of a key or a link is looked up by the hash of
the secret BEFORE any tenant is known, so there is no ``app.tenant_id`` to
filter by yet. They carry no RLS and ``app_user`` has no grants on them: only
``admin_conn`` (``backend/access_keys.py``, ``backend/auth.py``) touches them,
and every statement there is keyed by the secret's hash or by the signed-in
session's own tenant and user. Only a SHA-256 of each secret is stored.
Composite FKs to ``users`` keep a key or link inside its creator's tenant and
remove it with the user.

``tool_call_log`` gains ``access_key_id`` / ``access_key_name``: which named
key made the call (NULL for a person or the worker). Plain values, like
``user_id`` there: audit rows outlive what they mention, so the name is kept
as written at the time. The table's RLS policy and INSERT/SELECT-only grants
cover the new columns.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005_connect"
down_revision: str | Sequence[str] | None = "0004_artifact_provenance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE access_keys (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            key_hash text NOT NULL UNIQUE,
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            created_by uuid NOT NULL,
            name text NOT NULL CHECK (name <> ''),
            scope text NOT NULL CHECK (scope IN ('read', 'read_write')),
            created_at timestamptz NOT NULL DEFAULT now(),
            last_used_at timestamptz,
            revoked_at timestamptz,
            FOREIGN KEY (tenant_id, created_by) REFERENCES users (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX access_keys_owner ON access_keys (tenant_id, created_by)")
    op.execute(
        """
        CREATE TABLE join_links (
            token_hash text PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            -- the role a NEW person joins with; an invite never mints an owner
            role text NOT NULL DEFAULT 'member' CHECK (role = 'member'),
            created_by uuid NOT NULL,
            -- set = a device link: signs this existing user in, creates nobody
            for_user_id uuid,
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, created_by) REFERENCES users (tenant_id, id) ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, for_user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("GRANT ALL ON access_keys, join_links TO app_admin")
    op.execute("REVOKE ALL ON access_keys, join_links FROM app_user")
    op.execute("ALTER TABLE tool_call_log ADD COLUMN IF NOT EXISTS access_key_id uuid")
    op.execute("ALTER TABLE tool_call_log ADD COLUMN IF NOT EXISTS access_key_name text")


def downgrade() -> None:
    op.execute("ALTER TABLE tool_call_log DROP COLUMN IF EXISTS access_key_name")
    op.execute("ALTER TABLE tool_call_log DROP COLUMN IF EXISTS access_key_id")
    op.execute("DROP TABLE IF EXISTS join_links")
    op.execute("DROP TABLE IF EXISTS access_keys")
