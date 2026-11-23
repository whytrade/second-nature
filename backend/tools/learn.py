"""Audited tools for a person's decisions on what the agents learn from their
sessions (``backend/engine/learn.py``): start learning from a session, accept,
send back with words, drop, put back, take an accept back, edit the text,
start again after a stop.

Each one is a person's own decision: a background session (the worker, a
compiler) or an outside agent's key is refused (``learn.`` is in
``access_keys.PERSON_ONLY_PREFIXES``). Registered under pack ``learn``, which
is never installed, so no plan or run is ever offered them. Accept, send back
and drop of a waiting skill come through its ``skill`` proposal
(``engine.proposals``); the rest are called by the router directly. None of
them is send/spend/delete/publish, and none passes or skips a gate.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field

from ..db import TenantConn
from ..engine import learn
from ..session import Session
from .registry import GateDenied, tool

PACK = "learn"


class StartIn(BaseModel):
    session_id: UUID


class OneIn(BaseModel):
    distillation_id: UUID


class WordsIn(BaseModel):
    distillation_id: UUID
    words: str = Field(min_length=1, max_length=2000)


class TextIn(BaseModel):
    distillation_id: UUID
    text: str = Field(min_length=1, max_length=20000)


class LearnOut(BaseModel):
    distillation_id: UUID
    status: str


def _person(name: str, session: Session) -> None:
    if session is None or session.is_system or session.user_id is None or session.is_agent or session.link_id:
        raise GateDenied(name, "a person decides this")


def _out(d: dict) -> LearnOut:
    return LearnOut(distillation_id=d["id"], status=d["status"])


@tool(name="learn.start", description="Learn a chore from one of your own agent sessions.", effect="write", pack=PACK)
def start(inp: StartIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.start", session)
    return _out(learn.start(conn, session, inp.session_id))


@tool(name="learn.accept", description="Accept a learned skill: the agents use it for matching work.", effect="write", pack=PACK)
def accept(inp: OneIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.accept", session)
    return _out(learn.accept(conn, session, inp.distillation_id))


@tool(name="learn.send_back", description="Send a learned skill back with what should change.", effect="write", pack=PACK)
def send_back(inp: WordsIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.send_back", session)
    return _out(learn.send_back(conn, session, inp.distillation_id, inp.words))


@tool(name="learn.drop", description="Drop a skill being learned, or remove an accepted one.", effect="write", pack=PACK)
def drop(inp: OneIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.drop", session)
    return _out(learn.drop(conn, session, inp.distillation_id))


@tool(name="learn.restore", description="Put a dropped skill back where it was.", effect="write", pack=PACK)
def restore(inp: OneIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.restore", session)
    return _out(learn.restore(conn, session, inp.distillation_id))


@tool(name="learn.unaccept", description="Take an accept back: the agents stop using it.", effect="write", pack=PACK)
def unaccept(inp: OneIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.unaccept", session)
    return _out(learn.unaccept(conn, session, inp.distillation_id))


@tool(name="learn.edit", description="Edit a skill's text: your own version of it.", effect="write", pack=PACK)
def edit(inp: TextIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.edit", session)
    return _out(learn.edit(conn, session, inp.distillation_id, inp.text))


@tool(name="learn.resume", description="Start a stopped skill again from where it stopped.", effect="write", pack=PACK)
def resume(inp: OneIn, *, conn: TenantConn, session: Session) -> LearnOut:
    _person("learn.resume", session)
    return _out(learn.resume(conn, session, inp.distillation_id))
