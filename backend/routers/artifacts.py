"""/api/artifacts/{id} (metadata, SPEC ``Artifact``) and /download (file body).

Lookups run under the tenant's RLS, so another tenant's artifact id is a 404.
File bodies are read from the tenant's store by key on every download.
"""

from __future__ import annotations

import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .. import db, storage
from ..auth import current_session
from ..packs.artifacts import PathRejected, serialize
from ..session import Session

router = APIRouter(prefix="/artifacts", tags=["artifacts"])

# Types a browser shows in place without running anything of the file's own on
# this origin. Anything else (HTML, SVG, XML, scripts, unknown) is only ever a
# download: an uploaded page opened here would run as the signed-in person.
_INLINE_SAFE = re.compile(
    r"(image/(png|jpeg|gif|webp|avif|bmp)|video/[\w.+-]+|audio/[\w.+-]+|application/pdf|application/json|text/(plain|csv|markdown))",
    re.I,
)
# Every file body: never sniffed into another type, and when it is opened it gets
# no scripts, no forms and an origin of its own. (A PDF keeps only ``nosniff``:
# browsers refuse to show a PDF in a sandbox, and its viewer is not this origin.)
_NOSNIFF = {"X-Content-Type-Options": "nosniff"}
_SANDBOXED = {**_NOSNIFF, "Content-Security-Policy": "sandbox"}


def _bare_type(mime: str | None) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def inline_safe(mime: str | None) -> bool:
    # a comma makes the header a list, and a browser takes the last type in it
    return "," not in (mime or "") and bool(_INLINE_SAFE.fullmatch(_bare_type(mime)))


def _body_headers(mime: str | None) -> dict[str, str]:
    return dict(_NOSNIFF) if _bare_type(mime) == "application/pdf" else dict(_SANDBOXED)


def _load(session: Session, artifact_id: str) -> dict:
    try:
        aid = UUID(artifact_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="artifact not found") from None
    with db.tenant_conn(session) as conn:
        row = db.query_one(conn, "SELECT * FROM artifacts WHERE id = %s", (aid,))
    if row is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    return row


def _send(session: Session, key: str, missing: str, **kwargs) -> FileResponse:
    """The stored file as a response (ranges supported). The store's local
    path is held until the body has been sent."""
    try:
        held = storage.get_store(session.tenant_id).local_path(key)
        path = held.__enter__()
    except (PathRejected, FileNotFoundError):
        raise HTTPException(status_code=404, detail=missing) from None
    return FileResponse(path, background=BackgroundTask(held.__exit__, None, None, None), **kwargs)


@router.get("/{artifact_id}")
def get_artifact(artifact_id: str, session: Session = Depends(current_session)) -> dict:
    return serialize(_load(session, artifact_id))


@router.get("/{artifact_id}/poster")
def poster(artifact_id: str, session: Session = Depends(current_session)) -> FileResponse:
    """The poster frame the media pack wrote next to a video (``meta.poster``)."""
    row = _load(session, artifact_id)
    rel = (row.get("meta") or {}).get("poster")
    if row["kind"] != "file" or not isinstance(rel, str) or not rel:
        raise HTTPException(status_code=404, detail="artifact has no poster")
    return _send(session, rel, "poster not found", media_type="image/jpeg",
                 headers=_body_headers("image/jpeg"))  # fmt: skip


@router.get("/{artifact_id}/download")
def download(
    artifact_id: str, inline: bool = False, session: Session = Depends(current_session)
) -> FileResponse:
    """The file itself. ``inline`` lets the browser show it in place (a preview)
    instead of saving it, for types that run nothing (``_INLINE_SAFE``); any
    other file is saved, never opened on this origin."""
    row = _load(session, artifact_id)
    if row["kind"] != "file" or not row.get("path"):
        raise HTTPException(status_code=404, detail="artifact has no file")
    mime = row.get("mime") or "application/octet-stream"
    return _send(
        session,
        row["path"],
        "artifact file not found",
        media_type=mime,
        filename=row.get("title") or row["path"].rsplit("/", 1)[-1],
        content_disposition_type="inline" if inline and inline_safe(mime) else "attachment",
        headers=_body_headers(mime),
    )
