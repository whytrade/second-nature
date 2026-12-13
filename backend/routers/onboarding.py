"""/api/onboarding — the start screen's answers, in any order (each returns Onboarding).

``drop`` (files/folders/repositories), ``history`` (a chat export, agent
sessions on this machine, or agent session files a browser on any computer
found in a dropped folder), ``identity`` (a line about what they do), ``key``
(the model) and ``people``: none of them a gate, and each works the same after
going through (more brought from Files or Home). ``reveal`` goes through to
the workspace and depends on none of them. On Home: ``brought`` (what was
read: show, set one aside, put it away), ``guess`` (confirm or correct what
they do, change the wording, read again), ``start`` (a place to start becomes
a project with a proposed plan, only when the person starts it), ``read`` and
``relevant`` (a piece of what was brought is not relevant, or is again).

No request waits on model work, other than ``start`` (the person asked for a
plan). An answer commits with the read marked as wanted; ``run_behind``
starts it after the commit (``onboarding.behind``) and answers at once; the
screens poll. A poll that finds a read wanted and nobody reading it (a
restart) starts it again.
"""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.datastructures import UploadFile

from .. import db, onboarding
from ..auth import current_session
from ..llm import check_base_url
from ..session import Role, Session

router = APIRouter(prefix="/onboarding", tags=["onboarding"])


class IdentityIn(BaseModel):
    org_name: str = Field(default="", max_length=200)
    what_you_do: str = Field(min_length=1, max_length=2000)


class KeyIn(BaseModel):
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=200)
    cli: str | None = Field(default=None, max_length=40, description="a plan CLI instead of a key")
    skip: bool = False

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        if v:
            check_base_url(v)
        return v or None


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=200)


class PeopleIn(BaseModel):
    people: list[PersonIn] = Field(default_factory=list, max_length=100)


