"""Linked folders: a folder on another computer, linked once, kept in step.

The host keeps the workspace; the files a person works on live on their own
computer. A person links a folder once from the Files screen: the host mints
a token (shown once; only its SHA-256 is kept) and two lines to run on that
computer — fetch the client (``scripts/link.py``, served at
``/api/folder-links/client.py``) and start it. From then on the client sends
what is in the folder every few seconds and the host answers:

* ``upload``   files it does not have, or whose content changed: each comes
  in through ``folder_links.receive`` (an ordinary file artifact; a changed
  file replaces the stored content, same key, new fingerprint). What the
  folder leaves out (``intake_ai.ignore``: hidden, dependency and build
  folders, its ``.gitignore`` files) the client never sends; the host checks
  again by path. Past the folder's file limit the most relevant come in
  (text first, newest first) and ``left_out`` says how many did not — the
  folder is never refused whole;
* ``download`` results a person accepted in review (the task's review gate
  was accepted — for a step of a plan, the plan's outcome, at its last step,
  after the file was made), for the client to write into ``second-self results/`` in
  that folder — the person's own accepted work coming back to them, not a
  send or publish. In a git work tree the client keeps that folder (and
  itself) out of git through the repository's local exclude file, never its
  ``.gitignore``; its own state lives in its own place on that computer,
  not in the folder;
* ``removed``  files that left their folder, marked gone through
  ``folder_links.mark_gone`` (kept here; never while a run is in progress).

The token acts as the person who linked the folder, in that workspace only,
and opens nothing but the three link calls (manifest, file, result): it is
not a session and no other endpoint accepts it. The tenant comes from the
token, never from a parameter. Unlink kills it; files already brought in stay.

A repository is the same kind of thing with the host doing the fetching
(``kind = 'git'``, ``backend/git_sources.py``): no token, no client; the
host's clone comes in through ``take_in``, by the same rules and tools.

``folder_links`` is a tenant table (RLS). The token's hash is looked up with
``admin_conn`` before a tenant is known (an auth lookup, like a session
token); everything after that runs on the link's own ``tenant_conn``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import stat
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from . import db, storage, tools
from .config import settings
from .intake_ai import ignore
from .packs.artifacts import PathRejected
from .session import Role, Session
from .tools.folder_links import RESULTS_FOLDER, LinkLimit, link_path, run_in_progress

__all__ = ["RESULTS_FOLDER", "PathRejected"]

TOKEN_PREFIX = "snf_"
MAX_LINKS = 20  # live linked folders per workspace
AWAY_SECONDS = 120  # not seen for longer than this: "Not seen since …"
OFFER_CAP = 100  # results offered in one answer
ACK_CAP = 1000  # deliveries acknowledged in one manifest
MANIFEST_MAX_BYTES = 8 * 1024 * 1024
MB = 1024 * 1024
# Calls one link may make per minute (the client polls every few seconds).
RATE = {"manifest": 120, "file": 3000}

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_UNSAFE = re.compile(r'[/\\:*?"<>|]+')


class Gone(Exception):
    """The link was unlinked (or never existed) while the call was made."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def segment(text: str, *, fallback: str = "Folder") -> str:
    """One plain, safe path segment from a name: no separators or control
    characters, not hidden, at most 60 characters."""
    s = _UNSAFE.sub(" ", _CTRL.sub("", text or ""))
    s = re.sub(r"\s+", " ", s).strip().lstrip(".").strip()
    return s[:60].rstrip() or fallback


def clean_device(text: str) -> str:
    return re.sub(r"\s+", " ", _CTRL.sub("", text or "")).strip()[:80]


# --- rate -------------------------------------------------------------------------

_hits: dict[tuple[UUID, str], deque[float]] = {}
_hits_lock = threading.Lock()
# How many files each link's last pass left out (past the folder's limit). Kept
# in this process: the client tells it again every few seconds.
_left_out: dict[UUID, int] = {}


def allow(link_id: UUID | None, kind: str) -> bool:
    """At most ``RATE[kind]`` calls per minute per link (in this process)."""
    if link_id is None:
        return False
    now = time.monotonic()
    with _hits_lock:
        q = _hits.setdefault((link_id, kind), deque())
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= RATE[kind]:
            return False
        q.append(now)
        return True


# --- a person, signed in ------------------------------------------------------------

