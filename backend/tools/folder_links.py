"""Linked folders: the two writes a linked folder's client causes.

A person links a folder once (``backend/folder_links.py``); a client on the
computer that holds it (``scripts/link.py``) sends what is in it. What that
changes here goes through these tools, so it is validated and audited like
any other write:

* ``folder_links.receive``   one file of theirs, already staged: kept under
  ``<project key or inbox>/sources/<link folder>/<relative path>`` as an
  ordinary ``file`` artifact (``origin = linked``), so agents' tools,
  previews and a run's sources read it like a dropped file. A changed file
  replaces the stored content of the same artifact: same key, new fingerprint.
* ``folder_links.mark_gone`` files no longer in their folder: marked
  (``meta.gone_at``), never deleted, and never while a run is in progress.

Both act for the link the SESSION came in on (``session.link_id``, set only
from a link's token): there is no link id in their input, so nothing else —
a person, a model, an access key — can call them for a link. Content is
untrusted data, exactly as for uploads: stored, never executed; active types
(html, svg, scripts) are served as plain text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from .. import db, storage
from ..config import settings
from ..intake_ai.profile import kind_of
from ..packs.artifacts import PathRejected, guess_mime, home_folder, store_file, store_for
from ..session import Session
from .files import _ACTIVE, clean_relative_path, modified_meta, skipped
from .registry import GateDenied, tool

# The one folder inside a linked folder that results are written into. The
# client never writes anywhere else and never sends what is in it.
RESULTS_FOLDER = "second-self results"
MB = 1024 * 1024


class LinkLimit(ValueError):
    """A linked folder over its file count or size here."""


def link_path(raw: str) -> str:
    """A path inside a linked folder made safe (``clean_relative_path``), and
    refused when hidden, a dependency folder, or inside the results folder."""
    rel = clean_relative_path(raw)
    if skipped(rel):
        raise PathRejected(f"{rel!r} is hidden or a tool cache; it is left out")
    if rel.split("/", 1)[0].casefold() == RESULTS_FOLDER.casefold():
        raise PathRejected(f"{RESULTS_FOLDER}/ holds what comes back; it is never sent")
    return rel


def run_in_progress(conn) -> bool:
    return db.query_one(conn, "SELECT 1 AS x FROM tasks WHERE status = 'running' LIMIT 1") is not None


def live_link(conn, session: Session, tool_name: str) -> dict[str, Any]:
    """The link this session came in on, locked for the call. Refused for any
    session that did not come in on a live link's token."""
    if session.link_id is None:
        raise GateDenied(tool_name, "only a linked folder's own client uses this")
    row = db.query_one(
        conn,
        "SELECT * FROM folder_links WHERE id = %s AND unlinked_at IS NULL FOR UPDATE",
        (session.link_id,),
    )
    if row is None:
        raise GateDenied(tool_name, "this folder is no longer linked")
    return row


def _mime(rel: str) -> str:
    mime = guess_mime(rel)
    return "text/plain" if mime in _ACTIVE else mime


# --- folder_links.receive ---------------------------------------------------------


class ReceiveIn(BaseModel):
    staged: str = Field(pattern=r"^[0-9a-f]{32}$", description="id returned by staging")
    relative_path: str = Field(min_length=1, max_length=4000)
    modified_at: datetime | None = Field(default=None, description="the file's own mtime")


class ReceiveOut(BaseModel):
    artifact_id: str
    path: str
    relative_path: str
    sha256: str
    bytes: int
    replaced: bool
    link: str


