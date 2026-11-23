"""a task a person marked urgent

Revision ID: 0019_task_urgent
Revises: 0018_app_links_open
Create Date: 2026-11-27

``tasks.urgent``: a person said this one first (the ``tasks.set_urgent`` tool,
audited). Read by the one ordering rule (``backend/engine/order.py``); a model
never sets it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0019_task_urgent"
down_revision: str | Sequence[str] | None = "0018_app_links_open"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS urgent boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS urgent")
