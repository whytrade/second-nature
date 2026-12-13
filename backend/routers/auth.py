"""/api/auth — signup (the one tenant-minting door), dev-login, magic link, me, logout.

``GET /auth/mode`` → ``{local_owner, this_machine, mail}`` (+ ``workspaces`` for this
machine's own person): whether THIS caller may start with a name alone
(``LOCAL_OWNER``, never on a server, loopback only) and the workspaces it may
open; whether a sign-in link can be emailed at all. Another device with no
mail signs in with a device code (``POST /auth/code``) made on a device that
is already in."""

from __future__ import annotations

import html
import logging
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from .. import auth, auth_delivery, db, reach, workspace_logo
from ..config import settings
from ..session import Role, Session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class SignupIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # Omitted only for a name-only start (see ``local_owner``); otherwise required.
    email: str | None = Field(default=None, pattern=EMAIL, max_length=320)
    org_name: str | None = Field(default=None, max_length=200)


class EmailIn(BaseModel):
    email: str = Field(pattern=EMAIL, max_length=320)


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        auth.COOKIE,
        token,
        max_age=settings.session_ttl_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.app_env == "prod",
        path="/",
    )


def me_payload(session: Session) -> dict:
    with db.tenant_conn(session) as conn:
        user = db.query_one(
            conn, "SELECT id, name, email, role, color FROM users WHERE id = %s", (session.user_id,)
        )
        tenant = db.query_one(
            conn,
            "SELECT id, name, color, onboarded_at FROM tenants WHERE id = %s",
            (session.tenant_id,),
        )
        logo = workspace_logo.version(conn)
    return {
        "user": {
            "id": str(user["id"]),
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "color": user["color"],
        },
        "tenant": {
            "id": str(tenant["id"]),
            "name": tenant["name"],
            "color": tenant["color"],
            "logo": logo,
            "onboarded": tenant["onboarded_at"] is not None,
        },
    }


def _login(response: Response, user: dict) -> dict:
    token = auth.create_session(user["id"], user["tenant_id"])
    _set_cookie(response, token)
    session = auth.resolve_token(token)
    return me_payload(session)


def _send_link(email: str, link: str) -> None:
    # log (default) | SMTP | the person's linked chat — see backend/auth_delivery.py;
    # sent off the request, by one sender thread
    auth_delivery.send_later(auth.normalize_email(email), link)


class LinkLimits:
    """Sign-in links asked for, in a sliding window, per address and per email:
    past either limit no link is made or sent until old asks age out. Keeps a
    stranger from filling someone's inbox, or the mail server's queue, from one
    place. In memory, per API process (one process serves the app)."""

    def __init__(self, *, window_s: float = 900, per_address: int = 20, per_email: int = 5):
        self.window_s, self.per_address, self.per_email = window_s, per_address, per_email
        self._lock = threading.Lock()
        self._asks: deque[tuple[float, str, str]] = deque()

    def allow(self, address: str, email: str) -> bool:
        """Count this ask when it is within both limits; False otherwise."""
        now = time.monotonic()
        with self._lock:
            while self._asks and self._asks[0][0] <= now - self.window_s:
                self._asks.popleft()
            if sum(1 for _, a, _ in self._asks if a == address) >= self.per_address:
                return False
            if sum(1 for _, _, e in self._asks if e == email) >= self.per_email:
                return False
            self._asks.append((now, address, email))
            return True

    def clear(self) -> None:
        with self._lock:
            self._asks.clear()


link_limits = LinkLimits()


def _may_send_link(request: Request, email: str) -> None:
    if not link_limits.allow(auth.request_address(request), auth.normalize_email(email)):
        raise HTTPException(status_code=429, detail="Too many sign-in links. Wait a few minutes.",
                            headers={"Retry-After": "300"})  # fmt: skip


LOCAL_DOMAIN = auth.LOCAL_DOMAIN  # reserved TLD: never deliverable, never someone's address
def local_owner(request: Request) -> bool:
    """True when this caller may start with a name alone: the operator allows
    it (``LOCAL_OWNER``; never in prod) and the request really is from this
    machine (``auth.is_this_machine``: loopback peer, nobody else forwarded)."""
    return settings.local_owner_allowed and auth.is_this_machine(request)