@tool(
    name="folder_links.receive",
    description=(
        "Keep one staged file from a linked folder: new files become file artifacts under "
        "<project or inbox>/sources/<link folder>/; a changed file replaces the stored content "
        "of the same artifact. Only a linked folder's own client can call this."
    ),
    effect="write",
    pack="core",
)
def receive(inp: ReceiveIn, *, conn: db.TenantConn, session: Session) -> ReceiveOut:
    link = live_link(conn, session, "folder_links.receive")
    rel = link_path(inp.relative_path)
    store = store_for(conn)
    staged = f"{storage.STAGING}/{inp.staged}"
    st = store.stat(staged)
    if st is None:
        raise FileNotFoundError(f"nothing staged under {inp.staged}")
    sha = storage.fingerprint(store, staged)
    if st.bytes > settings.upload_max_file_mb * MB:
        raise LinkLimit(f"{rel} is over {settings.upload_max_file_mb} MB")
    existing = db.query_one(
        conn,
        """
        SELECT f.id AS file_id, f.bytes AS kept, a.id, a.path, a.sha256, a.meta
        FROM folder_link_files f JOIN artifacts a ON a.id = f.artifact_id
        WHERE f.link_id = %s AND f.direction = 'in' AND f.path = %s
        """,
        (link["id"], rel),
    )
    held = db.query_one(
        conn,
        "SELECT count(*) AS n, coalesce(sum(bytes), 0) AS bytes FROM folder_link_files "
        "WHERE link_id = %s AND direction = 'in' AND gone_at IS NULL",
        (link["id"],),
    )
    kept = int(existing["kept"]) if existing else 0
    if not existing and held["n"] >= settings.link_max_files:
        raise LinkLimit(f"this folder already has {settings.link_max_files} files here")
    if int(held["bytes"]) - kept + st.bytes > settings.link_max_total_mb * MB:
        raise LinkLimit(f"this folder would be over {settings.link_max_total_mb} MB here")
    meta = {"source": "link", "link_id": str(link["id"]), "link": link["name"],
            "relative_path": rel, "kind": kind_of(rel)}  # fmt: skip
    # the file's own last-changed time (else now: it changed, or it is new)
    when = modified_meta(inp.modified_at) or {"modified_at": datetime.now(UTC).isoformat()}

    if existing:
        # The record first, the bytes last: if they cannot be written, the
        # tool's savepoint rolls the record back.
        changed = sha != existing["sha256"] or not store.exists(existing["path"])
        new_meta = {**(existing["meta"] or {}), **meta, **(when if changed else {})}
        new_meta.pop("gone_at", None)
        db.execute(
            conn,
            "UPDATE artifacts SET sha256 = %s, bytes = %s, mime = %s, meta = %s WHERE id = %s",
            (sha, st.bytes, _mime(rel), db.Jsonb(new_meta), existing["id"]),
        )
        db.execute(
            conn,
            "UPDATE folder_link_files SET sha256 = %s, bytes = %s, gone_at = NULL WHERE id = %s",
            (sha, st.bytes, existing["file_id"]),
        )
        if changed:
            with store.open(staged) as src:
                store.put(existing["path"], src, overwrite=True)
        store.delete(staged)
        return ReceiveOut(
            artifact_id=str(existing["id"]), path=existing["path"], relative_path=rel,
            sha256=sha, bytes=st.bytes, replaced=changed, link=link["name"],
        )  # fmt: skip

    folder, project_id = home_folder(conn, project_id=link["project_id"])
    row = store_file(
        conn,
        name=rel.rsplit("/", 1)[-1],
        origin="linked",
        staged=staged,
        key=f"{folder}/{storage.SOURCES}/{link['folder']}/{rel}",
        project_id=project_id,
        mime=_mime(rel),
        meta={**meta, **when},
    )
    db.execute(
        conn,
        """
        INSERT INTO folder_link_files (tenant_id, link_id, direction, path, artifact_id, sha256, bytes)
        VALUES (%s, %s, 'in', %s, %s, %s, %s)
        ON CONFLICT (tenant_id, link_id, direction, path)
        DO UPDATE SET artifact_id = EXCLUDED.artifact_id, sha256 = EXCLUDED.sha256,
                      bytes = EXCLUDED.bytes, gone_at = NULL
        """,
        (conn.tenant_id, link["id"], rel, row["id"], row["sha256"], row["bytes"]),
    )
    return ReceiveOut(
        artifact_id=str(row["id"]), path=row["path"], relative_path=rel, sha256=row["sha256"],
        bytes=row["bytes"], replaced=False, link=link["name"],
    )  # fmt: skip


# --- folder_links.mark_gone -------------------------------------------------------


class GoneIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=10_000)


class GoneOut(BaseModel):
    gone: list[str]
    held: int = 0
    link: str = ""


@tool(
    name="folder_links.mark_gone",
    description=(
        "Mark files that left a linked folder as gone. The stored files stay; nothing is "
        "deleted, and nothing is marked while a run is in progress. Only a linked folder's "
        "own client can call this."
    ),
    effect="write",
    pack="core",
)
def mark_gone(inp: GoneIn, *, conn: db.TenantConn, session: Session) -> GoneOut:
    link = live_link(conn, session, "folder_links.mark_gone")
    if run_in_progress(conn):
        return GoneOut(gone=[], held=len(inp.paths), link=link["name"])
    rows = db.query(
        conn,
        """
        UPDATE folder_link_files SET gone_at = now()
        WHERE link_id = %s AND direction = 'in' AND gone_at IS NULL AND path = ANY(%s)
        RETURNING path, artifact_id
        """,
        (link["id"], list(inp.paths)),
    )
    if rows:
        db.execute(
            conn,
            "UPDATE artifacts SET meta = meta || jsonb_build_object('gone_at', now()) "
            "WHERE id = ANY(%s)",
            ([r["artifact_id"] for r in rows],),
        )
    return GoneOut(gone=sorted(r["path"] for r in rows), link=link["name"])
