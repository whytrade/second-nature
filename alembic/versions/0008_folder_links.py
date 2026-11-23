"""linked folders: a folder on another computer kept in step with the workspace

Revision ID: 0008_folder_links
Revises: 0007_when_where
Create Date: 2026-11-25

``folder_links`` — one folder a person linked once from the Files screen. A
small client on the computer that holds the folder (``scripts/link.py``) sends
what is in it; the host asks for what changed and offers accepted results
back. ``token_hash`` is the SHA-256 of the link's token (the token itself is
shown once); it is looked up with ``admin_conn`` before a tenant is known,
like a session token, and set to NULL when the folder is unlinked, so the
token dies with it. ``folder`` is where its files are kept here:
``<project key or inbox>/sources/<folder>/…``. ``device`` is what the client
calls its computer (its text, shown as text).

``folder_link_files`` — what each link has carried: ``in`` = a file of theirs
kept here (its artifact; ``gone_at`` once it left their folder — the stored
file stays), ``out`` = an accepted result written back into their folder.

Both are ordinary business tables: ``tenant_id NOT NULL``, ``UNIQUE
(tenant_id, id)``, composite FKs, forced RLS with the canonical policy.
Additive: nothing existing changes.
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

revision: str = "0008_folder_links"
down_revision: str | Sequence[str] | None = "0007_when_where"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE folder_links (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            name text NOT NULL CHECK (btrim(name) <> '' AND char_length(name) <= 80),
            -- the project its files feed; NULL = the workspace (inbox/sources/<folder>/)
            project_id uuid,
            -- one path segment: no separator, not hidden (the app also strips control characters)
            folder text NOT NULL CHECK (folder ~ '^[^/\\\\.][^/\\\\]{0,79}$'),
            device text NOT NULL DEFAULT '' CHECK (char_length(device) <= 80),
            token_hash text UNIQUE,
            created_by uuid NOT NULL,
            last_seen_at timestamptz,
            -- the last pass that found nothing to bring in, send back or note
            in_step boolean NOT NULL DEFAULT false,
            in_step_at timestamptz,
            files int NOT NULL DEFAULT 0 CHECK (files >= 0),
            bytes bigint NOT NULL DEFAULT 0 CHECK (bytes >= 0),
            results int NOT NULL DEFAULT 0 CHECK (results >= 0),
            unlinked_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CHECK ((unlinked_at IS NULL) = (token_hash IS NOT NULL)),
            FOREIGN KEY (tenant_id, project_id) REFERENCES projects (tenant_id, id)
                ON DELETE SET NULL (project_id),
            FOREIGN KEY (tenant_id, created_by) REFERENCES users (tenant_id, id)
                ON DELETE CASCADE
        )
        """
    )
    apply_tenant_compound_key("folder_links")
    op.execute(
        """
        CREATE TABLE folder_link_files (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            link_id uuid NOT NULL,
            direction text NOT NULL CHECK (direction IN ('in', 'out')),
            -- where it is in their folder: relative, '/'-separated
            path text NOT NULL CHECK (path <> '' AND char_length(path) <= 4000),
            artifact_id uuid NOT NULL,
            sha256 text NOT NULL,
            bytes bigint NOT NULL DEFAULT 0,
            gone_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, link_id, direction, path),
            UNIQUE (tenant_id, link_id, direction, artifact_id),
            FOREIGN KEY (tenant_id, link_id) REFERENCES folder_links (tenant_id, id)
                ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, artifact_id) REFERENCES artifacts (tenant_id, id)
                ON DELETE CASCADE
        )
        """
    )
    apply_tenant_compound_key("folder_link_files")
    op.execute(
        "CREATE INDEX folder_link_files_artifact ON folder_link_files (tenant_id, artifact_id)"
    )
    for table in ("folder_links", "folder_link_files"):
        apply_tenant_rls(table)
        attach_updated_at(table)
        grant_app_user(table)
        op.execute(f"GRANT ALL ON {table} TO app_admin")


def downgrade() -> None:
    for table in ("folder_link_files", "folder_links"):
        revoke_tenant_rls(table)
        op.execute(f"DROP TABLE IF EXISTS {table}")
