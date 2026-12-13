"""/api/folder-links — a folder on another computer, linked once, kept in step.

A person, signed in (cookie session; owner or member):

* ``GET  /folder-links``               the workspace's linked folders and repositories:
  name, ``kind`` (``folder`` · ``git``), device or ``address``, ``state`` (``in_step`` ·
  ``catching_up`` · ``away`` · ``new`` · ``failed`` with ``failure`` in plain words),
  when last in step and last seen, counts; plus ``host`` (``PUBLIC_URL``, what the
  other computer uses) and ``can_pull`` (this person may add a repository)
* ``POST /folder-links {name, project_id?}`` → ``{link, token, host}``: the one
  answer that carries the token
* ``POST /folder-links {address, project_id?}`` → ``{link, token: null, host}``: a
  repository the host pulls itself (owner only; ``git_sources.parse_address``). The
  answer comes at once; the first pull runs after it, the worker pulls it again
* ``POST /folder-links/found {text | config, project_id?}`` → ``{found, links, added,
  refused}``: smart drop. Every repository address in pasted text (a repository's
  web page counts), or a dropped repository folder's remote; each one a source (one
  already here comes back as it is, tried again if its last pull failed). ``found``
  0: nothing in it was an address
* ``POST /folder-links/{id}/unlink``  the token dies at once (a repository: pulled no
  more, its clone removed); files brought in stay

The client on the other computer, with the link's token as ``Authorization:
Bearer`` (the tenant comes from the token; it opens these three calls only):

* ``POST /folder-links/manifest {device, files:[{path, sha256, bytes, modified?}], delivered,
  left_out?}`` → ``{upload:[path], download:[{artifact_id, path, sha256, bytes}],
  removed:[path], left_out, …}``
* ``PUT  /folder-links/file``  one file's bytes; ``X-Path`` (percent-encoded relative
  path), ``X-Sha256`` and (optional) ``X-Modified`` (its mtime) headers; checked, staged, then ``folder_links.receive``
* ``GET  /folder-links/result/{artifact_id}``  an accepted result's bytes

Anyone who can reach the host: ``GET /folder-links/client.py``, the client itself
(``scripts/link.py``, standard library only), so the other computer can fetch it.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .. import folder_links, git_sources, storage, tools
from ..auth import current_session
from ..config import settings
from ..packs.artifacts import PathRejected
from ..session import Role, Session
from ..tools import files as intake
from ..tools.folder_links import LinkLimit

router = APIRouter(prefix="/folder-links", tags=["folder-links"])

CLIENT = Path(__file__).resolve().parents[2] / "scripts" / "link.py"
MB = 1024 * 1024


def _host() -> str:
    return settings.public_url.rstrip("/")


# --- a person, signed in ------------------------------------------------------------


class LinkIn(BaseModel):
    # a folder on another computer: its name. A repository: its address instead.
    name: str = Field(default="", max_length=80)
    address: str | None = Field(default=None, max_length=4000)
    project_id: UUID | None = None


def _listing(session: Session) -> dict:
    # can_pull: this person may add a repository the host pulls (owner, git here)
    return {"links": folder_links.list_for(session), "host": _host(),
            "can_pull": session.role == Role.OWNER and git_sources.available()}  # fmt: skip


@router.get("")
def list_links(session: Session = Depends(current_session)) -> dict:
    return _listing(session)


@router.post("")
def create_link(body: LinkIn, background: BackgroundTasks,
                session: Session = Depends(current_session)) -> dict:  # fmt: skip
    """The one response that carries a folder's token. A repository has none:
    the answer comes at once and its first pull runs after it (the screen polls)."""
    address = None
    if body.address is not None:
        if session.role != Role.OWNER:
            raise HTTPException(status_code=403, detail="only the workspace owner can add a repository")
        try:
            address = git_sources.parse_address(body.address)
        except git_sources.AddressRejected as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        if not git_sources.available():
            raise HTTPException(status_code=422, detail=git_sources.NO_GIT)
    elif not body.name.strip():
        raise HTTPException(status_code=422, detail="a linked folder needs a name")
    try:
        link, token = folder_links.create(session, name=body.name, project_id=body.project_id,
                                          address=address)  # fmt: skip
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if address is not None:
        background.add_task(git_sources.pull, session.tenant_id, UUID(link["id"]))
    return {"link": link, "token": token, "host": _host()}


class FoundIn(BaseModel):
    # pasted or dragged text, or a dropped repository folder's git config (its remotes)
    text: str | None = Field(default=None, max_length=git_sources.MAX_TEXT)
    config: str | None = Field(default=None, max_length=git_sources.MAX_TEXT)
    project_id: UUID | None = None


@router.post("/found")
def found(body: FoundIn, background: BackgroundTasks,
          session: Session = Depends(current_session)) -> dict:  # fmt: skip
    """Repositories in what was dropped or pasted, nothing to choose: every
    address in ``text`` (``git_sources.addresses_in``), or the remote of a
    dropped repository folder (``config``: ``git_sources.remote_of``). Each
    becomes a source pulled after the answer; one already here comes back as
    it is, tried again when its last pull did not work. ``{found, links,
    added, refused: [{name, said}]}``; ``found`` 0 means nothing in it was an
    address (anyone may ask that). Adding is the owner's."""
    if body.text is not None:
        addresses = git_sources.addresses_in(body.text)
    else:
        one = git_sources.remote_of(body.config)
        addresses = [one] if one is not None else []
    if not addresses:
        return {"found": 0, "links": [], "added": [], "refused": []}
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can add a repository")
    if not git_sources.available():
        raise HTTPException(status_code=422, detail=git_sources.NO_GIT)
    live = {(git_sources.repo_key(x["address"] or ""), x["project_id"]): x["id"]
            for x in folder_links.list_for(session) if x["kind"] == "git"}  # fmt: skip
    pid = str(body.project_id) if body.project_id else None
    ids, added, refused = [], [], []
    for a in addresses:
        have = live.get((git_sources.repo_key(a.url), pid))
        if have is not None:
            ids.append(have)
            if git_sources.again(session, UUID(have)):
                background.add_task(git_sources.pull, session.tenant_id, UUID(have))
            continue
        try:
            link, _ = folder_links.create(session, project_id=body.project_id, address=a)
        except LookupError as e:
            raise HTTPException(status_code=404, detail=str(e)) from None
        except (ValueError, PermissionError) as e:
            refused.append({"name": a.name, "said": str(e)})
            continue
        ids.append(link["id"])
        added.append(link["id"])
        live[(git_sources.repo_key(a.url), pid)] = link["id"]
        background.add_task(git_sources.pull, session.tenant_id, UUID(link["id"]))
    rows = {x["id"]: x for x in folder_links.list_for(session)}
    return {"found": len(addresses), "links": [rows[i] for i in ids if i in rows],
            "added": added, "refused": refused}  # fmt: skip


