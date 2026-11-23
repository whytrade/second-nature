"""git sources: a repository the host pulls itself, kept in step like a linked folder

Revision ID: 0009_git_sources
Revises: 0008_folder_links
Create Date: 2026-11-26

``folder_links`` gains a ``kind``: ``folder`` (a client on another computer
sends what is in a folder, as before) or ``git`` (the host fetches a
repository by its address and takes the tracked files in by the same path).
A git source has no token: ``token_hash`` stays NULL for it, so the CHECK that
tied a token to a live link now holds for folders only.

* ``address``      what was pasted, as checked by ``git_sources.parse_address``
  (https://, ssh:// or scp-like; never credentials). Set for git, and only git.
* ``head``         the commit last taken in.
* ``next_pull_at`` when it is pulled again. Also the claim: a puller moves it
  forward before it starts, so two never pull one source at once.
* ``failure``      the last pull's trouble in plain words; NULL once one works.
* ``left_out``     tracked files that did not come in (past a limit).

Same table, same RLS, same compound key: nothing new to isolate. Additive for
folders: every existing row is a ``folder`` and keeps its rule.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0009_git_sources"
down_revision: str | Sequence[str] | None = "0008_folder_links"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The unnamed CHECK of 0008 that tied the token to a live link (found by what
# it says; no percent signs, so the driver's parameter style never matters).
_DROP_TOKEN_CHECK = """
    DO $$
    DECLARE c text;
    BEGIN
      FOR c IN SELECT conname FROM pg_constraint
               WHERE conrelid = 'folder_links'::regclass AND contype = 'c'
                 AND strpos(pg_get_constraintdef(oid), 'unlinked_at IS NULL') > 0
                 AND strpos(pg_get_constraintdef(oid), 'token_hash IS NOT NULL') > 0
                 AND strpos(pg_get_constraintdef(oid), 'kind') = 0
      LOOP
        EXECUTE 'ALTER TABLE folder_links DROP CONSTRAINT ' || quote_ident(c);
      END LOOP;
    END $$
"""


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE folder_links
            ADD COLUMN kind text NOT NULL DEFAULT 'folder' CHECK (kind IN ('folder', 'git')),
            ADD COLUMN address text
                CHECK (address IS NULL OR (address <> '' AND char_length(address) <= 500)),
            ADD COLUMN head text CHECK (head IS NULL OR head ~ '^[0-9a-f]{40,64}$'),
            ADD COLUMN next_pull_at timestamptz,
            ADD COLUMN failure text CHECK (failure IS NULL OR char_length(failure) <= 300),
            ADD COLUMN left_out int NOT NULL DEFAULT 0 CHECK (left_out >= 0)
        """
    )
    op.execute(_DROP_TOKEN_CHECK)
    op.execute(
        """
        ALTER TABLE folder_links
            ADD CONSTRAINT folder_links_token_live CHECK (
                CASE kind WHEN 'folder' THEN (unlinked_at IS NULL) = (token_hash IS NOT NULL)
                          ELSE token_hash IS NULL END),
            ADD CONSTRAINT folder_links_git_address CHECK ((kind = 'git') = (address IS NOT NULL))
        """
    )
    op.execute(
        "CREATE INDEX folder_links_due ON folder_links (next_pull_at) "
        "WHERE kind = 'git' AND unlinked_at IS NULL"
    )


def downgrade() -> None:
    # A git source cannot exist before this revision: it ends (files brought in stay).
    op.execute(
        "UPDATE folder_links SET unlinked_at = coalesce(unlinked_at, now()) WHERE kind = 'git'"
    )
    op.execute("DROP INDEX IF EXISTS folder_links_due")
    op.execute(
        """
        ALTER TABLE folder_links
            DROP CONSTRAINT IF EXISTS folder_links_git_address,
            DROP CONSTRAINT IF EXISTS folder_links_token_live
        """
    )
    op.execute(
        """
        ALTER TABLE folder_links
            DROP COLUMN left_out, DROP COLUMN failure, DROP COLUMN next_pull_at,
            DROP COLUMN head, DROP COLUMN address, DROP COLUMN kind,
            ADD CHECK ((unlinked_at IS NULL) = (token_hash IS NOT NULL))
        """
    )