_LIST = """
    SELECT l.*, p.name AS project_name,
           CASE WHEN l.kind = 'git' THEN
                    CASE WHEN l.failure IS NOT NULL THEN 'failed'
                         WHEN l.in_step THEN 'in_step'
                         ELSE 'catching_up' END
                WHEN l.last_seen_at IS NULL THEN 'new'
                WHEN l.last_seen_at < now() - make_interval(secs => %s) THEN 'away'
                WHEN l.in_step THEN 'in_step'
                ELSE 'catching_up' END AS state
    FROM folder_links l LEFT JOIN projects p ON p.id = l.project_id
    WHERE l.unlinked_at IS NULL
"""


def _public(row: dict[str, Any], session: Session) -> dict[str, Any]:
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {
        "id": str(row["id"]),
        "name": row["name"],
        # folder: a client on another computer sends it; git: the host pulls it
        "kind": row["kind"],
        "address": row["address"],
        "failure": row["failure"],
        "project_id": str(row["project_id"]) if row["project_id"] else None,
        "project_name": row.get("project_name"),
        "device": row["device"],
        "state": row.get("state") or "new",
        "last_seen_at": iso(row["last_seen_at"]),
        "in_step_at": iso(row["in_step_at"]),
        "files": row["files"],
        "bytes": int(row["bytes"]),
        "results": row["results"],
        "left_out": row["left_out"] if row["kind"] == "git" else _left_out.get(row["id"], 0),
        "created_at": iso(row["created_at"]),
        "can_unlink": session.role == Role.OWNER or row["created_by"] == session.user_id,
    }


def _person(session: Session) -> None:
    if session.user_id is None or session.is_agent or session.link_id is not None:
        raise PermissionError("only a signed-in person links a folder")


def list_for(session: Session) -> list[dict[str, Any]]:
    """Every live linked folder of the workspace (everyone sees what is linked)."""
    _person(session)
    with db.tenant_conn(session) as conn:
        rows = db.query(conn, _LIST + " ORDER BY l.created_at, l.id", (AWAY_SECONDS,))
    return [_public(r, session) for r in rows]


def create(
    session: Session, *, name: str = "", project_id: UUID | None = None, address: Any = None
) -> tuple[dict[str, Any], str | None]:
    """Link a folder, or (``address``: a checked ``git_sources.Address``) add
    a repository the host pulls itself. Returns ``(public row, token)``; a
    folder's token exists only in this return value, a repository has none.
    Only the owner adds a repository: it makes this host run a fetch."""
    _person(session)
    if address is not None:
        if session.role != Role.OWNER:
            raise PermissionError("only the workspace owner can add a repository")
        name = address.name
    name = re.sub(r"\s+", " ", _CTRL.sub("", name or "")).strip()[:80]
    if not name:
        raise ValueError("a linked folder needs a name")
    token = None if address is not None else TOKEN_PREFIX + secrets.token_urlsafe(32)
    with db.tenant_conn(session) as conn:
        if address is not None and db.query_one(
            conn,
            "SELECT 1 AS x FROM folder_links WHERE kind = 'git' AND unlinked_at IS NULL "
            "AND address = %s AND project_id IS NOT DISTINCT FROM %s",
            (address.url, project_id),
        ):
            raise ValueError("Already added")
        if project_id is not None and not db.query_one(
            conn, "SELECT 1 AS x FROM projects WHERE id = %s", (project_id,)
        ):
            raise LookupError("no such project")
        live = db.query_one(
            conn, "SELECT count(*) AS n FROM folder_links WHERE unlinked_at IS NULL"
        )["n"]
        if live >= MAX_LINKS:
            raise ValueError(f"at most {MAX_LINKS} linked folders; unlink one first")
        # Its own folder here, never shared with another link (live or not).
        taken = {r["folder"].casefold() for r in db.query(conn, "SELECT folder FROM folder_links")}
        base = segment(name)
        folder, n = base, 2
        while folder.casefold() in taken:
            folder, n = f"{base} {n}", n + 1
        row = db.query_one(
            conn,
            """
            INSERT INTO folder_links (tenant_id, name, project_id, folder, token_hash, created_by,
                                      kind, address, next_pull_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) RETURNING id
            """,
            (session.tenant_id, name, project_id, folder, _hash(token) if token else None,
             session.user_id, "git" if address is not None else "folder",
             address.url if address is not None else None, address is not None),
        )  # fmt: skip
        full = db.query_one(conn, _LIST + " AND l.id = %s", (AWAY_SECONDS, row["id"]))
    return _public(full, session), token


