"""Shared helpers for pack tools that write files and ``artifacts`` rows.

File artifacts store ``path`` as a storage KEY relative to the tenant's file
area, e.g. ``NL/results/sample-720p.mp4`` (layout: ``backend/storage.py``).
Reads and writes go through the tenant's ``Store`` (``store_for``); a key that
climbs out of that area is refused. ``store_file`` is the one way a tool files
bytes and records them: it picks the key, hashes while writing, and fills
``sha256`` / ``origin`` / ``derived_from``.
"""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from .. import db, storage
from ..config import settings
from ..storage import PathRejected, Store

__all__ = ["PathRejected"]


def store_for(conn_or_session) -> Store:
    """The store of the tenant this connection / session belongs to."""
    return storage.get_store(conn_or_session.tenant_id)


def tenant_dir(tenant_id: UUID | str, *, create: bool = True) -> Path:
    path = Path(settings.data_dir).resolve() / str(tenant_id)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_tenant_path(tenant_id: UUID | str, raw: str) -> Path:
    """Local-disk only (tests, the simulation): new code uses the ``Store``.
    Resolve ``raw`` (relative to the tenant area, or absolute inside it)
    and refuse traversal / anything outside ``DATA_DIR/<tenant_id>/``."""
    if not raw or "\x00" in raw:
        raise PathRejected("empty or invalid path")
    base = tenant_dir(tenant_id)
    candidate = Path(raw)
    target = (candidate if candidate.is_absolute() else base / candidate).resolve()
    if target != base and not target.is_relative_to(base):
        raise PathRejected(f"path {raw!r} is outside this workspace's files")
    return target


def relative_to_tenant(tenant_id: UUID | str, path: Path) -> str:
    return str(path.resolve().relative_to(tenant_dir(tenant_id)))


def guess_mime(name: str, default: str = "application/octet-stream") -> str:
    return mimetypes.guess_type(name)[0] or default


def human_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{round(n / 1024)} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def _task_project(conn, task_id) -> Any:
    if task_id is None:
        return None
    row = db.query_one(conn, "SELECT project_id FROM tasks WHERE id = %s", (task_id,))
    return row["project_id"] if row else None