@router.get("/client.py")
def client_script() -> FileResponse:
    """The client, exactly as in ``scripts/link.py``; served as text, never run here."""
    if not CLIENT.is_file():
        raise HTTPException(status_code=404, detail="client not found")
    return FileResponse(
        CLIENT,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/{link_id}/unlink")
def unlink_link(link_id: UUID, session: Session = Depends(current_session)) -> dict:
    if not folder_links.unlink(session, link_id):
        raise HTTPException(status_code=404, detail="no such linked folder")
    return _listing(session)


# --- the link's token ---------------------------------------------------------------


def link_session(request: Request) -> Session:
    """The link a bearer token belongs to, or 401. Session cookies and access
    keys are not accepted here, and a link's token is accepted nowhere else."""
    header = request.headers.get("authorization", "")
    session = None
    if header.lower().startswith("bearer "):
        session = folder_links.resolve(header[7:].strip())
    if session is None:
        raise HTTPException(status_code=401, detail="this folder is not linked")
    return session


def _rate(session: Session, kind: str) -> None:
    if not folder_links.allow(session.link_id, kind):
        raise HTTPException(status_code=429, detail="too many calls", headers={"Retry-After": "10"})


@router.post("/manifest")
async def manifest(request: Request, session: Session = Depends(link_session)) -> dict:
    _rate(session, "manifest")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > folder_links.MANIFEST_MAX_BYTES:
        raise HTTPException(status_code=413, detail="manifest too large")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > folder_links.MANIFEST_MAX_BYTES:
            raise HTTPException(status_code=413, detail="manifest too large")
    try:
        inp = folder_links.ManifestIn.model_validate(json.loads(body or b"{}"))
    except (ValueError, ValidationError) as e:
        raise HTTPException(status_code=422, detail=f"invalid manifest: {str(e)[:300]}") from None
    try:
        return await run_in_threadpool(folder_links.manifest, session, inp)
    except folder_links.Gone:
        raise HTTPException(status_code=401, detail="this folder is not linked") from None


def _modified(raw: str | None) -> datetime | None:
    """The client's ``X-Modified`` (the file's mtime, seconds since 1970), or None."""
    try:
        secs = float(raw or "")
    except ValueError:
        return None
    if not secs > 0:
        return None
    try:
        return datetime.fromtimestamp(secs, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


@router.put("/file")
async def put_file(request: Request, session: Session = Depends(link_session)) -> dict:
    """One file's bytes. Streamed into staging under the per-file cap, checked
    against the fingerprint the client declared (a file that changed while it
    was sent is refused and comes again next pass), then kept by the audited
    ``folder_links.receive``."""
    _rate(session, "file")
    try:
        rel = folder_links.clean_path(unquote(request.headers.get("x-path") or ""))
    except PathRejected as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    want = (request.headers.get("x-sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise HTTPException(status_code=422, detail="X-Sha256 must be a SHA-256 in hex")
    max_file = settings.upload_max_file_mb * MB
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > max_file:
        raise HTTPException(status_code=413, detail=f"{rel} is over {settings.upload_max_file_mb} MB")
    store = storage.get_store(session.tenant_id)
    sid = uuid4().hex
    digest, n = hashlib.sha256(), 0
    try:
        with store.temp_path() as tmp:
            # disk work in a worker thread, never on the event loop (anyio's file)
            async with await anyio.open_file(tmp, "wb") as out:
                async for chunk in request.stream():
                    n += len(chunk)
                    if n > max_file:
                        raise HTTPException(
                            status_code=413, detail=f"{rel} is over {settings.upload_max_file_mb} MB"
                        )
                    digest.update(chunk)
                    await out.write(chunk)
            if digest.hexdigest() != want:
                raise HTTPException(status_code=409, detail=f"{rel} changed while it was sent")
            await run_in_threadpool(store.put_path, f"{storage.STAGING}/{sid}", tmp)
        try:
            return await run_in_threadpool(folder_links.receive, session, sid, rel,
                                           _modified(request.headers.get("x-modified")))  # fmt: skip
        except folder_links.Gone:
            raise HTTPException(status_code=401, detail="this folder is not linked") from None
        except tools.GateDenied as e:
            raise HTTPException(status_code=403, detail=e.reason) from None
        except tools.ToolError as e:
            if isinstance(e.original, LinkLimit):
                raise HTTPException(status_code=413, detail=str(e.original)) from None
            if isinstance(e.original, (PathRejected, FileNotFoundError)):
                raise HTTPException(status_code=400, detail=str(e.original)) from None
            raise
    finally:
        intake.discard(session.tenant_id, [sid])  # kept ones are already gone


@router.get("/result/{artifact_id}")
def get_result(artifact_id: UUID, session: Session = Depends(link_session)) -> FileResponse:
    """An accepted result's bytes; nothing else in the workspace can be fetched."""
    _rate(session, "file")
    try:
        row = folder_links.result_row(session, artifact_id)
    except folder_links.Gone:
        raise HTTPException(status_code=401, detail="this folder is not linked") from None
    if row is None:
        raise HTTPException(status_code=404, detail="no such result")
    try:
        held = storage.get_store(session.tenant_id).local_path(row["path"])
        path = held.__enter__()
    except (PathRejected, FileNotFoundError):
        raise HTTPException(status_code=404, detail="result file not found") from None
    return FileResponse(
        path,
        media_type="application/octet-stream",
        headers={"X-Sha256": row["sha256"] or ""},
        background=BackgroundTask(held.__exit__, None, None, None),
    )
