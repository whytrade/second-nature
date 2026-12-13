"""/api/files — stored files.

* ``GET /files`` — what is stored (read-only): ``{tree, total_files, total_bytes,
  files, total}``. ``prefix`` narrows to a folder (``NL``, ``NL/results``,
  ``inbox``…); ``group`` narrows the inbox to what was brought in one folder (the
  tree lists the inbox by them); ``sort`` is name / kind / size / date; ``limit`` /
  ``offset`` page.
  Same reads as the ``storage.list`` tool; moving files is done through tools.
* ``POST /files/upload`` — multipart: ``files`` (many) with a parallel
  ``paths`` field per file (its relative path inside a dropped folder; the file
  name when dropped alone), an optional parallel ``modified`` (the file's own
  last-changed time, ms) and an optional ``batch`` to add to. Limits come
  from config (count, MB per file, MB per drop). Each part is staged, then
  ``files.intake`` (audited) files them under ``inbox/<date>/``. Returns
  ``{batch, files:[{artifact_id, relative_path, bytes, kind, mime}], skipped:[…],
  left_out}``.
  What ``intake_ai.ignore`` leaves out by path (hidden, dependency folders,
  build output beside a project file) is skipped, not refused; the browser
  already left out what the folder's ``.gitignore`` files say, and never sends
  more than ``GET /files/limits`` allows (the most relevant first). A zip
  dropped on its own comes in as the files inside it, as if its folder had
  been dropped (``intake_ai.unzip``): the same rules, each file's modified time
  from the zip, the most relevant first up to what is left of the drop's
  limits; ``left_out`` says how many did not fit. A zip that cannot be opened
  safely refuses the drop in plain words naming it.
* ``GET /files/limits`` — ``{files, file_bytes, total_bytes}`` one drop takes.
* ``GET /files/intake`` — the drops so far: ``{batches:[{batch, files, bytes, kinds, created_at}]}``.
* ``POST /files/move {artifact_ids, project_id?}`` — put files (a selection) into a
  project, or back in the Inbox (no ``project_id``), one audited ``storage.move`` each.
* ``GET|POST /files/chat-export`` — a chat export added after setup: the same reader,
  limits and privacy line as on the setup screen (``onboarding.add_chat_export``);
  only the summary is kept; it is read with the rest behind the request, and what
  it yields lands on Home.
* ``POST /files/agent-sessions`` — agent session files a browser found in a dropped
  folder, after setup (``onboarding.add_agent_sessions``): each session kept to be
  read, that computer's summary made again from all of its sessions; ``added``
  says how many were new and how many were already here.
* ``GET /files/agent-sessions`` (by computer, then project), ``…/list?machine&project``
  (a project's sessions, newest first), ``…/{id}`` (one session: who said what).
"""

from __future__ import annotations

import os
import re
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from .. import db, forms, onboarding, tools
from ..auth import current_session
from ..config import settings
from ..intake_ai import ignore, unzip
from ..packs.artifacts import PathRejected
from ..session import Session
from ..tools import files as intake
from ..tools import storage as storage_tools

router = APIRouter(prefix="/files", tags=["files"])

MB = 1024 * 1024
FORM_OVERHEAD = 4 * MB  # multipart boundaries + the paths fields


@router.get("")
def stored_files(
    prefix: str = Query(default="", max_length=1000),
    # none: the API's own order (made before brought, newest first; tools/storage.py)
    sort: Literal["name", "kind", "size", "date"] | None = None,
    descending: bool | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    group: str | None = Query(default=None, max_length=200,
                              description="the inbox's files brought in this folder; '' = brought alone"),
    session: Session = Depends(current_session),
) -> dict:
    with db.tenant_conn(session) as conn:
        try:
            rows, total = storage_tools.listing(
                conn, prefix=prefix, sort=sort, descending=descending, limit=limit, offset=offset,
                group=group,
            )
        except PathRejected as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        out = storage_tools.tree(conn)
    for r in rows:
        r["url"] = f"/api/artifacts/{r['artifact_id']}/download"
    return {**out, "files": rows, "total": total, "offset": offset}


def _modified(raw: str) -> str | None:
    """A browser's ``lastModified`` (ms since 1970) as an ISO time, or None."""
    try:
        ms = int(raw)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


@router.get("/limits")
def limits(session: Session = Depends(current_session)) -> dict:
    """What one drop takes: files, bytes per file, bytes in all."""
    return {"files": settings.upload_max_files, "file_bytes": settings.upload_max_file_mb * MB,
            "total_bytes": settings.upload_max_total_mb * MB}  # fmt: skip


