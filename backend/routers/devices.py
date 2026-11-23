"""/api/auth/ask… — another device asks to come in; a signed-in person accepts.

The asking device (not signed in):
* ``POST /auth/ask``      ask (or keep asking: the same mark after a reload).
  ``{state: asking, id, mark, kind}`` or ``{state: turned_away}``; 403 outside
  the local network, 429 past a limit, 503 before the migration. The secret
  rides an httpOnly cookie on ``/api/auth/ask`` only.
* ``GET /auth/ask``       where it stands (``asking | accepted | no_answer |
  turned_away | none``). Polled while the screen is visible.
* ``POST /auth/ask/in``   take the sign-in an accept made, once.

A signed-in person (``backend/device_asks.py`` says who and why):
* ``GET /auth/asks``      ``{asks, answered}``: asks waiting (now seen), and
  the ones this person just accepted with their stage (``accepted | in``), and
  ``joined``: uses of this person's own links not yet said on any of their screens
  (``backend/app_links.py``; said with Remove, then ``/app/links/{id}/told``).
  Empty off the local network, or before the migration: the poll never fails
  loudly. Polled fast only while something is live.
* ``POST /auth/asks/{id}/accept | turn-away | undo``.

Every POST refuses cross-site callers (sign-in CSRF)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import app_links, auth, device_asks, reach
from ..config import settings
from ..session import Session
from .auth import _NO_STORE, _cross_site, _set_cookie, may_move_reach, me_payload

router = APIRouter(prefix="/auth", tags=["auth"])

ASK_COOKIE = "sn_ask"
# before the migrations run: the table (or a column) is not there yet
_NOT_READY = (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn)
_ASK_PATH = "/api/auth/ask"
_GONE = "That device is no longer asking"


class AskIn(BaseModel):
    # What the device is, as it can tell from its own screen and pointer
    # (no browser or maker names); otherwise the server guesses.
    kind: Literal["phone", "tablet", "computer"] | None = None


def _no_cross_site(request: Request) -> None:
    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site request refused")


def _ask_cookie(response: JSONResponse, secret: str) -> None:
    response.set_cookie(
        ASK_COOKIE,
        secret,
        max_age=device_asks.ASK_SECONDS + device_asks.TAKE_SECONDS + 60,
        httponly=True,
        samesite="strict",
        secure=settings.app_env == "prod",
        path=_ASK_PATH,
    )


@router.post("/ask")
def ask(body: AskIn, request: Request) -> JSONResponse:
    _no_cross_site(request)
    kind = body.kind or device_asks.kind_from_agent(request.headers.get("user-agent", ""))
    try:
        secret, out = device_asks.ask(
            address=auth.request_address(request), kind=kind, secret=request.cookies.get(ASK_COOKIE)
        )
    except device_asks.NotLocal:
        raise HTTPException(
            status_code=403, detail="Asking works on the local network only"
        ) from None
    except device_asks.HeldOff:
        return JSONResponse({"state": "turned_away"}, headers=_NO_STORE)
    except device_asks.TooMany:
        raise HTTPException(status_code=429, detail="Too many asks. Wait a few minutes.") from None
    except _NOT_READY:
        raise HTTPException(status_code=503, detail="Not ready") from None
    response = JSONResponse({"state": "asking", **out}, headers=_NO_STORE)
    _ask_cookie(response, secret)
    return response


@router.get("/ask")
def ask_state(request: Request) -> JSONResponse:
    secret = request.cookies.get(ASK_COOKIE)
    try:
        out = device_asks.state(secret) if secret else {"state": "none"}
    except _NOT_READY:
        out = {"state": "none"}
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/ask/in")
def ask_in(request: Request) -> JSONResponse:
    _no_cross_site(request)
    secret = request.cookies.get(ASK_COOKIE)
    token = device_asks.take(secret) if secret else None
    if token is None:
        raise HTTPException(status_code=400, detail=_GONE)
    response = JSONResponse(me_payload(auth.resolve_token(token)), headers=_NO_STORE)
    _set_cookie(response, token)
    response.delete_cookie(ASK_COOKIE, path=_ASK_PATH)
    return response


def _answerer(request: Request, session: Session) -> Session:
    if not device_asks.is_person(session):
        raise HTTPException(status_code=403, detail="only a signed-in person answers a device")
    if not device_asks.nearby(auth.request_address(request)):
        raise HTTPException(status_code=403, detail="Answer from the local network")
    return session


@router.get("/address")
def address(request: Request, session: Session = Depends(auth.current_session)) -> dict:
    """The address another device opens to ask (this machine's numeric network
    address when one is set; see ``auth.join_base``), and where it runs
    (``backend.reach``: ``place``, and whether this caller may change it)."""
    return {**reach.facts(may_change=may_move_reach(request, session)), "address": auth.join_base()}


@router.get("/asks")
def asks(request: Request, session: Session = Depends(auth.current_session)) -> JSONResponse:
    out: dict = {"asks": [], "answered": []}
    if device_asks.is_person(session) and device_asks.nearby(auth.request_address(request)):
        try:
            out = {"asks": device_asks.waiting(), "answered": device_asks.answered(session)}
        except _NOT_READY:
            pass
    # someone came in through a link this person made (``app_links``): said once, with Remove
    out["joined"] = []
    if device_asks.is_person(session):
        try:
            out["joined"] = app_links.joined(session)
        except _NOT_READY:
            pass
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/asks/{ask_id}/accept")
def accept(
    ask_id: UUID, request: Request, session: Session = Depends(auth.current_session)
) -> dict:
    _no_cross_site(request)
    if not device_asks.answer(_answerer(request, session), ask_id, accept=True):
        raise HTTPException(status_code=409, detail=_GONE)
    return {"ok": True}


@router.post("/asks/{ask_id}/turn-away")
def turn_away(
    ask_id: UUID, request: Request, session: Session = Depends(auth.current_session)
) -> dict:
    _no_cross_site(request)
    if not device_asks.answer(_answerer(request, session), ask_id, accept=False):
        raise HTTPException(status_code=409, detail=_GONE)
    return {"ok": True}


@router.post("/asks/{ask_id}/undo")
def undo(ask_id: UUID, request: Request, session: Session = Depends(auth.current_session)) -> dict:
    _no_cross_site(request)
    if not device_asks.is_person(session):
        raise HTTPException(status_code=403, detail="only a signed-in person answers a device")
    if not device_asks.undo(session, ask_id):
        raise HTTPException(status_code=409, detail="Too late to undo")
    return {"ok": True}
