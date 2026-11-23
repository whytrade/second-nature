"""identity colour: a person's own colour and the workspace's

Revision ID: 0013_identity_colour
Revises: 0012_desktop_app
Create Date: 2026-11-27

``users.color`` and ``tenants.color``: one of a small set of swatches
(``backend/tools/identity.py`` ``COLOURS``), shown wherever the person or the
workspace is (their mark). NULL: none chosen; the screen picks one from the
name, as before. Both tables already have RLS and ``app_user`` UPDATE; the only
writers are the audited ``identity.*`` tools (a person their own; the owner the
workspace's).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0013_identity_colour"
down_revision: str | Sequence[str] | None = "0012_desktop_app"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLOURS = ("blue", "teal", "green", "amber", "coral", "violet", "graphite")
CHECK = "color IN (" + ", ".join(f"'{c}'" for c in COLOURS) + ")"


def upgrade() -> None:
    op.execute(f"ALTER TABLE users ADD COLUMN color text CHECK ({CHECK})")
    op.execute(f"ALTER TABLE tenants ADD COLUMN color text CHECK ({CHECK})")


def downgrade() -> None:
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS color")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS color")
