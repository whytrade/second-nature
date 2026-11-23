"""app links open by themselves: no ask, no accept; a link for someone else

Revision ID: 0018_app_links_open
Revises: 0017_learned_skills
Create Date: 2026-11-27

A link from "Another device" is now enough on its own: the first computer to
complete it gets the app tied (or its browser signed in), and the maker sees
it afterwards as a fact they can undo (Remove). ``backend/app_links.py`` says
how and why.

* the ask columns go (``ask_hash`` ``mark`` ``asks`` ``asked_at``
  ``ask_expires_at`` ``seen_at`` ``answer`` ``answered_at``), and ``kind``
  becomes ``got``.
* ``for_whom``   me (the maker's own other device) | someone (a new member).
* ``used_at``    the one time it was used; ``got`` what it gave: an app (mac |
  windows | linux) or a browser sign-in (phone | tablet | computer).
* ``taker_hash`` SHA-256 of a secret only the browser that used it holds (its
  cookie): that browser may download again for a short while.
* ``session_hash`` the browser sign-in it made; ``joined_user_id`` the member a
  link for someone made (composite FK, SET NULL when that user goes).
* ``told_at`` the maker's screen has said it; ``removed_at`` the maker removed it.

Links live minutes, so the few rows there are go (none can be in use).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0018_app_links_open"
down_revision: str | Sequence[str] | None = "0017_learned_skills"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM app_links")
    op.execute(
        """
        ALTER TABLE app_links
            DROP COLUMN ask_hash, DROP COLUMN mark, DROP COLUMN asks, DROP COLUMN asked_at,
            DROP COLUMN ask_expires_at, DROP COLUMN seen_at, DROP COLUMN answer,
            DROP COLUMN answered_at, DROP COLUMN kind,
            ADD COLUMN for_whom text NOT NULL DEFAULT 'me' CHECK (for_whom IN ('me', 'someone')),
            ADD COLUMN used_at timestamptz,
            ADD COLUMN got text CHECK (got IN ('mac', 'windows', 'linux', 'phone', 'tablet', 'computer')),
            ADD COLUMN taker_hash text UNIQUE,
            ADD COLUMN session_hash text,
            ADD COLUMN joined_user_id uuid,
            ADD COLUMN told_at timestamptz,
            ADD COLUMN removed_at timestamptz,
            ADD FOREIGN KEY (tenant_id, joined_user_id) REFERENCES users (tenant_id, id)
                ON DELETE SET NULL (joined_user_id),
            ADD CHECK ((used_at IS NULL) = (got IS NULL)),
            ADD CHECK (downloaded_at IS NULL OR used_at IS NOT NULL),
            ADD CHECK (removed_at IS NULL OR used_at IS NOT NULL)
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM app_links")
    op.execute(
        """
        ALTER TABLE app_links
            DROP COLUMN for_whom, DROP COLUMN used_at, DROP COLUMN got, DROP COLUMN taker_hash,
            DROP COLUMN session_hash, DROP COLUMN joined_user_id, DROP COLUMN told_at,
            DROP COLUMN removed_at,
            ADD COLUMN ask_hash text UNIQUE,
            ADD COLUMN kind text CHECK (kind IN ('mac', 'windows', 'linux')),
            ADD COLUMN mark int CHECK (mark BETWEEN 0 AND 215),
            ADD COLUMN asks int NOT NULL DEFAULT 0 CHECK (asks >= 0),
            ADD COLUMN asked_at timestamptz,
            ADD COLUMN ask_expires_at timestamptz,
            ADD COLUMN seen_at timestamptz,
            ADD COLUMN answer text CHECK (answer IN ('accepted', 'turned_away', 'undone')),
            ADD COLUMN answered_at timestamptz
        """
    )
