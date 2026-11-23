"""artifacts: sha256, origin, derived_from (what a stored file is and where it came from)

Revision ID: 0004_artifact_provenance
Revises: 0003_voice_decisions
Create Date: 2026-11-24

``sha256`` is the content fingerprint (hashed while writing). ``origin`` says
how the file got here. ``derived_from`` points a result at the file it was
made from: a composite FK inside the tenant; deleting the source only clears
the pointer. Additive: existing rows keep NULLs until ``storage.adopt`` (the
audited tool) fills them and moves files into the layout — no file is touched
by this revision. RLS and grants on ``artifacts`` are unchanged (new columns
are covered by the table's policy and grants).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_artifact_provenance"
down_revision: str | Sequence[str] | None = "0003_voice_decisions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS sha256 text")
    op.execute(
        "ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS origin text "
        "CONSTRAINT artifacts_origin_check CHECK "
        "(origin IS NULL OR origin IN ('dropped', 'linked', 'produced', 'seeded'))"
    )
    op.execute("ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS derived_from uuid")
    op.execute(
        "ALTER TABLE artifacts ADD CONSTRAINT artifacts_derived_from_fkey "
        "FOREIGN KEY (tenant_id, derived_from) REFERENCES artifacts (tenant_id, id) "
        "ON DELETE SET NULL (derived_from)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS artifacts_tenant_sha256 ON artifacts (tenant_id, sha256)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS artifacts_tenant_derived ON artifacts (tenant_id, derived_from)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS artifacts_tenant_derived")
    op.execute("DROP INDEX IF EXISTS artifacts_tenant_sha256")
    op.execute("ALTER TABLE artifacts DROP CONSTRAINT IF EXISTS artifacts_derived_from_fkey")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS derived_from")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS origin")
    op.execute("ALTER TABLE artifacts DROP COLUMN IF EXISTS sha256")