@router.post("/upload")
async def upload(request: Request, session: Session = Depends(current_session)) -> dict:
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    from .onboarding import run_behind  # noqa: PLC0415

    limit = settings.upload_max_total_mb * MB + FORM_OVERHEAD
    over = HTTPException(status_code=413, detail=f"drop is over {settings.upload_max_total_mb} MB")
    if forms.declared(request) > limit:
        raise over
    if not (request.headers.get("content-type") or "").startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="expected multipart/form-data")
    try:
        # the bytes are counted as they come (a chunked body declares no length)
        form = await forms.multipart(
            request, limit, over,
            max_files=settings.upload_max_files, max_fields=3 * settings.upload_max_files + 8,
        )  # fmt: skip
    except MultiPartException as e:  # the form parser's own words name its internals
        raise HTTPException(
            status_code=413, detail=f"more than {settings.upload_max_files} files in one drop"
        ) from e
    try:
        # staging, unzipping and filing are disk and database work: off the event loop
        out, skipped, left_out = await run_in_threadpool(_keep_drop, session, form)
    finally:
        await form.close()
    # committed: what came in is read behind, wherever it was dropped (onboarding.take_uploads)
    await run_in_threadpool(run_behind, session)
    return {**out.model_dump(mode="json"), "skipped": skipped, "left_out": left_out}


def _keep_drop(session: Session, form) -> tuple:
    """Stage each part of a parsed drop and file them (``files.intake``):
    ``(out, skipped, left_out)``."""
    max_total = settings.upload_max_total_mb * MB
    max_file = settings.upload_max_file_mb * MB
    parts = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
    paths = [p for p in form.getlist("paths") if isinstance(p, str)]
    # each file's own last-changed time (ms since 1970, as the browser reads it)
    modified = [m for m in form.getlist("modified") if isinstance(m, str)]
    batch = form.get("batch")
    if not parts:
        raise HTTPException(status_code=422, detail="no files")
    if len(parts) > settings.upload_max_files:
        raise HTTPException(
            status_code=413, detail=f"more than {settings.upload_max_files} files in one drop"
        )
    if batch is not None and not (
        isinstance(batch, str) and re.fullmatch(r"[0-9a-f]{12,32}", batch)
    ):
        raise HTTPException(status_code=422, detail="unknown batch id")
    batch = batch or uuid4().hex[:16]

    rels = []
    for i, part in enumerate(parts):
        raw = paths[i] if i < len(paths) and paths[i] else (part.filename or "")
        try:
            rels.append(intake.clean_relative_path(raw))
        except PathRejected as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
    _, build = ignore.prune(rels)  # build output beside a project file, by path alone
    out_by_path = set(build)
    items, skipped, staged, total, zips, left_out = [], [], [], 0, [], 0
    try:
        for i, part in enumerate(parts):
            rel = rels[i]
            if intake.skipped(rel) or rel in out_by_path:
                skipped.append(rel)
                continue
            if unzip.unpacks(rel):  # its files come in after the rest, in what is left
                zips.append((part, rel))
                continue
            try:
                sid, n = intake.stage(
                    session.tenant_id, part.file, max_bytes=min(max_file, max_total - total)
                )
            except intake.TooLarge:
                if max_total - total < max_file:
                    detail = f"drop is over {settings.upload_max_total_mb} MB"
                else:
                    detail = f"{rel} is over {settings.upload_max_file_mb} MB"
                raise HTTPException(status_code=413, detail=detail) from None
            staged.append(sid)
            total += n
            item = {"staged": sid, "relative_path": rel}
            when = _modified(modified[i] if i < len(modified) else "")
            if when is not None:
                item["modified_at"] = when
            items.append(item)
        if zips:
            left_out = _unpack(session, zips, items, staged, total)
        if not items:
            raise HTTPException(status_code=422, detail="nothing to keep: every file was left out")
        with db.tenant_conn(session) as conn:
            try:
                out = tools.call(
                    "files.intake", {"batch": batch, "items": items}, conn=conn, session=session
                )
            except tools.ToolError as e:
                if isinstance(e.original, (PathRejected, FileNotFoundError)):
                    raise HTTPException(status_code=400, detail=str(e.original)) from None
                raise
    finally:
        intake.discard(session.tenant_id, staged)  # moved ones are already gone
    return out, skipped, left_out