def local_address(name: str) -> str:
    """The generated sign-in address of a name-only owner. Always a new one:
    two people may share a name, and a workspace is never found by name (this
    machine's person opens an existing one from the list instead)."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "owner"
    return f"{slug}-{secrets.token_hex(4)}@{LOCAL_DOMAIN}"


@router.get("/mode")
def mode(request: Request) -> dict:
    here = local_owner(request)
    out: dict = {
        "local_owner": here,
        "this_machine": auth.is_this_machine(request),
        "mail": auth_delivery.sends_mail(),
    }
    if here and reach.switchable():
        out["can_place"] = True  # where it runs can be chosen as the workspace is made
    if here:
        with db.admin_conn() as conn:
            out["workspaces"] = auth.workspaces_here(conn)
    return out


# --- Where it runs: This computer / This network (backend/reach.py) -----------------


class ReachIn(BaseModel):
    place: Literal["computer", "network"]


def may_move_reach(request: Request, session: Session) -> bool:
    """Who may change where it runs: the owner, in person (no agent key, no
    linked folder), at this computer (the same check as the name-only start).
    Another device can never open the server wider or shut it."""
    return (
        session.role == Role.OWNER
        and session.key_id is None
        and session.link_id is None
        and auth.is_this_machine(request)
    )


@router.post("/reach")
def set_reach(body: ReachIn, request: Request, session: Session = Depends(auth.current_session)) -> dict:
    """Keep the choice and follow it at once: the same answer as ``GET /auth/address``."""
    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site request refused")
    if not may_move_reach(request, session):
        raise HTTPException(status_code=403, detail="Change it on the computer it runs on")
    try:
        reach.choose(body.place)
    except PermissionError:
        raise HTTPException(status_code=409, detail="It is not changed from the app here") from None
    log.info("where it runs: %s (by %s)", body.place, session.user_id)
    return {**reach.facts(may_change=True), "address": auth.join_base()}


@router.post("/open/{workspace_id}")
def open_workspace(workspace_id: UUID, request: Request, response: Response) -> dict:
    """This machine's own person opens a workspace from the list (not on a
    server; loopback only: the same trust as the name-only start). Anyone else: 404."""
    if not local_owner(request) or _cross_site(request):
        raise HTTPException(status_code=404, detail="not found")
    with db.admin_conn() as conn:
        user = auth.workspace_owner(conn, workspace_id)
    if user is None:
        raise HTTPException(status_code=404, detail="not found")
    return _login(response, user)


@router.post("/signup")
def signup(body: SignupIn, request: Request, response: Response) -> dict:
    if body.email is None:
        # Name-only: this machine's own person, never on a server. Everyone else
        # (prod, a remote caller, the flag off) must give an email, as before.
        # A new name always makes a new workspace.
        if not local_owner(request):
            raise HTTPException(status_code=422, detail="email is required")
        with db.admin_conn() as conn:
            user, _ = auth.provision(
                conn, name=body.name, email=local_address(body.name), org_name=body.org_name
            )
        return _login(response, user)
    if not settings.is_dev or not auth.is_this_machine(request):
        # Outside dev/test — and in dev for anyone who is not this machine's
        # own person (the app opened to the network) — nothing is created and
        # nobody is signed in until the email is proven: the
        # pending signup rides on a magic link and the tenant is minted when
        # the link is consumed. Same answer whether or not the email has an
        # account (no disclosure, no pre-claiming someone else's address).
        signup_payload = {"name": body.name.strip(), "org_name": body.org_name}
        _may_send_link(request, body.email)
        _send_link(body.email, auth.create_magic_link(body.email, signup=signup_payload))
        return {"sent": True}
    # dev/test, on this machine: instant, idempotent per email.
    with db.admin_conn() as conn:
        user, _ = auth.provision(conn, name=body.name, email=body.email, org_name=body.org_name)
    return _login(response, user)


@router.post("/dev-login")
def dev_login(body: EmailIn, request: Request, response: Response) -> dict:
    if not settings.is_dev or not auth.is_this_machine(request):
        raise HTTPException(status_code=404, detail="not found")
    with db.admin_conn() as conn:
        user = auth.find_user(conn, body.email)
    if user is None:
        raise HTTPException(status_code=404, detail="no user with that email")
    return _login(response, user)


@router.post("/magic-link")
def magic_link(body: EmailIn, request: Request) -> dict:
    # Always {sent:true}: whether the email has an account is not disclosed.
    _may_send_link(request, body.email)
    _send_link(body.email, auth.create_magic_link(body.email))
    return {"sent": True}


# same-origin (not no-referrer): a no-referrer page would send `Origin: null`
# on its own form POST, which the cross-site check refuses.
_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "same-origin"}

PREVIEW_PNG = Path(__file__).resolve().parent.parent / "static" / "link-preview.png"

# The same page for every token (valid, used, expired, made up): it names the
# instance, never an account, and says nothing about the token. Link
# previewers read the Open Graph / Twitter tags; the image is one static card.
_CONFIRM_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{name}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:image" content="{image}">
<meta property="og:image:type" content="image/png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="A sign-in card with one button">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{desc}">
<meta name="twitter:image" content="{image}">
<meta name="theme-color" content="#1c1c1e" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#f4f4f5" media="(prefers-color-scheme: light)">
<style>
:root{{color-scheme:dark;--bg:#1c1c1e;--panel:#242426;--text:#ececee;--text-3:#9c9ca3;
--border:rgba(255,255,255,.07);--accent:#5161e6;--accent-hover:#6b7af3;--ring:rgba(91,108,240,.6)}}
@media (prefers-color-scheme: light){{:root{{color-scheme:light;--bg:#f4f4f5;--panel:#fff;
--text:#161618;--text-3:#67676f;--border:rgba(20,20,30,.08);--accent:#4c5ce0;
--accent-hover:#4050d2;--ring:rgba(76,92,224,.42)}}}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:var(--bg);
color:var(--text);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,Roboto,
"Helvetica Neue",Arial,sans-serif}}
main{{width:100%;max-width:360px;background:var(--panel);border-radius:8px;padding:28px;
box-shadow:0 0 0 1px var(--border)}}
h1{{font-size:18px;font-weight:600;margin:0 0 6px}}
p{{margin:0 0 22px;color:var(--text-3);font-size:14px}}
button{{width:100%;font:inherit;font-weight:600;padding:11px 16px;border:0;border-radius:6px;
background:var(--accent);color:#fff;cursor:pointer;transition:background .15s}}
button:hover{{background:var(--accent-hover)}}
button:focus-visible{{outline:3px solid var(--ring);outline-offset:2px}}
</style></head>
<body><main><h1>{title}</h1><p>{desc}</p>
<form method="post" action="/api/auth/magic/{token}"><button type="submit">Sign in</button></form>
</main></body></html>"""