def unlink(session: Session, link_id: UUID) -> bool:
    """End a link: its token stops working at once; a repository is pulled no
    more and its clone here is removed. Files already brought in stay. The
    person who linked it or the owner may do this."""
    _person(session)
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn,
            """
            UPDATE folder_links SET unlinked_at = now(), token_hash = NULL, in_step = false,
                                    next_pull_at = NULL
            WHERE id = %s AND unlinked_at IS NULL AND (created_by = %s OR %s)
            RETURNING kind
            """,
            (link_id, session.user_id, session.role == Role.OWNER),
        )
    if row is None:
        return False
    if row["kind"] == "git":
        from . import git_sources  # noqa: PLC0415 — it builds on this module

        git_sources.forget(session.tenant_id, link_id)
    return True


# --- the link's token ----------------------------------------------------------------


def resolve(token: str) -> Session | None:
    """The session a link's token acts as (the person who linked it, in that
    workspace, carrying the link), or None for an unknown or dead token."""
    if not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        return None
    digest = _hash(token)
    with db.admin_conn() as conn:  # auth lookup: no tenant is known yet
        row = db.query_one(
            conn,
            """
            SELECT l.id, l.name, l.token_hash, u.id AS user_id, u.tenant_id, u.role,
                   u.name AS user_name, u.email
            FROM folder_links l JOIN users u ON u.id = l.created_by AND u.tenant_id = l.tenant_id
            WHERE l.token_hash = %s AND l.unlinked_at IS NULL
            """,
            (digest,),
        )
    if row is None or not hmac.compare_digest(row["token_hash"], digest):
        return None
    return Session(
        tenant_id=row["tenant_id"],
        user_id=row["user_id"],
        role=Role(row["role"]),
        name=row["user_name"],
        email=row["email"],
        link_id=row["id"],
        link_name=row["name"],
    )


class Entry(BaseModel):
    path: str = Field(min_length=1, max_length=4000)
    # empty = present but not hashed (over the size cap, or unreadable)
    sha256: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")
    bytes: int = Field(ge=0)
    # the file's own modified time, seconds since 1970 (what "newest" means)
    modified: float | None = Field(default=None, ge=0)


class Delivered(BaseModel):
    artifact_id: UUID
    path: str = Field(min_length=1, max_length=4000)


class ManifestIn(BaseModel):
    device: str = Field(default="", max_length=400)
    files: list[Entry] = Field(default_factory=list)
    delivered: list[Delivered] = Field(default_factory=list, max_length=ACK_CAP)
    # files the client itself left out, past the limit the host told it
    left_out: int = Field(default=0, ge=0)


# What a link holds here, recounted after each pass (three link-id parameters).
_COUNTS = """
    files = (SELECT count(*) FROM folder_link_files
             WHERE link_id = %s AND direction = 'in' AND gone_at IS NULL),
    bytes = (SELECT coalesce(sum(bytes), 0) FROM folder_link_files
             WHERE link_id = %s AND direction = 'in' AND gone_at IS NULL),
    results = (SELECT count(*) FROM folder_link_files
               WHERE link_id = %s AND direction = 'out')
"""


def _locked_link(conn, session: Session) -> dict[str, Any]:
    row = db.query_one(
        conn,
        "SELECT * FROM folder_links WHERE id = %s AND unlinked_at IS NULL FOR UPDATE",
        (session.link_id,),
    )
    if row is None:
        raise Gone()
    return row


