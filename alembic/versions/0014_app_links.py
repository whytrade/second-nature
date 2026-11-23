"""app links: a link that brings the desktop app to another computer

Revision ID: 0014_app_links
Revises: 0013_identity_colour
Create Date: 2026-11-27

``app_links`` — a link a signed-in person makes in "Another device" and opens
on the other computer (``/get#<code>``). Pressing Download there asks the
person; once they accept, that browser downloads the app tied to them
(``app_ties``). ``backend/app_links.py`` says how and why.

* ``code_hash``  SHA-256 of the link's code (the code itself is shown once).
* ``user_id``    who made it: only they see and answer its ask, and the app
  signs in as them.
* the ask: ``ask_hash`` (SHA-256 of a secret only the asking browser holds, in
  its cookie), ``kind`` of download asked for, ``mark`` both screens draw,
  ``address`` it asked from, ``asks`` made through this link so far.
* ``answer`` accepted | turned_away | undone; ``downloaded_at`` the first time
  the tied file went out; ``tie_hash`` the tie (``app_ties.secret_hash``) the
  last download made, ended when another download or an undo replaces it.

An ordinary business table: ``tenant_id NOT NULL``, ``UNIQUE (tenant_id, id)``,
a composite FK, forced RLS with the canonical policy. A code's or an ask's hash
is looked up with ``admin_conn`` only to find whose it is (an auth lookup);
every write goes through that person's tenant connection.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from migration_helpers import (
    apply_tenant_compound_key,
    apply_tenant_rls,
    grant_app_user,
    revoke_tenant_rls,
)

revision: str = "0014_app_links"
down_revision: str | Sequence[str] | None = "0013_identity_colour"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE app_links (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            user_id uuid NOT NULL,
            code_hash text NOT NULL UNIQUE,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            ask_hash text UNIQUE,
            kind text CHECK (kind IN ('mac', 'windows', 'linux')),
            mark int CHECK (mark BETWEEN 0 AND 215),
            address inet,
            asks int NOT NULL DEFAULT 0 CHECK (asks >= 0),
            asked_at timestamptz,
            ask_expires_at timestamptz,
            seen_at timestamptz,
            answer text CHECK (answer IN ('accepted', 'turned_away', 'undone')),
            answered_at timestamptz,
            downloaded_at timestamptz,
            tie_hash text,
            FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE,
            CHECK ((ask_hash IS NULL) = (asked_at IS NULL)),
            CHECK (ask_hash IS NULL OR (kind IS NOT NULL AND mark IS NOT NULL
                                        AND address IS NOT NULL AND ask_expires_at IS NOT NULL)),
            CHECK ((answer IS NULL) = (answered_at IS NULL)),
            CHECK (answer IS NULL OR ask_hash IS NOT NULL),
            CHECK (downloaded_at IS NULL OR answer IS NOT NULL)
        )
        """
    )
    apply_tenant_compound_key("app_links")
    op.execute("CREATE INDEX app_links_user ON app_links (tenant_id, user_id, created_at)")
    apply_tenant_rls("app_links")
    grant_app_user("app_links")
    op.execute("GRANT ALL ON app_links TO app_admin")


def downgrade() -> None:
    revoke_tenant_rls("app_links")
    op.execute("DROP TABLE IF EXISTS app_links")