def _confirm_page(token: str) -> str:
    name = auth_delivery.instance_name()
    return _CONFIRM_PAGE.format(
        title=html.escape(f"Sign in to {name}"),
        name=html.escape(name),
        desc=html.escape("The link works once and expires soon."),
        image=html.escape(f"{settings.public_url.rstrip('/')}/api/auth/preview.png"),
        token=token,  # already matched [A-Za-z0-9_-]
    )


@router.get("/preview.png")
def preview_png() -> FileResponse:
    """The link-preview card: one static PNG, the same for every link."""
    return FileResponse(PREVIEW_PNG, media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})  # fmt: skip


@router.get("/magic/{token}", response_class=HTMLResponse)
def magic_confirm(token: str) -> HTMLResponse:
    """Does NOT consume the link: mail scanners that prefetch links cannot burn
    it, and a GET (img tag, link) cannot sign anyone in. One button POSTs it."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        raise HTTPException(status_code=400, detail="link invalid, expired or already used")
    return HTMLResponse(_confirm_page(token), headers=_NO_STORE)


def _cross_site(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin or origin == "null":
        return origin == "null"
    allowed = {urlsplit(settings.public_url).netloc, request.headers.get("host", "")}
    return urlsplit(origin).netloc not in allowed


@router.post("/magic/{token}")
def magic(token: str, request: Request) -> Response:
    """Consume the link and sign in. JSON (``Accept: application/json``) for
    API clients; otherwise 303 → ``/``. Cross-site posts are refused (login CSRF)."""
    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site sign-in refused")
    user = auth.consume_magic_link(token)
    if user is None:
        raise HTTPException(status_code=400, detail="link invalid, expired or already used")
    token = auth.create_session(user["id"], user["tenant_id"])
    response: Response
    if "application/json" in request.headers.get("accept", ""):
        response = JSONResponse(me_payload(auth.resolve_token(token)), headers=_NO_STORE)
    else:
        response = RedirectResponse("/", status_code=303, headers=_NO_STORE)
    _set_cookie(response, token)
    return response


# --- Join links: an invited person, or your own second device ------------------

_GONE = "link invalid, expired or already used"
_TOKEN = r"[A-Za-z0-9_-]{16,128}"


class JoinIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, pattern=EMAIL, max_length=320)


def join_needs_email() -> bool:
    """Whether a NEW member must give an email: yes unless this is a name-only
    local install (``LOCAL_OWNER``, dev/test only — the same switch as the
    name-only start). The loopback condition of ``local_owner`` is about
    strangers minting workspaces; here the owner's invite is the permission."""
    return not settings.local_owner_allowed