_OFFERS = """
    SELECT a.id, a.path, a.sha256, a.bytes, p.name AS project_name
    FROM artifacts a LEFT JOIN projects p ON p.id = a.project_id
    WHERE a.kind = 'file' AND a.origin = 'produced' AND a.path IS NOT NULL
      AND a.sha256 IS NOT NULL
      AND (%(project)s::uuid IS NULL OR a.project_id = %(project)s::uuid)
      AND (%(one)s::uuid IS NULL OR a.id = %(one)s::uuid)
      AND (EXISTS (
          SELECT 1 FROM proposals r
          WHERE r.task_id = a.task_id AND r.status = 'accepted'
            AND (r.category = 'review_gate' OR r.signature LIKE 'gate:review:%%')
            AND (r.run_id IS NULL OR a.run_id IS NULL OR r.run_id = a.run_id))
        -- a step of a plan: the person accepted the plan's outcome after it was made
        OR EXISTS (
          SELECT 1 FROM tasks st
          JOIN tasks lt ON lt.tenant_id = st.tenant_id AND lt.source = 'plan'
            AND lt.origin_proposal_id = st.origin_proposal_id AND lt.seq > st.seq
          JOIN proposals r ON r.task_id = lt.id AND r.status = 'accepted'
            AND (r.category = 'review_gate' OR r.signature LIKE 'gate:review:%%')
          WHERE st.id = a.task_id AND st.source = 'plan' AND r.decided_at > a.created_at))
      AND (%(again)s OR NOT EXISTS (
          SELECT 1 FROM folder_link_files f
          WHERE f.link_id = %(link)s AND f.direction = 'out' AND f.artifact_id = a.id))
    ORDER BY a.created_at, a.id
    LIMIT %(limit)s
"""


def _offers(conn, link: dict, *, one: UUID | None = None, again: bool = False,
            limit: int = OFFER_CAP) -> list[dict[str, Any]]:  # fmt: skip
    """Accepted results this link may carry back: produced files whose task's
    review gate a person (or a reviewer a person handed it to) accepted, for
    that run, in the link's project (any project for a workspace link)."""
    params = {"project": link["project_id"], "one": one, "again": again, "link": link["id"],
              "limit": limit}  # fmt: skip
    return db.query(conn, _OFFERS, params)


def result_path(link: dict, row: dict) -> str:
    """Where a result goes in their folder: ``second-self results/<name>``,
    under the project's name for a workspace link."""
    name = row["path"].rsplit("/", 1)[-1]
    if link["project_id"] is not None:
        return f"{RESULTS_FOLDER}/{name}"
    return f"{RESULTS_FOLDER}/{segment(row.get('project_name') or '', fallback='Inbox')}/{name}"


def _ack(conn, link: dict, delivered: list[Delivered]) -> int:
    """Record results the client wrote (and where). Only offered results, and
    only paths inside the results folder, are recorded."""
    n = 0
    for d in delivered:
        try:
            rel = clean_path(d.path, results=True)
        except PathRejected:
            continue
        hit = _offers(conn, link, one=d.artifact_id, again=True, limit=1)
        if not hit:
            continue
        n += db.execute(
            conn,
            """
            INSERT INTO folder_link_files (tenant_id, link_id, direction, path, artifact_id,
                                           sha256, bytes)
            VALUES (%s, %s, 'out', %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """,
            (conn.tenant_id, link["id"], rel, hit[0]["id"], hit[0]["sha256"], hit[0]["bytes"] or 0),
        )
    return n


def clean_path(raw: str, *, results: bool = False) -> str:
    """A path in their folder made safe. ``results``: it must be inside the
    results folder (where the client writes); else it must be outside it."""
    if not results:
        return link_path(raw)
    from .tools.files import clean_relative_path  # noqa: PLC0415

    rel = clean_relative_path(raw)
    head, _, rest = rel.partition("/")
    if head.casefold() != RESULTS_FOLDER.casefold() or not rest:
        raise PathRejected(f"{rel!r} is not in {RESULTS_FOLDER}/")
    return f"{RESULTS_FOLDER}/{rest}"


