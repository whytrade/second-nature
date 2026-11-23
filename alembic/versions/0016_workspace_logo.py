"""workspace logo: the image a workspace's mark is made from

Revision ID: 0016_workspace_logo
Revises: 0015_agent_sessions
Create Date: 2026-11-27

``workspace_logos``: at most one per workspace. Only a PNG the screen made
from the owner's image (in a canvas: an uploaded SVG is drawn as a picture
there, never run or put into a page), checked by its bytes on the server
(``backend/workspace_logo.py``): signature, chunks and their checksums, a
bounded size. The screen turns it into the workspace's glass mark. The only
writers are the audited ``identity.set_logo`` / ``identity.remove_logo``
(owner only).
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

revision: str = "0016_workspace_logo"
down_revision: str | Sequence[str] | None = "0015_agent_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_BYTES = 200_000


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE workspace_logos (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            png bytea NOT NULL CHECK (octet_length(png) BETWEEN 33 AND {MAX_BYTES}),
            sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
            width integer NOT NULL CHECK (width BETWEEN 1 AND 512),
            height integer NOT NULL CHECK (height BETWEEN 1 AND 512),
            set_by_user_id uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id),
            FOREIGN KEY (tenant_id, set_by_user_id) REFERENCES users (tenant_id, id)
                ON DELETE SET NULL (set_by_user_id)
        )
        """
    )
    apply_tenant_compound_key("workspace_logos")
    apply_tenant_rls("workspace_logos")
    attach_updated_at("workspace_logos")
    grant_app_user("workspace_logos")
    op.execute("GRANT ALL ON workspace_logos TO app_admin")


def downgrade() -> None:
    revoke_tenant_rls("workspace_logos")
    op.execute("DROP TABLE IF EXISTS workspace_logos")
