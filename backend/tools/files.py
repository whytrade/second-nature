"""Intake: files a person dropped in, filed in this workspace's own files.

Bytes never pass through a tool payload. ``POST /api/files/upload`` streams
each part into the store's hidden ``.staging/<id>`` (``stage``), then calls
``files.intake`` with the staged ids and each file's relative path — the path
the browser gave for a dropped folder's contents. The tool moves every file to
``<PROJECT KEY>/sources/<relative path>`` when a project is named, else to
``inbox/<YYYY-MM-DD>/<relative path>`` (keys are traversal-safe), and records
one ``file`` artifact per file with its fingerprint, ``origin = dropped``,
``meta.relative_path`` and ``meta.batch``.

Content is untrusted data: it is stored and profiled by name; nothing in it is
executed, and active types (html, svg, scripts) are stored as plain text.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import BinaryIO
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from .. import db, storage
from ..intake_ai.profile import kind_of, left_out
from ..packs.artifacts import PathRejected, guess_mime, home_folder, store_file, store_for
from .registry import ToolContext, tool

STAGING = storage.STAGING
CHUNK = 1024 * 1024
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE = re.compile(r"^[A-Za-z]:$")
# Served as plain text so a dropped page or image can never run in the app's origin.
_ACTIVE = {
    "text/html", "application/xhtml+xml", "image/svg+xml", "text/javascript",
    "application/javascript", "application/x-javascript", "text/xml", "application/xml",
}  # fmt: skip


class TooLarge(ValueError):
    """A file or a drop over the configured limit."""


def clean_relative_path(raw: str) -> str:
    """A browser-supplied relative path made safe: ``/`` separators, no empty,
    ``.`` or ``..`` segments, no drive letter, no control characters, at most 32
    segments of at most 200 characters. Raises PathRejected."""
    if not raw or "\x00" in raw:
        raise PathRejected("empty or invalid path")
    parts: list[str] = []
    for seg in raw.replace("\\", "/").split("/"):
        seg = _CTRL.sub("", seg).strip()
        if seg in ("", "."):
            continue
        if seg == "..":
            raise PathRejected(f"path {raw!r} climbs out of the drop")
        if not parts and _DRIVE.match(seg):
            continue
        parts.append(seg[:200])
    if not parts or len(parts) > 32:
        raise PathRejected(f"path {raw!r} is empty or too deep")
    return "/".join(parts)


def skipped(rel: str) -> bool:
    """Hidden files/folders (but where CI is configured), dependency folders
    and tool caches are left out of a drop (``intake_ai.ignore``)."""
    return left_out(rel)


class _Capped:
    """A reader that refuses to go past ``max_bytes``."""

    def __init__(self, src: BinaryIO, max_bytes: int) -> None:
        self.src, self.max_bytes, self.n = src, max_bytes, 0

    def read(self, size: int = -1) -> bytes:
        chunk = self.src.read(size)
        self.n += len(chunk)
        if self.n > self.max_bytes:
            raise TooLarge(f"file over {self.max_bytes // (1024 * 1024)} MB")
        return chunk


def stage(tenant_id: UUID | str, src: BinaryIO, *, max_bytes: int) -> tuple[str, int]:
    """Copy one upload into staging, refusing it past ``max_bytes``.
    Returns ``(staged_id, bytes)``."""
    sid = uuid4().hex
    st = storage.get_store(tenant_id).put(f"{STAGING}/{sid}", _Capped(src, max_bytes))  # type: ignore[arg-type]
    return sid, st.bytes


def discard(tenant_id: UUID | str, staged: list[str]) -> None:
    store = storage.get_store(tenant_id)
    for sid in staged:
        if re.fullmatch(r"[0-9a-f]{32}", sid):
            store.delete(f"{STAGING}/{sid}")


def modified_meta(modified: datetime | None) -> dict[str, str]:
    """The file's own last-changed time, as kept on its artifact (``meta.modified_at``):
    what "newest" means when files are chosen. Unknown, or not believable (far
    in the future): nothing is kept and the time it arrived stands in."""
    if modified is None:
        return {}
    if modified.tzinfo is None:
        modified = modified.replace(tzinfo=UTC)
    if modified > datetime.now(UTC) + timedelta(days=1) or modified.year < 1980:
        return {}
    return {"modified_at": modified.astimezone(UTC).isoformat()}


class IntakeItem(BaseModel):
    staged: str = Field(pattern=r"^[0-9a-f]{32}$", description="id returned by staging")
    relative_path: str = Field(min_length=1, max_length=2000)
    modified_at: datetime | None = Field(
        default=None, description="when the file itself was last changed, as its computer says"
    )


class IntakeIn(BaseModel):
    batch: str = Field(pattern=r"^[0-9a-f]{12,32}$")
    items: list[IntakeItem] = Field(min_length=1, max_length=10_000)
    project_id: UUID | None = Field(
        default=None, description="file into this project's sources; omit for the inbox"
    )


class IntakeFile(BaseModel):
    artifact_id: str
    relative_path: str
    path: str = ""
    bytes: int
    kind: str
    mime: str
    sha256: str = ""
    again: bool = Field(default=False, description="the same file was already here: nothing new was kept")


class IntakeOut(BaseModel):
    batch: str
    files: list[IntakeFile]


@tool(
    name="files.intake",
    description=(
        "File uploads already staged in this workspace: into <PROJECT KEY>/sources/ when a "
        "project is given, else inbox/<date>/, keeping each file's relative path, and record "
        "each as a file artifact with its fingerprint."
    ),
    effect="write",
    pack="core",
)
def files_intake(inp: IntakeIn, *, conn: db.TenantConn, ctx: ToolContext) -> IntakeOut:
    store = store_for(conn)
    _, project_id = home_folder(conn, project_id=inp.project_id)  # unknown project → refuse
    plan: list[tuple[str, str, datetime | None]] = []
    for item in inp.items:  # validate everything before moving anything
        rel = clean_relative_path(item.relative_path)
        staged = f"{STAGING}/{item.staged}"
        if not store.exists(staged):
            raise FileNotFoundError(f"nothing staged under {item.staged}")
        plan.append((staged, rel, item.modified_at))
    out: list[IntakeFile] = []
    for staged, rel, modified in plan:
        mime = guess_mime(rel)
        if mime in _ACTIVE:
            mime = "text/plain"
        row = store_file(
            conn,
            name=rel.rsplit("/", 1)[-1],
            origin="dropped",
            staged=staged,
            relative_path=rel,
            project_id=project_id,
            mime=mime,
            meta={"source": "intake", "batch": inp.batch, "relative_path": rel,
                  "kind": kind_of(rel), **modified_meta(modified)},  # fmt: skip
            task_id=ctx.task_id,
            run_id=ctx.run_id,
        )
        out.append(
            IntakeFile(
                artifact_id=str(row["id"]),
                relative_path=rel,
                path=row["path"],
                bytes=row["bytes"],
                kind=kind_of(rel),
                mime=mime,
                sha256=row["sha256"],
                again=bool(row.get("again")),
            )
        )
    return IntakeOut(batch=inp.batch, files=out)