def manifest(session: Session, inp: ManifestIn) -> dict[str, Any]:
    """One pass: what is in their folder → what to send, what to fetch, what
    was noted as removed, and how many files were left out past the folder's
    limit. Raises ``Gone`` (link ended)."""
    max_file = settings.upload_max_file_mb * MB
    seen: dict[str, Entry] = {}
    skipped: list[str] = []
    for e in inp.files:
        try:
            rel = link_path(e.path)
        except PathRejected:
            skipped.append(e.path[:300])
            continue
        if rel not in seen:
            seen[rel] = e
    _, build = ignore.prune(list(seen))  # build output beside a project file, by path alone
    for rel in build:
        skipped.append(rel[:300])
        del seen[rel]
    present = set(seen)  # still in their folder, whether it comes in or not
    left_out = inp.left_out
    if len(seen) > settings.link_max_files:
        kept, more = ignore.most_relevant(list(seen.items()), settings.link_max_files,
                                          path=lambda kv: kv[0], modified=lambda kv: kv[1].modified)  # fmt: skip
        seen, left_out = dict(kept), left_out + more
    too_large = [rel for rel, e in sorted(seen.items()) if e.bytes > max_file]

    with db.tenant_conn(session) as conn:
        link = _locked_link(conn, session)
        _ack(conn, link, inp.delivered)
        current = {
            r["path"]: r
            for r in db.query(
                conn,
                "SELECT path, sha256, gone_at FROM folder_link_files "
                "WHERE link_id = %s AND direction = 'in'",
                (link["id"],),
            )
        }
        upload: list[str] = []
        left_files, left_bytes = settings.upload_max_files, settings.upload_max_total_mb * MB
        more = False
        big = set(too_large)
        # the most relevant first: one pass takes what it can, the rest the next
        for rel, e in sorted(seen.items(), key=lambda kv: ignore.relevance(kv[0], kv[1].modified)):
            if rel in big or not e.sha256:
                continue
            cur = current.get(rel)
            if cur is not None and cur["sha256"] == e.sha256 and cur["gone_at"] is None:
                continue
            if len(upload) >= left_files or e.bytes > left_bytes:
                more = True
                continue
            upload.append(e.path)  # as the client named it; it is cleaned again on arrival
            left_bytes -= e.bytes
        missing = sorted(p for p, r in current.items() if r["gone_at"] is None and p not in present)
        removed: list[str] = []
        held = 0
        if missing and run_in_progress(conn):
            held = len(missing)  # never mid-run: noted on a later pass
        elif missing:
            out = tools.call("folder_links.mark_gone", {"paths": missing}, conn=conn,
                             session=session)  # fmt: skip
            removed, held = out.gone, out.held
        offers = _offers(conn, link)
        in_step = not (upload or offers or held or more)
        db.execute(
            conn,
            f"""
            UPDATE folder_links SET
                last_seen_at = now(), device = %s, in_step = %s,
                in_step_at = CASE WHEN %s THEN now() ELSE in_step_at END, {_COUNTS}
            WHERE id = %s
            """,
            (clean_device(inp.device), in_step, in_step, link["id"], link["id"], link["id"],
             link["id"]),
        )  # fmt: skip
    _left_out[link["id"]] = left_out
    return {
        "upload": upload,
        "download": [
            {"artifact_id": str(o["id"]), "path": result_path(link, o), "sha256": o["sha256"],
             "bytes": int(o["bytes"] or 0)}  # fmt: skip
            for o in offers
        ],
        "removed": removed,
        "skipped": skipped[:100],
        "too_large": too_large[:100],
        "in_step": in_step,
        "left_out": left_out,
        "results_folder": RESULTS_FOLDER,
        "limits": {"max_file_bytes": max_file, "max_files": settings.link_max_files},
    }


def receive(session: Session, staged: str, rel: str, modified: datetime | None = None) -> dict[str, Any]:
    """Keep one uploaded file (already staged) for this link; ``modified``: the
    file's own mtime as its computer says."""
    args: dict[str, Any] = {"staged": staged, "relative_path": rel}
    if modified is not None:
        args["modified_at"] = modified.isoformat()
    with db.tenant_conn(session) as conn:
        _locked_link(conn, session)
        out = tools.call("folder_links.receive", args, conn=conn, session=session)
    return out.model_dump(mode="json")


def result_row(session: Session, artifact_id: UUID) -> dict[str, Any] | None:
    """An accepted result this link may fetch (``path`` is its storage key)."""
    with db.tenant_conn(session) as conn:
        link = db.query_one(
            conn,
            "SELECT * FROM folder_links WHERE id = %s AND unlinked_at IS NULL",
            (session.link_id,),
        )
        if link is None:
            raise Gone()
        hit = _offers(conn, link, one=artifact_id, again=True, limit=1)
        if not hit:
            return None
        return db.query_one(conn, "SELECT * FROM artifacts WHERE id = %s", (artifact_id,))


# --- a folder on this computer (a repository's clone) ---------------------------------

TAKE_BATCH = 200  # files kept per transaction, so a long first pull shows as it lands


