"""device asks: seen — a signed-in screen is showing the ask

Revision ID: 0011_device_ask_seen
Revises: 0010_device_asks
Create Date: 2026-11-26

* ``seen_at``  set the first time a signed-in person's screen nearby is shown
  the ask. The asking device shows it: its searching rings catch.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0011_device_ask_seen"
down_revision: str | Sequence[str] | None = "0010_device_asks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE device_asks ADD COLUMN seen_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE device_asks DROP COLUMN IF EXISTS seen_at")