def _unpack(session: Session, zips: list[tuple[UploadFile, str]], items: list[dict],
            staged: list[str], total: int) -> int:  # fmt: skip
    """The files inside each zip dropped on its own, staged into ``items`` as
    if their folder had been dropped: the most relevant first, up to what is
    left of the drop's limits after its other files (``total`` bytes so far).
    Returns how many did not fit."""
    max_total = settings.upload_max_total_mb * MB
    with ExitStack() as opened:
        found: list[tuple[unzip.Zip, unzip.Entry]] = []
        for part, rel in zips:
            if part.file.seek(0, os.SEEK_END) > max_total:
                raise HTTPException(
                    status_code=413, detail=f"drop is over {settings.upload_max_total_mb} MB"
                )
            part.file.seek(0)
            try:
                z = opened.enter_context(
                    unzip.Zip(part.file, rel, max_unpacked=unzip.UNPACKED_DROPS * max_total)
                )
            except unzip.Refused as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
            found += [(z, e) for e in z.entries]
        chosen, left = ignore.choose_drop(
            found,
            files=settings.upload_max_files - len(items),
            file_bytes=settings.upload_max_file_mb * MB,
            total_bytes=max_total - total,
            path=lambda x: x[1].path,
            size=lambda x: x[1].bytes,
            modified=lambda x: x[1].modified.timestamp() if x[1].modified else 0.0,
        )
        for z, entry in chosen:
            try:
                with z.open(entry) as src:
                    sid, _ = intake.stage(session.tenant_id, src, max_bytes=entry.bytes)
            except intake.TooLarge:  # more than the zip said it holds
                raise HTTPException(status_code=422, detail=str(z.damaged())) from None
            except unzip.Refused as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
            staged.append(sid)
            item = {"staged": sid, "relative_path": entry.path}
            if entry.modified is not None:
                item["modified_at"] = entry.modified.isoformat()
            items.append(item)
    return left


