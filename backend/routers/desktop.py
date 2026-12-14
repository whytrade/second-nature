"""/api/app — the desktop app (``backend/desktop_app.py`` says how and why).

Anyone who can reach the server:
* ``GET  /app/hello``   ``{app, name}``: how the app knows a server it found on the
  local network is one of these. Nothing about anyone.
* ``GET  /app/update/{kind}/{version}``  a newer signed build for an app of that
  version: ``{version, url, signature}``, or 204 when there is none (never an older
  or equal one). ``GET /app/update-file/{kind}`` is that file. The app checks the
  signature against the key built into it before it uses anything.
* ``POST /app/tie {token?, kind}``  the app's first open uses the tie its download
  carried: by its secret (from the file's name), or with none from the very
  address that downloaded it. Signs in once; 400 when no live tie fits. Failed
  secrets are counted like device codes. Cross-site posts are refused.

A signed-in person (owner or member):
* ``GET  /app/builds``  ``{builds: [{kind, label, bytes}], mine}``: the kinds there
  is a build for, and what this browser's computer is ('' for a phone).
* ``GET  /app/download/{kind}``  the newest build of that kind, its file named with
  a fresh tie for this person and workspace. Refused when another site asked.
* ``POST /app/device {name, kind}``  the app names the computer this sign-in is on.
* ``GET  /app/devices`` this person's computers with the app; ``POST
  /app/devices/{id}/sign-out`` ends one of those sign-ins.

The link for another computer (``backend/app_links.py`` says how and why):
* ``POST /app/links {for_whom: me | someone}``  a new link ``{id, code, path, link,
  expires_at, for_whom}`` (someone: the owner only). ``GET /app/links/{id}``
  ``{live, expires_at, joined}``; ``POST /app/links/{id}/cancel`` before use;
  ``POST /app/links/{id}/remove`` after (its tie and sign-in end; a person is
  signed out everywhere); ``POST /app/links/{id}/told``. Uses not yet said come
  with ``GET /auth/asks`` as ``joined``.
* The other computer, signed out (the code in the body only, never a path):
  ``POST /app/get/peek {code}`` ``{workspace, for_whom, builds, mine, taken}``;
  ``POST /app/get/take {code, got, name?}`` uses it, once: an app (its download
  secret rides an httpOnly cookie on ``/api/app/get`` only) or a browser sign-in;
  ``GET /app/get/state``; ``GET /app/get/download`` the app, tied. 410 once used;
  failed codes are counted (429 past the limit).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .. import app_links, auth, auth_delivery, desktop_app
from ..config import settings
from ..session import Session
from .auth import _NO_STORE, _cross_site, _set_cookie, me_payload

router = APIRouter(prefix="/app", tags=["app"])

Kind = Literal["mac", "windows", "linux"]
_GONE = "That link no longer works"
_NOT_READY = (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn)
GET_COOKIE = "sn_get"
_GET_PATH = "/api/app/get"
_MEDIA = {".dmg": "application/x-apple-diskimage", ".exe": "application/vnd.microsoft.portable-executable",
          ".msi": "application/x-msi", ".AppImage": "application/octet-stream",
          ".deb": "application/vnd.debian.binary-package"}  # fmt: skip


def _no_cross_site(request: Request) -> None:
    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site request refused")


def _person(session: Session = Depends(auth.current_session)) -> Session:
    if not desktop_app.is_person(session):
        raise HTTPException(status_code=403, detail="only a signed-in person")
    return session


@router.get("/hello")
def hello() -> JSONResponse:
    return JSONResponse(
        {"app": "second-self", "name": auth_delivery.instance_name()}, headers=_NO_STORE
    )


@router.get("/update/{kind}/{version}")
def update(kind: Kind, version: str, request: Request) -> Response:
    """What an installed app of ``version`` should take, if anything."""
    have = desktop_app.version_of(kind)
    found = desktop_app.update_of(kind)
    host = request.headers.get("host", "")
    # the file comes from the very address the app asked (its one configured server)
    if re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?", host):
        origin = f"http://{host}"  # the app on this computer
    else:
        origin = desktop_app.server_origin(host, "https" if request.url.scheme == "https" else "http")
    if not (found and have and origin and desktop_app.newer(have, version)):
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    _, signature = found
    return JSONResponse(
        {"version": have, "url": f"{origin}/api/app/update-file/{kind}", "signature": signature,
         "notes": "", "pub_date": None},
        headers={"Cache-Control": "no-store"},
    )  # fmt: skip


@router.get("/update-file/{kind}")
def update_file(kind: Kind) -> FileResponse:
    found = desktop_app.update_of(kind)
    if found is None:
        raise HTTPException(status_code=404, detail="No update for that computer")
    return FileResponse(found[0], media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})  # fmt: skip


class TieIn(BaseModel):
    token: str | None = Field(default=None, max_length=64)
    kind: Kind


@router.post("/tie")
def use_tie(body: TieIn, request: Request) -> JSONResponse:
    _no_cross_site(request)
    who = auth.request_address(request)
    if body.token is not None:
        if desktop_app.tie_tries.blocked(who):
            raise HTTPException(status_code=429, detail="Too many tries. Wait a few minutes.")
        token = (
            desktop_app.redeem(token=body.token, address=who, kind=body.kind)
            if desktop_app.is_secret(body.token)
            else None
        )
        if token is None:
            desktop_app.tie_tries.failed(who)
    else:
        # the same computer, by its address: only when that address can be known
        token = desktop_app.redeem(token=None, address=auth.nearby_address(request), kind=body.kind)
    if token is None:
        raise HTTPException(status_code=400, detail=_GONE)
    response = JSONResponse(me_payload(auth.resolve_token(token)), headers=_NO_STORE)
    _set_cookie(response, token)
    return response


@router.get("/builds")
def builds(request: Request, session: Session = Depends(_person)) -> JSONResponse:
    return JSONResponse(
        {
            "builds": desktop_app.builds(),
            "mine": desktop_app.kind_from_agent(request.headers.get("user-agent", "")),
        },
        headers=_NO_STORE,
    )


@router.get("/download/{kind}")
def download(kind: Kind, request: Request, session: Session = Depends(_person)) -> FileResponse:
    # A download made from another site's page (a link or a frame there) is refused:
    # only this app's own page gets a tie made.
    if request.headers.get("sec-fetch-site", "") == "cross-site":
        raise HTTPException(status_code=403, detail="cross-site request refused")
    build = desktop_app.build_of(kind)
    if build is None:
        raise HTTPException(status_code=404, detail="No app for that computer yet")
    try:
        blob = desktop_app.make_tie(
            session, kind, address=auth.nearby_address(request), origin=_origin(request)
        )
    except desktop_app.NotReady:
        blob = ""  # before the migration: the app asks like any device
    return _app_file(kind, build, blob)


def _origin(request: Request) -> str:
    scheme = "https" if request.url.scheme == "https" else "http"
    return desktop_app.server_origin(request.headers.get("host", ""), scheme)


def _app_file(kind: str, build: Path, blob: str) -> FileResponse:
    """The build as a download, its file named with the tie where the name reaches the app."""
    name = desktop_app.file_name(kind, build, blob)
    suffix = next((s for s in _MEDIA if build.name.endswith(s)), "")
    # the plain name for every browser, and the same again in the encoded form
    plain = name.replace('"', "")
    return FileResponse(
        build,
        media_type=_MEDIA.get(suffix, "application/octet-stream"),
        headers={
            "Content-Disposition": f'attachment; filename="{plain}"; filename*=UTF-8\'\'{quote(name)}',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class DeviceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: Kind


@router.post("/device")
def name_device(body: DeviceIn, request: Request, session: Session = Depends(_person)) -> dict:
    _no_cross_site(request)
    token = auth.token_from_request(request) or ""
    try:
        if not desktop_app.name_device(token, name=body.name, kind=body.kind):
            raise HTTPException(status_code=422, detail="name is required")
    except desktop_app.NotReady:
        raise HTTPException(status_code=503, detail="Not ready") from None
    return {"ok": True}


@router.get("/devices")
def devices(request: Request, session: Session = Depends(_person)) -> JSONResponse:
    token = auth.token_from_request(request) or ""
    return JSONResponse({"devices": desktop_app.devices(session, token)}, headers=_NO_STORE)


@router.post("/devices/{device_id}/sign-out")
def sign_out(device_id: str, request: Request, session: Session = Depends(_person)) -> dict:
    _no_cross_site(request)
    if not desktop_app.sign_out_device(session, device_id):
        raise HTTPException(status_code=404, detail="no such device")
    token = auth.token_from_request(request) or ""
    return {"devices": desktop_app.devices(session, token)}


# --- the link for another computer -----------------------------------------------------


class LinkIn(BaseModel):
    for_whom: Literal["me", "someone"] = "me"


@router.post("/links")
def make_link(request: Request, body: LinkIn | None = None,
              session: Session = Depends(_person)) -> JSONResponse:  # fmt: skip
    _no_cross_site(request)
    try:
        out = app_links.create(session, for_whom=(body or LinkIn()).for_whom)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Only the owner brings someone in") from None
    except _NOT_READY:
        raise HTTPException(status_code=503, detail="Not ready") from None
    return JSONResponse(out, headers=_NO_STORE)


@router.get("/links/{link_id}")
def link_status(link_id: UUID, session: Session = Depends(_person)) -> JSONResponse:
    try:
        out = app_links.status(session, link_id)
    except _NOT_READY:
        out = {"live": False, "expires_at": None, "joined": None}
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/links/{link_id}/cancel")
def cancel_link(link_id: UUID, request: Request, session: Session = Depends(_person)) -> dict:
    _no_cross_site(request)
    if not app_links.cancel(session, link_id):
        raise HTTPException(status_code=409, detail="That link was already used")
    return {"ok": True}


@router.post("/links/{link_id}/remove")
def remove_link(link_id: UUID, request: Request, session: Session = Depends(_person)) -> dict:
    _no_cross_site(request)
    if not app_links.remove(session, link_id):
        raise HTTPException(status_code=404, detail="It’s no longer there")
    return {"ok": True}


@router.post("/links/{link_id}/told")
def told_link(link_id: UUID, request: Request, session: Session = Depends(_person)) -> dict:
    _no_cross_site(request)
    return {"ok": app_links.told(session, link_id)}


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)  # anything else is a failed try too


class TakeIn(CodeIn):
    # an app for this kind of computer, or this browser signed in (what the device is)
    got: Literal["mac", "windows", "linux", "phone", "tablet", "computer"]
    name: str = Field(default="", max_length=200)


_USED = "This link was already used"


def _tries(request: Request) -> str:
    """Refuse cross-site callers and an address past its failed tries; the address."""
    _no_cross_site(request)
    who = auth.request_address(request)
    if app_links.link_tries.blocked(who):
        raise HTTPException(status_code=429, detail="Too many tries. Wait a few minutes.")
    return who


def _refused(who: str, used: bool = False) -> HTTPException:
    app_links.link_tries.failed(who)
    return HTTPException(status_code=410 if used else 400, detail=_USED if used else _GONE)


@router.post("/get/peek")
def get_peek(body: CodeIn, request: Request) -> JSONResponse:
    who = _tries(request)
    try:
        out = app_links.peek(body.code, request.cookies.get(GET_COOKIE))
    except app_links.Used:
        raise _refused(who, used=True) from None
    except (app_links.Gone, *_NOT_READY):
        raise _refused(who) from None
    builds = [{k: b[k] for k in ("kind", "label", "bytes")} for b in desktop_app.builds()]
    mine = desktop_app.kind_from_agent(request.headers.get("user-agent", ""))
    return JSONResponse({**out, "builds": builds, "mine": mine}, headers=_NO_STORE)


@router.post("/get/take")
def get_take(body: TakeIn, request: Request) -> JSONResponse:
    who = _tries(request)
    try:
        out = app_links.take(body.code, body.got, address=who, name=body.name)
    except app_links.NeedName:
        raise HTTPException(status_code=422, detail="Your name, first") from None
    except app_links.NoBuild:
        raise HTTPException(status_code=404, detail="No app for that computer yet") from None
    except app_links.Used:
        raise _refused(who, used=True) from None
    except (app_links.Gone, *_NOT_READY):
        raise _refused(who) from None
    if "session" in out:  # this browser, signed in
        response = JSONResponse(me_payload(auth.resolve_token(out["session"])), headers=_NO_STORE)
        _set_cookie(response, out["session"])
        return response
    response = JSONResponse({"state": "taken", "got": body.got}, headers=_NO_STORE)
    response.set_cookie(
        GET_COOKIE,
        out["taker"],
        max_age=app_links.DOWNLOAD_MINUTES * 60 + 60,
        httponly=True,
        samesite="strict",
        secure=settings.app_env == "prod",
        path=_GET_PATH,
    )
    return response


@router.get("/get/state")
def get_state(request: Request) -> JSONResponse:
    secret = request.cookies.get(GET_COOKIE)
    try:
        out = app_links.state(secret) if secret else {"state": "none"}
    except _NOT_READY:
        out = {"state": "none"}
    return JSONResponse(out, headers=_NO_STORE)


@router.get("/get/download")
def get_download(request: Request) -> FileResponse:
    # only this app's own page starts it (a link or a frame on another site never does)
    if request.headers.get("sec-fetch-site", "") == "cross-site":
        raise HTTPException(status_code=403, detail="cross-site request refused")
    secret = request.cookies.get(GET_COOKIE)
    if not secret:
        raise HTTPException(status_code=403, detail=_GONE)
    try:
        kind, build, blob = app_links.download(
            secret, address=auth.request_address(request), origin=_origin(request)
        )
    except app_links.NoBuild:
        raise HTTPException(status_code=404, detail="No app for that computer yet") from None
    except (app_links.Gone, desktop_app.NotReady, *_NOT_READY):
        raise HTTPException(status_code=403, detail=_GONE) from None
    return _app_file(kind, build, blob)