@router.post("/device-link")
def device_link(session: Session = Depends(auth.current_session)) -> dict:
    """A short-lived, single-use code that signs the caller's OWN account in
    on another device: ``{code, link, path, expires_at, id}``."""
    return auth.create_join_link(session, device=True)


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)  # anything else is a failed try too


@router.post("/code")
def use_code(body: CodeIn, request: Request) -> Response:
    """Sign in on this device with a device code. The code travels in the
    body only (never a path, so never an access log). Failed tries are
    counted per address and in all; past the limit every try is refused for
    a while. Cross-site posts are refused (login CSRF)."""
    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site sign-in refused")
    who = auth.request_address(request)
    if auth.code_tries.blocked(who):
        raise HTTPException(status_code=429, detail="Too many tries. Wait a few minutes.")
    user = auth.consume_device_code(body.code)
    if user is None:
        auth.code_tries.failed(who)
        raise HTTPException(status_code=400, detail="That code does not work")
    session_token = auth.create_session(user["id"], user["tenant_id"])
    response = JSONResponse(me_payload(auth.resolve_token(session_token)), headers=_NO_STORE)
    _set_cookie(response, session_token)
    return response


@router.get("/device-links")
def device_links(session: Session = Depends(auth.current_session)) -> dict:
    """The caller's own device links that are still waiting to be used."""
    return {"links": auth.pending_join_links(session, device=True)}


@router.post("/device-links/{link_id}/cancel")
def cancel_device_link(link_id: str, session: Session = Depends(auth.current_session)) -> dict:
    if not auth.cancel_join_link(session, link_id, device=True):
        raise HTTPException(status_code=404, detail="no such link")
    return {"links": auth.pending_join_links(session, device=True)}


@router.get("/join/{token}")
def join_peek(token: str) -> JSONResponse:
    """What the link is for. Reading it does NOT use it (link previews and
    prefetchers cannot burn it); only the POST below does."""
    info = auth.peek_join_link(token) if re.fullmatch(_TOKEN, token) else None
    if info is None:
        raise HTTPException(status_code=400, detail=_GONE)
    needs_email = info["kind"] == "invite" and join_needs_email()
    return JSONResponse({**info, "needs_email": needs_email}, headers=_NO_STORE)


@router.post("/join/{token}")
def join(token: str, body: JoinIn, request: Request) -> Response:
    """Use the link and sign in. An invite makes a ``member`` of that
    workspace from a name (plus an email where sign-in needs one); a device
    link signs its own account in. Outside dev/test (and in dev for a
    caller who is not this machine) a new member's email is proven first: the invite stays unused and a sign-in link is sent that
    completes the join. Cross-site posts are refused (login CSRF)."""
    if _cross_site(request):
        raise HTTPException(status_code=403, detail="cross-site sign-in refused")
    info = auth.peek_join_link(token) if re.fullmatch(_TOKEN, token) else None
    if info is None:
        raise HTTPException(status_code=400, detail=_GONE)
    name, email = (body.name or "").strip(), None
    if info["kind"] == "invite":
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        if join_needs_email():
            if body.email is None:
                raise HTTPException(status_code=422, detail="email is required")
            email = body.email
            if not settings.is_dev or not auth.is_this_machine(request):
                # Same answer whether or not the address has an account.
                pending = {"link": auth.join_link_hash(token), "name": name}
                _may_send_link(request, email)
                _send_link(email, auth.create_magic_link(email, join=pending))
                return JSONResponse({"sent": True}, headers=_NO_STORE)
    try:
        user = auth.consume_join_link(token, name=name, email=email)
    except auth.JoinError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if user is None:
        raise HTTPException(status_code=400, detail=_GONE)
    session_token = auth.create_session(user["id"], user["tenant_id"])
    response = JSONResponse(me_payload(auth.resolve_token(session_token)), headers=_NO_STORE)
    _set_cookie(response, session_token)
    return response


@router.get("/me")
def me(session: Session = Depends(auth.current_session)) -> dict:
    return me_payload(session)


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    token = auth.token_from_request(request)
    if token:
        auth.revoke_token(token)
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}