@router.get("/intake")
def intake_batches(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        rows = db.query(
            conn,
            """
            SELECT meta->>'batch' AS batch, count(*) AS files, coalesce(sum(bytes), 0) AS bytes,
                   min(created_at) AS created_at
            FROM artifacts
            WHERE kind = 'file' AND meta->>'source' = 'intake'
            GROUP BY 1 ORDER BY min(created_at) DESC LIMIT 50
            """,
        )
        kinds = db.query(
            conn,
            """
            SELECT meta->>'batch' AS batch, coalesce(meta->>'kind', 'other') AS kind, count(*) AS n
            FROM artifacts WHERE kind = 'file' AND meta->>'source' = 'intake'
            GROUP BY 1, 2
            """,
        )
    by: dict[str, dict[str, int]] = {}
    for k in kinds:
        by.setdefault(k["batch"], {})[k["kind"]] = k["n"]
    return {
        "batches": [
            {
                "batch": r["batch"],
                "files": r["files"],
                "bytes": int(r["bytes"]),
                "kinds": by.get(r["batch"], {}),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    }


# --- put files into a project -------------------------------------------------------


class MoveIn(BaseModel):
    artifact_ids: list[UUID] = Field(min_length=1, max_length=500)
    project_id: UUID | None = Field(default=None, description="omit for the Inbox")


@router.post("/move")
def move(body: MoveIn, session: Session = Depends(current_session)) -> dict:
    """Each file into the project (its sources, or its results for a file a
    task made), through the audited ``storage.move``; the bytes move with the
    record and the file keeps its id."""
    with db.tenant_conn(session) as conn:
        key = None
        if body.project_id is not None:
            row = db.query_one(conn, "SELECT key, is_inbox FROM projects WHERE id = %s",
                               (body.project_id,))  # fmt: skip
            if row is None:
                raise HTTPException(status_code=404, detail="no such project")
            key = None if row["is_inbox"] else row["key"]
        moved = 0
        for aid in dict.fromkeys(body.artifact_ids):
            try:
                out = tools.call("storage.move", {"artifact_id": str(aid), "project_key": key},
                                 conn=conn, session=session)  # fmt: skip
            except tools.ToolError as e:
                if isinstance(e.original, LookupError):
                    raise HTTPException(status_code=404, detail="no such file") from None
                if isinstance(e.original, (PathRejected, FileNotFoundError)):
                    raise HTTPException(status_code=400, detail=str(e.original)) from None
                raise
            moved += int(out.moved or out.path == out.from_path)
    return {"moved": moved}


# --- a chat export, after setup ---------------------------------------------------------


@router.get("/chat-export")
def chat_export_state(session: Session = Depends(current_session)) -> dict:
    """``{read: {conversations, from, to} | null, consent}``: what was read, and
    where a summary goes (said before anything is read)."""
    with db.tenant_conn(session) as conn:
        return onboarding.chat_export_state(conn)


@router.post("/chat-export")
async def chat_export(request: Request, session: Session = Depends(current_session)) -> dict:
    """A chat export (multipart ``file``): read in memory, only its summary
    kept, the bytes dropped. Returns the state at once; what it yields is read
    behind (no model work in the request) and lands on Home."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    from ..intake_ai.history import Unrecognised  # noqa: PLC0415
    from .onboarding import export_bytes, run_behind  # noqa: PLC0415

    data = await export_bytes(request)

    def keep() -> None:
        with db.tenant_conn(session) as conn:
            try:
                onboarding.add_chat_export(conn, session, data)
            except Unrecognised as e:
                raise HTTPException(status_code=422, detail=f"Could not read that: {e}.") from None

    def state() -> dict:
        with db.tenant_conn(session) as conn:
            return onboarding.chat_export_state(conn)

    await run_in_threadpool(keep)
    await run_in_threadpool(run_behind, session)
    return await run_in_threadpool(state)


# --- agent sessions from any computer, after setup ---------------------------------------


@router.post("/agent-sessions")
async def agent_sessions(
    request: Request,
    for_: str | None = Query(default=None, alias="for", max_length=120,
                             description="a computer already here (its key): these are its sessions"),
    session: Session = Depends(current_session),
) -> dict:
    """Agent session files from a folder dropped here (JSON ``{files}``, as on the
    setup screen): each session kept to be read, that computer's summary made
    again. Returns ``{read: {conversations, from, to, source, name}, consent,
    where, key, added}`` at once; what they yield is read behind and lands on
    Home. ``for``: brought for a computer already here (its row's own press in a
    browser, which cannot know its computer's name): kept as that computer's."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    from ..intake_ai.history import Unrecognised  # noqa: PLC0415
    from .onboarding import run_behind, session_uploads, sessions_sender  # noqa: PLC0415

    files = await session_uploads(request)
    sender = await run_in_threadpool(sessions_sender, request, session)  # reads the database
    if for_:
        def named_of() -> str | None:
            with db.tenant_conn(session) as conn:
                return onboarding.machine_of_key(conn, for_)

        named = await run_in_threadpool(named_of)
        if named:
            sender["named"] = named

    def keep() -> tuple[str, dict | None]:
        with db.tenant_conn(session) as conn:
            try:
                return onboarding.add_agent_sessions(conn, session, files, **sender)
            except Unrecognised as e:
                raise HTTPException(status_code=422, detail=f"Could not read that: {e}.") from None

    def entry(key: str) -> dict:
        with db.tenant_conn(session) as conn:
            return onboarding.history_entry(conn, key)

    key, added = await run_in_threadpool(keep)
    await run_in_threadpool(run_behind, session)
    return {**await run_in_threadpool(entry, key), "key": key, "added": added}


@router.get("/agent-sessions")
def agent_sessions_kept(session: Session = Depends(current_session)) -> dict:
    """The agent sessions brought, by computer and then project: ``{computers:
    [{key, name, count, stored, projects: [{key, id, name, count, stored, from,
    to, off}]}]}`` (``id``: the piece of work to leave out, null for a place
    that is no project; ``stored``: how many can be read here)."""
    with db.tenant_conn(session) as conn:
        return {"computers": onboarding.sessions_by_computer(conn)}


@router.get("/agent-sessions/list")
def agent_sessions_list(
    machine: str = Query(default="", max_length=120),
    project: str = Query(default="", max_length=200),
    session: Session = Depends(current_session),
) -> dict:
    """One project's sessions from one computer, newest first:
    ``{sessions: [{id, title, opener, started_at, turns}]}``."""
    from .. import agent_sessions as kept  # noqa: PLC0415

    if not machine or not project:
        raise HTTPException(status_code=422, detail="name a computer and a project")
    with db.tenant_conn(session) as conn:
        return {"sessions": kept.listing(conn, machine, project)}


@router.get("/agent-sessions/{session_id}")
def agent_session(session_id: UUID, session: Session = Depends(current_session)) -> dict:
    """One session to read: ``{id, title, machine, project, started_at,
    turns: [{role, text, tools?}], cut}``."""
    from .. import agent_sessions as kept  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        one = kept.one(conn, str(session_id))
    if one is None:
        raise HTTPException(status_code=404, detail="no such session")
    return one
