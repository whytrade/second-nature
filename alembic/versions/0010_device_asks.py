"""device asks: a device on the local network asks to come in; a signed-in person accepts

Revision ID: 0010_device_asks
Revises: 0009_git_sources
Create Date: 2026-11-26

``device_asks`` is a PLATFORM table, like ``join_links``: an ask is made
before anyone knows whose it is, so it has no tenant until a person answers.
No RLS, no ``app_user`` grants; only ``backend/device_asks.py`` touches it,
through ``admin_conn``.

* ``secret_hash`` SHA-256 of the secret in the asking browser's own cookie.
  Only that browser can take the sign-in an accept makes.
* ``mark``        which pairing mark both screens draw (hue, hue, shape).
* ``kind``        phone | tablet | computer, from the asking browser.
* ``address``     who asked: refused outside the local network, counted for
  the limits, held off for a while after a turn-away.
* ``answer``      NULL while asking; accepted | turned_away | undone.
  ``tenant_id``/``user_id`` name who answered (both or neither); an accepted
  device signs in as that person, in that person's workspace.
* ``taken_at`` / ``session_hash``  the one sign-in an accept made (single
  use), kept so Undo can sign that device back out.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0010_device_asks"
down_revision: str | Sequence[str] | None = "0009_git_sources"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE device_asks (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            secret_hash text NOT NULL UNIQUE,
            mark smallint NOT NULL CHECK (mark BETWEEN 0 AND 215),
            kind text NOT NULL CHECK (kind IN ('phone', 'tablet', 'computer')),
            address inet NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            answer text CHECK (answer IN ('accepted', 'turned_away', 'undone')),
            answered_at timestamptz,
            tenant_id uuid REFERENCES tenants (id) ON DELETE CASCADE,
            user_id uuid,
            taken_at timestamptz,
            session_hash text,
            FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE,
            CHECK ((answer IS NULL) = (answered_at IS NULL)),
            CHECK ((answer IS NULL) = (user_id IS NULL)),
            CHECK ((tenant_id IS NULL) = (user_id IS NULL)),
            CHECK ((taken_at IS NULL) = (session_hash IS NULL)),
            CHECK (taken_at IS NULL OR answer IN ('accepted', 'undone'))
        )
        """
    )
    # What signed-in screens poll for: the few asks still waiting.
    op.execute("CREATE INDEX device_asks_waiting ON device_asks (expires_at) WHERE answer IS NULL")
    op.execute("CREATE INDEX device_asks_address ON device_asks (address, created_at)")
    op.execute("GRANT ALL ON device_asks TO app_admin")
    op.execute("REVOKE ALL ON device_asks FROM app_user")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS device_asks")