class DropIn(BaseModel):
    batches: list[str] = Field(default_factory=list, max_length=50)
    folders: list[str] = Field(default_factory=list, max_length=20)
    # each uploaded file's own modified time (epoch ms) by relative path, as the
    # browser read it from the person's computer: newer material wins by it
    modified: dict[str, float] = Field(default_factory=dict, max_length=10_000)
    # repositories added as sources (their ids), once pulled
    sources: list[UUID] = Field(default_factory=list, max_length=20)

    @field_validator("modified")
    @classmethod
    def _modified(cls, v: dict[str, float]) -> dict[str, float]:
        return {k[:2000]: t for k, t in v.items() if 0 < t < 4_102_444_800_000}  # before 2100

    @field_validator("batches")
    @classmethod
    def _batches(cls, v: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[0-9a-f]{12,32}", b) for b in v):
            raise ValueError("unknown batch id")
        return v


class GuessIn(BaseModel):
    """Exactly one move on what was read. Anything else sent (an earlier
    walk's pick, words for a plan) is not a move: nothing is made from it."""

    model_config = ConfigDict(extra="forbid")

    who: Literal["yes"] | None = None
    say: str | None = Field(default=None, min_length=1, max_length=2000)
    level: Literal["plain", "technical"] | None = None
    again: bool = False

    @model_validator(mode="after")
    def _one(self):
        n = sum(m is not None for m in (self.who, self.say, self.level)) + int(self.again)
        if n != 1:
            raise ValueError("one move at a time")
        return self


@router.get("")
def get_onboarding(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        wanted = onboarding.read_wanted(conn)
        out = onboarding.state(conn)
    if wanted:
        run_behind(session)
    return out


# The tests' switch: run what an answer asked for inside the request, before
# answering (deterministic with the fake provider). Never on in the app.
READ_INLINE = False


def run_behind(session: Session) -> None:
    """What a committed answer asked for (the read, the compile), off the
    request (Files uses it too, for what is brought after setup)."""
    if READ_INLINE:
        onboarding.after_answer(session)
    else:
        onboarding.behind(session)


def _then_read(session: Session) -> dict:
    """The answer is committed: start what it asked for (the read, the
    compile) behind it, and answer with the state as it is now."""
    run_behind(session)
    with db.tenant_conn(session) as conn:
        return onboarding.state(conn)


@router.post("/drop")
def post_drop(body: DropIn, session: Session = Depends(current_session)) -> dict:
    """Dropped files (upload batches) and/or server folders → profile → compile."""
    from ..tools import ToolError  # noqa: PLC0415
    from ..tools.workspace import WorkspaceDenied  # noqa: PLC0415

    if not body.batches and not body.folders and not body.sources:
        raise HTTPException(status_code=422, detail="drop files or point at a folder")
    if body.folders and session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can link folders")
    with db.tenant_conn(session) as conn:
        try:
            onboarding.answer_drop(conn, session, batches=body.batches, folders=body.folders,
                                   modified=body.modified,
                                   sources=[str(s) for s in body.sources])  # fmt: skip
        except ToolError as e:
            if isinstance(e.original, (WorkspaceDenied, ValueError)):
                raise HTTPException(status_code=400, detail=str(e.original)) from None
            raise
        except WorkspaceDenied as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
    return _then_read(session)


@router.post("/identity")
def post_identity(body: IdentityIn, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        onboarding.answer_identity(
            conn, session, org_name=body.org_name, what_you_do=body.what_you_do
        )
    return _then_read(session)


@router.post("/key")
def post_key(body: KeyIn, session: Session = Depends(current_session)) -> dict:
    if session.role != Role.OWNER and not body.skip:
        raise HTTPException(status_code=403, detail="only the workspace owner can set the LLM key")
    if body.cli and not body.skip:
        from ..llm_cli import ADAPTERS  # noqa: PLC0415
        from .settings import plan_gate  # noqa: PLC0415

        plan_gate(session)
        if body.cli not in ADAPTERS:
            raise HTTPException(status_code=422, detail=f"unknown CLI {body.cli!r}")
    with db.tenant_conn(session) as conn:
        onboarding.answer_key(
            conn,
            session,
            base_url=body.base_url,
            api_key=body.api_key,
            model=body.model,
            cli=body.cli,
            skip=body.skip,
        )
    return _then_read(session)


@router.post("/guess")
def post_guess(body: GuessIn, session: Session = Depends(current_session)) -> dict:
    """Confirm or correct what they do, change the wording, read again (Home).
    A read it asks for runs behind."""
    with db.tenant_conn(session) as conn:
        try:
            onboarding.answer_guess(conn, session, who=body.who, say=body.say, level=body.level,
                                    again=body.again)  # fmt: skip
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
    return _then_read(session)


# --- earlier assistant use (optional source on the drop step) -----------------

EXPORT_MAX_BYTES = 64 * 1024 * 1024


def _own_machine(request: Request, session: Session) -> bool:
    """The workspace owner, on the machine the server runs on (never in prod,
    never through a forwarding proxy): the only caller for whom the server
    looks at its own home folder."""
    from .auth import local_owner  # noqa: PLC0415

    return session.role == Role.OWNER and local_owner(request)


@router.get("/history")
def get_history(request: Request, session: Session = Depends(current_session)) -> dict:
    """``{sessions: {count} | null, read: {source: {conversations, from, to}},
    consent}``. ``sessions`` is null unless the caller is on this machine;
    counting opens no file."""
    with db.tenant_conn(session) as conn:
        return onboarding.history_state(conn, local=_own_machine(request, session))


class HistoryIn(BaseModel):
    sessions: bool = False


def _read_history(session: Session, **what) -> dict:
    from ..intake_ai.history import Unrecognised  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        try:
            _, added = onboarding.read_history(conn, session, **what)
        except Unrecognised as e:
            raise HTTPException(status_code=422, detail=f"Could not read that: {e}.") from None
    out = _then_read(session)
    return {**out, "added": added} if added is not None else out


@router.post("/history")
def post_history(
    body: HistoryIn, request: Request, session: Session = Depends(current_session)
) -> dict:
    """Read agent sessions on this machine (a person clicked Read). 404 unless
    the caller is the owner on this machine: never in prod, never remotely."""
    if not body.sessions:
        raise HTTPException(status_code=422, detail="nothing to read")
    if not _own_machine(request, session):
        raise HTTPException(status_code=404, detail="not found")
    return _read_history(session, sessions=True)


async def export_bytes(request: Request) -> bytes:
    """A chat export's bytes from a multipart ``file``, in memory, within
    ``EXPORT_MAX_BYTES`` (shared with Files, which takes one after setup)."""
    from starlette.formparsers import MultiPartException  # noqa: PLC0415

    from .. import forms  # noqa: PLC0415

    too_large = HTTPException(status_code=413, detail="that export is too large to read here")
    try:
        # the bytes are counted as they come (a chunked body declares no length)
        form = await forms.multipart(request, EXPORT_MAX_BYTES + 64 * 1024, too_large,
                                     max_files=1, max_fields=4)  # fmt: skip
    except MultiPartException as e:
        raise HTTPException(status_code=400, detail=e.message) from None
    try:
        part = form.get("file")
        if not isinstance(part, UploadFile):
            raise HTTPException(status_code=422, detail="no file")
        data = await part.read(EXPORT_MAX_BYTES + 1)
    finally:
        await form.close()
    if len(data) > EXPORT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="that export is too large to read here")
    return data


@router.post("/history/export")
async def post_history_export(
    request: Request, session: Session = Depends(current_session)
) -> dict:
    """A chat export the person picked (multipart ``file``): read in memory,
    summarised, and the bytes dropped — the export itself is never stored."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    data = await export_bytes(request)
    return await run_in_threadpool(_read_history, session, export=data)


SESSIONS_MAX_BYTES = 64 * 1024 * 1024


async def session_uploads(request: Request) -> list[bytes]:
    """Agent session files a browser found in a dropped folder, as JSON
    ``{files: [text, …]}`` (each file's opening part only), read in memory
    within ``SESSIONS_MAX_BYTES`` and ``history.MAX_FILES``; each clipped to
    what the reader reads (``history.HEAD_BYTES``). No path or name is sent or
    kept. Shared with Files, which takes them after setup."""
    import json  # noqa: PLC0415

    from ..intake_ai import history  # noqa: PLC0415

    too_large = HTTPException(status_code=413, detail="those sessions are too large to read here")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > SESSIONS_MAX_BYTES:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > SESSIONS_MAX_BYTES:
            raise too_large
    try:
        doc = json.loads(bytes(body))
    except (ValueError, RecursionError):
        doc = None
    del body
    files = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
        raise HTTPException(status_code=422, detail="no agent session files")
    if len(files) > history.MAX_FILES:
        raise HTTPException(status_code=413, detail="too many session files to read at once")
    return [f.encode("utf-8", errors="replace")[: history.HEAD_BYTES] for f in files]


def sessions_sender(request: Request, session: Session) -> dict:
    """What says which computer uploaded sessions came from, asking no one: the
    kind of computer the browser says it runs on, whether it is this one's
    own person on it (then sessions made in this machine's home folder are
    this machine's own row), and the name the desktop app gave the computer
    this sign-in is on (``named``; '' in a browser)."""
    from .. import auth, desktop_app  # noqa: PLC0415
    from ..intake_ai import history  # noqa: PLC0415

    return {"kind": history.device_kind(request.headers.get("user-agent") or ""),
            "here": _own_machine(request, session),
            "named": desktop_app.device_of(auth.token_from_request(request))}  # fmt: skip


@router.post("/history/sessions")
async def post_history_sessions(
    request: Request, session: Session = Depends(current_session)
) -> dict:
    """Agent session files from a folder dropped on any computer (JSON
    ``{files}``): read in memory with the same reader as this machine's,
    summarised as that computer's own, and the bytes dropped."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    files = await session_uploads(request)
    sender = await run_in_threadpool(sessions_sender, request, session)  # reads the database
    return await run_in_threadpool(_read_history, session, uploaded=files, **sender)


@router.post("/people")
def post_people(body: PeopleIn, session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        onboarding.answer_people(conn, session, people=[p.model_dump() for p in body.people])
        return onboarding.state(conn)


@router.post("/reveal")
def post_reveal(session: Session = Depends(current_session)) -> dict:
    """Go through to the workspace, whatever was or was not answered. Nothing
    is created, started or accepted by it (words sent with it, as the earlier
    walk did, are ignored). What was brought and not yet read is read behind."""
    with db.tenant_conn(session) as conn:
        onboarding.enter(conn)
    return _then_read(session)


# --- Home: what was brought, read --------------------------------------------------


def _brought(session: Session) -> dict:
    with db.tenant_conn(session) as conn:
        return onboarding.brought(conn)


@router.get("/brought")
def get_brought(session: Session = Depends(current_session)) -> dict:
    """What Home shows of what was brought (``onboarding.brought``). A read
    wanted with nobody reading it (a restart) is started again."""
    with db.tenant_conn(session) as conn:
        wanted = onboarding.read_wanted(conn)
        out = onboarding.brought(conn)
    if wanted:
        run_behind(session)
    return out


class BroughtIn(BaseModel):
    hide: bool = False
    aside: str | None = Field(default=None, min_length=1, max_length=16)


@router.post("/brought")
def post_brought(body: BroughtIn, session: Session = Depends(current_session)) -> dict:
    """Put it away (``hide``), or set one place to start aside (``aside``: its id)."""
    with db.tenant_conn(session) as conn:
        try:
            onboarding.home_move(conn, hide=body.hide, aside=body.aside)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
    return _brought(session)


class RelevantIn(BaseModel):
    piece: str = Field(min_length=3, max_length=200)
    relevant: bool


@router.post("/relevant")
def post_relevant(body: RelevantIn, session: Session = Depends(current_session)) -> dict:
    """A piece of what was brought (a project of agent sessions, a folder or
    repository, a topic of a chat export: its id from ``brought``) is not
    relevant (``relevant: false``), or is again. The person's own word, kept
    as theirs; what it leaves out is read again behind (no model call here)
    and Home follows."""
    with db.tenant_conn(session) as conn:
        try:
            onboarding.set_relevant(conn, session, body.piece, relevant_=body.relevant)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
    run_behind(session)
    return _brought(session)


class StartIn(BaseModel):
    pick: str = Field(min_length=1, max_length=16)


@router.post("/start")
def post_start(body: StartIn, session: Session = Depends(current_session)) -> dict:
    """A place to start becomes a project and its proposed plan (on Home, to
    accept or dismiss; nothing runs). ``{proposal_id, brought}``."""
    from ..engine.http import errors  # noqa: PLC0415

    with errors(), db.tenant_conn(session) as conn:
        proposal = onboarding.start_want(conn, session, body.pick)
    return {"proposal_id": str(proposal["id"]), "brought": _brought(session)}


@router.post("/read")
def post_read(session: Session = Depends(current_session)) -> dict:
    """Read what was brought, when there is something new to read."""
    with db.tenant_conn(session) as conn:
        onboarding.read_again(conn)
    run_behind(session)
    return _brought(session)