def take_in(session: Session, root: Path, *, modified: datetime | None = None) -> dict[str, Any]:
    """Bring a folder on THIS computer in for the link the session came in on
    (a git source's clone), by the path a client's files take: what the
    folder leaves out stays out (``intake_ai.ignore``; links and anything but
    a regular file are never read), past the folder's limit the most relevant
    come in and the rest is counted, each new or changed file goes through
    the audited ``folder_links.receive`` (``modified``: its time there), and
    files no longer there are marked gone by ``folder_links.mark_gone``
    (never mid-run). Raises ``Gone`` when the link ended."""
    from .tools.files import discard  # noqa: PLC0415

    max_file = settings.upload_max_file_mb * MB
    seen: dict[str, tuple[Path, int]] = {}
    for rel, full in ignore.walk(str(root)):
        try:
            st = os.lstat(full)
            rel = link_path(rel)
        except (OSError, PathRejected):
            continue
        if stat.S_ISREG(st.st_mode) and rel not in seen:
            seen[rel] = (Path(full), st.st_size)
    for rel in ignore.prune(list(seen))[1]:
        del seen[rel]
    present = set(seen)  # still there, whether it comes in or not
    left_out = 0
    if len(seen) > settings.link_max_files:
        kept, left_out = ignore.most_relevant(list(seen.items()), settings.link_max_files,
                                              path=lambda kv: kv[0], modified=lambda kv: None)  # fmt: skip
        seen = dict(kept)
    with db.tenant_conn(session) as conn:
        _locked_link(conn, session)
        current = {r["path"]: r for r in db.query(
            conn, "SELECT path, sha256, gone_at FROM folder_link_files "
                  "WHERE link_id = %s AND direction = 'in'", (session.link_id,))}  # fmt: skip
    todo: list[tuple[str, Path]] = []
    for rel, (path, n) in sorted(seen.items(), key=lambda kv: ignore.relevance(kv[0], None)):
        if n > max_file:
            left_out += 1
            continue
        try:
            sha = storage.sha256_file(path)
        except OSError:
            continue
        cur = current.get(rel)
        if cur is None or cur["sha256"] != sha or cur["gone_at"] is not None:
            todo.append((rel, path))
    store = storage.get_store(session.tenant_id)
    args_when = {"modified_at": modified.isoformat()} if modified is not None else {}
    taken = 0
    for i in range(0, len(todo), TAKE_BATCH):
        staged: list[str] = []
        try:
            with db.tenant_conn(session) as conn:
                _locked_link(conn, session)
                for rel, path in todo[i : i + TAKE_BATCH]:
                    sid = uuid4().hex
                    try:
                        with open(path, "rb") as fh:
                            store.put(f"{storage.STAGING}/{sid}", fh)
                    except OSError:
                        continue
                    staged.append(sid)
                    try:
                        tools.call("folder_links.receive",
                                   {"staged": sid, "relative_path": rel, **args_when},
                                   conn=conn, session=session)  # fmt: skip
                        taken += 1
                    except tools.ToolError as e:
                        if not isinstance(e.original, (LinkLimit, PathRejected, FileNotFoundError)):
                            raise
                        left_out += 1  # past this folder's limit here
        finally:
            discard(session.tenant_id, staged)  # kept ones are already gone
    with db.tenant_conn(session) as conn:
        link = _locked_link(conn, session)
        missing = sorted(
            r["path"] for r in db.query(
                conn, "SELECT path FROM folder_link_files WHERE link_id = %s AND direction = 'in' "
                      "AND gone_at IS NULL", (link["id"],))
            if r["path"] not in present
        )  # fmt: skip
        removed: list[str] = []
        held = 0
        if missing and run_in_progress(conn):
            held = len(missing)  # never mid-run: noted on a later pull
        elif missing:
            out = tools.call("folder_links.mark_gone", {"paths": missing}, conn=conn,
                             session=session)  # fmt: skip
            removed, held = out.gone, out.held
        in_step = not held
        db.execute(
            conn,
            f"""
            UPDATE folder_links SET last_seen_at = now(), in_step = %s, left_out = %s,
                in_step_at = CASE WHEN %s THEN now() ELSE in_step_at END, {_COUNTS}
            WHERE id = %s
            """,
            (in_step, left_out, in_step, link["id"], link["id"], link["id"], link["id"]),
        )
    return {"taken": taken, "removed": removed, "held": held, "left_out": left_out,
            "in_step": in_step}  # fmt: skip
