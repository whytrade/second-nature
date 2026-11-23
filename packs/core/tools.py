"""Core pack (always on): notes and files.

Task/plan tools (``tasks.*``) are built into the engine (``backend/tools/``)
and also count as core.
"""

from __future__ import annotations

import io
import re
from uuid import UUID

from pydantic import BaseModel, Field

from backend import db
from backend.packs.artifacts import guess_mime, insert_artifact, serialize, store_file
from backend.tools import ToolContext, tool

MAX_FILE_BYTES = 1_000_000


class ArtifactOut(BaseModel):
    id: str
    kind: str
    title: str
    mime: str | None = None
    bytes: int | None = None
    content: str | None = None
    url: str | None = None
    created_at: str | None = None
    project_id: str | None = None
    task_id: str | None = None


class NoteCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=100_000)
    project_id: UUID | None = None


class NoteCreateOut(BaseModel):
    artifact_id: str
    title: str


@tool(
    name="notes.create",
    description="Save a short text note (optionally on a project).",
    effect="write",
    pack="core",
)
def notes_create(inp: NoteCreateIn, *, conn: db.TenantConn, ctx: ToolContext) -> NoteCreateOut:
    if inp.project_id is not None and not db.query_one(
        conn, "SELECT 1 AS ok FROM projects WHERE id = %s", (inp.project_id,)
    ):
        raise LookupError("project not found")
    row = insert_artifact(
        conn,
        kind="note",
        title=inp.title,
        content=inp.body,
        mime="text/markdown",
        nbytes=len(inp.body.encode()),
        project_id=inp.project_id,
        task_id=ctx.task_id,
        run_id=ctx.run_id,
    )
    return NoteCreateOut(artifact_id=str(row["id"]), title=row["title"])


class ListIn(BaseModel):
    project_id: UUID | None = None
    limit: int = Field(default=50, ge=1, le=200)


class ListOut(BaseModel):
    items: list[ArtifactOut]


def _list(conn, kind: str, inp: ListIn) -> ListOut:
    rows = db.query(
        conn,
        """
        SELECT * FROM artifacts
        WHERE kind = %s AND (%s::uuid IS NULL OR project_id = %s::uuid)
        ORDER BY created_at DESC, id LIMIT %s
        """,
        (kind, inp.project_id, inp.project_id, inp.limit),
    )
    return ListOut(items=[ArtifactOut(**serialize(r)) for r in rows])


@tool(name="notes.list", description="List saved notes, newest first.", effect="read", pack="core")
def notes_list(inp: ListIn, *, conn: db.TenantConn) -> ListOut:
    return _list(conn, "note", inp)


class FileSaveIn(BaseModel):
    name: str = Field(min_length=1, max_length=120, description="File name, e.g. summary.md")
    content: str = Field(max_length=MAX_FILE_BYTES)


class FileSaveOut(BaseModel):
    artifact_id: str
    path: str
    bytes: int
    mime: str


def _safe_name(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip(".-")
    return base[:100] or "file.txt"


@tool(
    name="files.save",
    description="Save a text file into this workspace's files (the task's project results).",
    effect="write",
    pack="core",
)
def files_save(inp: FileSaveIn, *, conn: db.TenantConn, ctx: ToolContext) -> FileSaveOut:
    data = inp.content.encode()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"file too large ({len(data)} bytes, max {MAX_FILE_BYTES})")
    name = _safe_name(inp.name)
    mime = guess_mime(name, "text/plain")
    row = store_file(
        conn,
        name=name,
        origin="produced",
        src=io.BytesIO(data),
        mime=mime,
        title=name,
        meta={"source": "files.save"},
        task_id=ctx.task_id,
        run_id=ctx.run_id,
    )
    return FileSaveOut(artifact_id=str(row["id"]), path=row["path"], bytes=len(data), mime=mime)


@tool(name="files.list", description="List saved files, newest first.", effect="read", pack="core")
def files_list(inp: ListIn, *, conn: db.TenantConn) -> ListOut:
    return _list(conn, "file", inp)