def insert_artifact(
    conn,
    *,
    kind: str,
    title: str,
    path: str | None = None,
    content: str | None = None,
    mime: str | None = None,
    nbytes: int | None = None,
    meta: dict | None = None,
    project_id=None,
    task_id=None,
    run_id=None,
    sha256: str | None = None,
    origin: str | None = None,
    derived_from=None,
) -> dict:
    if project_id is None:
        project_id = _task_project(conn, task_id)
    return db.query_one(
        conn,
        """
        INSERT INTO artifacts
            (tenant_id, project_id, task_id, run_id, kind, title, path, content, mime, bytes,
             meta, sha256, origin, derived_from)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            conn.tenant_id,
            project_id,
            task_id,
            run_id,
            kind,
            title,
            path,
            content,
            mime,
            nbytes,
            db.Jsonb(meta or {}),
            sha256,
            origin,
            derived_from,
        ),
    )


def home_folder(conn, *, project_id=None, task_id=None) -> tuple[str, Any]:
    """``(folder, project_id)`` a file belongs under: the project's key, or
    ``inbox`` for the Inbox project and for no project at all. The project is
    the given one, else the task's."""
    if project_id is None:
        project_id = _task_project(conn, task_id)
    if project_id is None:
        return storage.INBOX, None
    row = db.query_one(conn, "SELECT key, is_inbox FROM projects WHERE id = %s", (project_id,))
    if row is None:
        raise LookupError("project not found")
    return storage.project_folder(row["key"], is_inbox=row["is_inbox"]), project_id


def artifact_at(conn, key: str) -> Any:
    """The id of the file artifact stored at ``key`` (None when there is none)."""
    row = db.query_one(
        conn,
        "SELECT id FROM artifacts WHERE kind = 'file' AND path = %s ORDER BY created_at LIMIT 1",
        (key,),
    )
    return row["id"] if row else None


def store_file(
    conn,
    *,
    name: str,
    origin: str,
    src=None,
    path: Path | None = None,
    staged: str | None = None,
    relative_path: str | None = None,
    project_id=None,
    task_id=None,
    run_id=None,
    derived_from=None,
    mime: str | None = None,
    title: str | None = None,
    meta: dict | None = None,
    key: str | None = None,
) -> dict:
    """File bytes into the layout and record them as a ``file`` artifact.

    Bytes come from a stream (``src``), a local scratch file (``path``) or a
    key already in the store (``staged``, moved). A produced file lands in
    ``<project>/results/<name>``; anything else in ``<project>/sources/<relative
    path>`` (``inbox/<date>/…`` without a project), unless the caller names the
    exact ``key`` (a linked folder keeps one stable place). A taken name gets
    ``-2``, ``-3``… If the record cannot be written the bytes are removed again.

    A dropped file whose exact bytes are already recorded at that place (the
    same key, or a numbered copy of it) is the same file arriving again: the
    existing row is returned (its ``meta`` updated with this arrival's) and no
    second copy is kept. Produced files and a caller's exact ``key`` are never
    folded this way: a run's output is its own, a linked folder its own place.
    """
    from ..intake_ai.profile import kind_of  # noqa: PLC0415

    store = store_for(conn)
    folder, project_id = home_folder(conn, project_id=project_id, task_id=task_id)
    same_ok = origin == "dropped" and key is None
    if key is not None:
        key = storage.clean_key(key)
    elif origin == "produced":
        key = storage.result_key(folder, name)
    else:
        key = storage.source_key(folder, relative_path or name)
    if staged is not None:
        sha = storage.fingerprint(store, staged)
        here = _already_here(conn, store, key, sha, relative_path=relative_path) if same_ok else None
        if here is not None:
            row = _arrived_again(conn, here, meta)
            store.delete(staged)
            return row
        for _ in range(50):
            key = storage.free_key(store, key)
            try:
                store.move(staged, key)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError(key)
        st = store.stat(key)
        assert st is not None
        nbytes = st.bytes
    else:
        st = storage.place(store, key, src=src, path=path)
        here = (_already_here(conn, store, key, st.sha256, skip=st.key, relative_path=relative_path)
                if same_ok else None)  # fmt: skip
        if here is not None:
            store.delete(st.key)  # hashed while writing: the copy just written goes
            return _arrived_again(conn, here, meta)
        key, sha, nbytes = st.key, st.sha256, st.bytes
    final = key.rsplit("/", 1)[-1]
    try:
        return insert_artifact(
            conn,
            kind="file",
            title=title or final,
            path=key,
            mime=mime or guess_mime(final),
            nbytes=nbytes,
            meta={"kind": kind_of(final), **(meta or {})},
            project_id=project_id,
            task_id=task_id,
            run_id=run_id,
            sha256=sha,
            origin=origin,
            derived_from=derived_from,
        )
    except BaseException:
        if staged is None:
            store.delete(key)
        else:  # put the upload back so the caller's cleanup finds it
            try:
                store.move(key, staged)
            except OSError:
                pass
        raise


def _already_here(conn, store: Store, key: str, sha: str | None, *, skip: str | None = None,
                  relative_path: str | None = None):  # fmt: skip
    """The file record already holding exactly these bytes (``sha``) at
    ``key`` or at a numbered copy of it (``…-2``), or a dropped file with
    these bytes brought under the same relative path (on another day, or put
    in a project since), with the bytes still in storage; None otherwise."""
    if not sha:
        return None
    head, slash, name = key.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    base, tail = (stem, f".{ext}") if dot and stem else (name, "")
    same_place = re.compile(rf"{re.escape(head + slash + base)}(?:-\d+)?{re.escape(tail)}")
    rows = db.query(
        conn,
        "SELECT * FROM artifacts WHERE kind = 'file' AND sha256 = %s AND path IS NOT NULL"
        " ORDER BY created_at, id LIMIT 50",
        (sha,),
    )
    for r in rows:
        if r["path"] != skip and same_place.fullmatch(r["path"]) and store.exists(r["path"]):
            return r
    for r in rows if relative_path else []:
        if (r["path"] != skip and r.get("origin") == "dropped"
                and (r["meta"] or {}).get("relative_path") == relative_path and store.exists(r["path"])):  # fmt: skip
            return r
    return None


def _arrived_again(conn, row: dict, meta: dict | None) -> dict:
    """The same file dropped again: the one record, with this arrival's meta
    (its batch) on it, marked ``again`` (not stored: the caller says so)."""
    if meta:
        row = db.query_one(
            conn,
            "UPDATE artifacts SET meta = %s WHERE id = %s RETURNING *",
            (db.Jsonb({**(row["meta"] or {}), **meta}), row["id"]),
        )
    return {**row, "again": True}


def checkpoint(ctx, kind: str, summary: str, data: dict | None = None) -> None:
    """Journal a step when the call belongs to a run/task. Direct calls (no
    run, e.g. from a human or a test) are still audited in ``tool_call_log``
    but leave no orphan journal rows."""
    if ctx is None or (ctx.run_id is None and ctx.task_id is None):
        return
    ctx.checkpoint(kind, summary, data)


def serialize(row: dict) -> dict:
    """SPEC ``Artifact``: ``url`` is the download path for file artifacts."""
    is_file = row["kind"] == "file" and row.get("path")
    return {
        "id": str(row["id"]),
        "kind": row["kind"],
        "title": row["title"],
        "mime": row.get("mime"),
        "bytes": row.get("bytes"),
        "content": row.get("content"),
        "url": f"/api/artifacts/{row['id']}/download" if is_file else None,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "project_id": str(row["project_id"]) if row.get("project_id") else None,
        "task_id": str(row["task_id"]) if row.get("task_id") else None,
        "meta": row.get("meta") or {},
    }
