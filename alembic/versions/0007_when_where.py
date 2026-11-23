"""tasks: when and where; milestones: where; projects: the lens they are looked at through

Revision ID: 0007_when_where
Revises: 0006_linked_tools
Create Date: 2026-11-24

Two optional facts about a piece of work, so the same work can be looked at
another way (by day, by place) when a workspace has them:

``tasks.on_day`` (+ ``from_time`` / ``to_time``, a time range inside that day)
is WHEN it is meant to happen. ``tasks.place`` is WHERE: a short text, an
address or a site name. ``milestones.place`` is where a whole milestone
happens; a task without a place of its own reads its milestone's.

WHO is not new: ``tasks.assignee_person_id`` (0001) already points at
``people``.

``projects.lens`` is the way a project was last looked at (``list`` /
``schedule`` / ``places``); NULL means the list. The workspace's own choice
for Home lives in ``tenants.settings`` (``home_lens``).

Additive. RLS and grants are unchanged: new columns are covered by each
table's policy and grants.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_when_where"
down_revision: str | Sequence[str] | None = "0006_linked_tools"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLACE = "CHECK ({col} IS NULL OR (btrim({col}) <> '' AND char_length({col}) <= 200))"


def upgrade() -> None:
    op.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS on_day date")
    op.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS from_time time")
    op.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS to_time time")
    op.execute(
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS place text "
        "CONSTRAINT tasks_place_check " + _PLACE.format(col="place")
    )
    # a time range belongs to a day, starts before it ends, and has a start
    op.execute(
        "ALTER TABLE tasks ADD CONSTRAINT tasks_when_check CHECK ("
        "(on_day IS NOT NULL OR (from_time IS NULL AND to_time IS NULL)) "
        "AND (to_time IS NULL OR (from_time IS NOT NULL AND to_time > from_time)))"
    )
    op.execute(
        "ALTER TABLE milestones ADD COLUMN IF NOT EXISTS place text "
        "CONSTRAINT milestones_place_check " + _PLACE.format(col="place")
    )
    op.execute(
        "ALTER TABLE projects ADD COLUMN IF NOT EXISTS lens text "
        "CONSTRAINT projects_lens_check CHECK "
        "(lens IS NULL OR lens IN ('list', 'schedule', 'places'))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS tasks_tenant_on_day ON tasks (tenant_id, on_day) "
        "WHERE on_day IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS tasks_tenant_on_day")
    op.execute("ALTER TABLE projects DROP COLUMN IF EXISTS lens")
    op.execute("ALTER TABLE milestones DROP COLUMN IF EXISTS place")
    op.execute("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_when_check")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS place")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS to_time")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS from_time")
    op.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS on_day")
