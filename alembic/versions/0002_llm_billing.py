"""llm_calls.billing: who pays for a model call

Revision ID: 0002_llm_billing
Revises: 0001_initial
Create Date: 2026-11-23

``api`` = the workspace's API key (cost_micros is real spend); ``plan`` = a
vendor CLI signed in with the operator's own plan (cost_micros is 0). Additive:
existing rows are ``api``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_llm_billing"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE llm_calls ADD COLUMN IF NOT EXISTS billing text NOT NULL DEFAULT 'api'"
        " CONSTRAINT llm_calls_billing_check CHECK (billing IN ('api', 'plan'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE llm_calls DROP COLUMN IF EXISTS billing")
