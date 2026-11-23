"""proposals: decided_via 'voice' + snoozed_until ("later")

Revision ID: 0003_voice_decisions
Revises: 0002_llm_billing
Create Date: 2026-11-23

A decision a person SPOKE is still a person's decision (``decided_via =
'voice'``: fed to the priors and the reviewer like a click). ``snoozed_until``
hides a pending proposal from NEEDS YOU until that time; it is not a decision.
Additive: existing rows keep their values; the column is NULL (not snoozed).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_voice_decisions"
down_revision: str | Sequence[str] | None = "0002_llm_billing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = "decided_via IS NULL OR decided_via IN ('human', 'delegate', 'prior')"
_NEW = "decided_via IS NULL OR decided_via IN ('human', 'voice', 'delegate', 'prior')"


def upgrade() -> None:
    op.execute("ALTER TABLE proposals DROP CONSTRAINT IF EXISTS proposals_decided_via_check")
    op.execute(f"ALTER TABLE proposals ADD CONSTRAINT proposals_decided_via_check CHECK ({_NEW})")
    op.execute("ALTER TABLE proposals ADD COLUMN IF NOT EXISTS snoozed_until timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE proposals DROP COLUMN IF EXISTS snoozed_until")
    # A voice decision is a person's decision: fold it back into 'human'.
    op.execute("UPDATE proposals SET decided_via = 'human' WHERE decided_via = 'voice'")
    op.execute("ALTER TABLE proposals DROP CONSTRAINT IF EXISTS proposals_decided_via_check")
    op.execute(f"ALTER TABLE proposals ADD CONSTRAINT proposals_decided_via_check CHECK ({_OLD})")
