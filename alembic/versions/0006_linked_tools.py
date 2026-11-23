"""linked tool servers: what a workspace plugs in, and the tools last seen on each

Revision ID: 0006_linked_tools
Revises: 0005_connect
Create Date: 2026-11-24

``linked_servers`` — a tool server a person linked by address (Model Context
Protocol over HTTP). Its bearer key, if any, lives in ``secrets`` (key
``linked_server:<id>``) like the tenant's model key, never in this table.

``linked_tools`` — the tools last listed by a server: what the server SAYS
(name, description, input schema, hints — untrusted text), a ``fingerprint`` of
that, and ``seen_fingerprint``: the version a person last looked at. They
differ when a tool is new or has changed; until a person looks again it asks
every time, whatever was confirmed before. ``gone_at`` marks a tool the server
stopped listing.

Both are ordinary business tables: ``tenant_id NOT NULL``, ``UNIQUE
(tenant_id, id)``, composite FKs, forced RLS with the canonical policy.

``tool_call_log.linked_server_id``: which linked server a call went to (NULL
for a built-in tool). Plain uuid like the other pointers there: audit rows
outlive what they mention.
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

revision: str = "0006_linked_tools"
down_revision: str | Sequence[str] | None = "0005_connect"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE linked_servers (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            name text NOT NULL CHECK (name <> ''),
            -- the namespace of its tools here: <slug>.<tool>
            slug text NOT NULL CHECK (slug ~ '^[a-z][a-z0-9_]{0,23}$'),
            url text NOT NULL,
            status text NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'error')),
            last_error text,
            last_checked_at timestamptz,
            created_by_user_id uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, slug),
            FOREIGN KEY (tenant_id, created_by_user_id) REFERENCES users (tenant_id, id)
                ON DELETE SET NULL (created_by_user_id)
        )
        """
    )
    apply_tenant_compound_key("linked_servers")
    op.execute(
        """
        CREATE TABLE linked_tools (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            server_id uuid NOT NULL,
            -- the name the server uses, and the name it has here (<slug>.<safe name>)
            remote_name text NOT NULL,
            name text NOT NULL,
            description text NOT NULL DEFAULT '',
            input_schema jsonb NOT NULL DEFAULT '{}'::jsonb,
            hints jsonb NOT NULL DEFAULT '{}'::jsonb,
            read_only boolean NOT NULL DEFAULT false,
            fingerprint text NOT NULL,
            seen_fingerprint text,
            first_seen_at timestamptz NOT NULL DEFAULT now(),
            last_seen_at timestamptz NOT NULL DEFAULT now(),
            gone_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, name),
            UNIQUE (tenant_id, server_id, remote_name),
            FOREIGN KEY (tenant_id, server_id) REFERENCES linked_servers (tenant_id, id)
                ON DELETE CASCADE
        )
        """
    )
    apply_tenant_compound_key("linked_tools")
    for table in ("linked_servers", "linked_tools"):
        apply_tenant_rls(table)
        attach_updated_at(table)
        grant_app_user(table)
        op.execute(f"GRANT ALL ON {table} TO app_admin")
    op.execute("ALTER TABLE tool_call_log ADD COLUMN IF NOT EXISTS linked_server_id uuid")


def downgrade() -> None:
    op.execute("ALTER TABLE tool_call_log DROP COLUMN IF EXISTS linked_server_id")
    for table in ("linked_tools", "linked_servers"):
        revoke_tenant_rls(table)
        op.execute(f"DROP TABLE IF EXISTS {table}")
