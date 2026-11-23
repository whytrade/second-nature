"""desktop app: the tie a download carries, and the name a computer gives itself

Revision ID: 0012_desktop_app
Revises: 0011_device_ask_seen
Create Date: 2026-11-26

``app_ties`` is a PLATFORM table, like ``join_links`` and ``device_asks``: a tie
is looked up by its secret's hash before anyone knows whose it is. No RLS, no
``app_user`` grants; only ``backend/desktop_app.py`` touches it, through
``admin_conn``.

* ``secret_hash`` SHA-256 of the secret the downloaded file's name carries (the
  installer itself is the same signed file for everyone).
* ``tenant_id``/``user_id`` the person who downloaded it: the app signs in as
  that person, in that workspace.
* ``kind``        mac | windows | linux: the build that was downloaded.
* ``address``     where the download was made from: the app's first open from
  that same address (the same computer) may use it without the secret, on the
  local network only.
* ``used_at`` / ``session_hash`` the one sign-in it made (single use).

``auth_sessions`` gains the name the desktop app gives its computer
(``device_name``, ``device_kind``): Settings lists a person's computers by it,
and agent sessions that computer sends are named after it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0012_desktop_app"
down_revision: str | Sequence[str] | None = "0011_device_ask_seen"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE app_ties (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            secret_hash text NOT NULL UNIQUE,
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            user_id uuid NOT NULL,
            kind text NOT NULL CHECK (kind IN ('mac', 'windows', 'linux')),
            address inet,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            session_hash text,
            FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE,
            CHECK ((used_at IS NULL) = (session_hash IS NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX app_ties_waiting ON app_ties (address, expires_at) WHERE used_at IS NULL"
    )
    op.execute("CREATE INDEX app_ties_user ON app_ties (tenant_id, user_id, created_at)")
    op.execute("GRANT ALL ON app_ties TO app_admin")
    op.execute("REVOKE ALL ON app_ties FROM app_user")
    op.execute(
        """
        ALTER TABLE auth_sessions
            ADD COLUMN device_name text CHECK (char_length(device_name) <= 80),
            ADD COLUMN device_kind text CHECK (device_kind IN ('mac', 'windows', 'linux'))
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS device_kind")
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS device_name")
    op.execute("DROP TABLE IF EXISTS app_ties")
