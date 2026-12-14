"""Authentication: opaque session tokens in the ``sn_session`` cookie.

* ``auth_sessions`` / ``magic_links`` / ``join_links`` are platform tables (no
  RLS, no app_user grants) and are only touched here, through ``admin_conn``.
  Only a SHA-256 of each token is stored.
* Join links: an owner's single-use invite (a new ``member`` of that
  workspace) and a person's own device code (signs that same account in on
  another device: eight characters to type, or ``/join#<code>`` to open;
  single use, 15 minutes, failed tries limited). ``add_member`` is the one
  door that adds a user to an existing tenant.
* ``provision()`` is the ONE tenant-minting door (used by signup and seed).
* ``current_session`` is the FastAPI dependency every tenant route uses.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import secrets
import threading
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request

from . import db
from .config import settings
from .session import Role, Session

COOKIE = "sn_session"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_hash(token: str) -> str:
    """How any token here is kept at rest (only this, never the token)."""
    return _hash(token)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "workspace"


# --- Provisioning -----------------------------------------------------------


def find_user(conn: db.AdminConn, email: str) -> dict[str, Any] | None:
    return db.query_one(
        conn,
        """
        SELECT u.id, u.tenant_id, u.email, u.name, u.role
        FROM users u WHERE u.email = %s
        """,
        (normalize_email(email),),
    )


def provision(
    conn: db.AdminConn, *, name: str, email: str, org_name: str | None = None
) -> tuple[dict[str, Any], bool]:
    """Create tenant + owner user + Inbox project + the owner's ``people`` row.

    Idempotent per email: an existing user is returned unchanged with
    ``created=False``. Returns ``(user_row, created)``.
    """
    email = normalize_email(email)
    existing = find_user(conn, email)
    if existing:
        return existing, False

    # a person's name is never the workspace's: unnamed, it is just "Workspace"
    org = (org_name or "").strip() or "Workspace"
    base = _slugify((org_name or "").strip() or email.split("@")[0])
    slug, n = base, 1
    while db.query_one(conn, "SELECT 1 AS x FROM tenants WHERE slug = %s", (slug,)):
        n += 1
        slug = f"{base}-{n}"

    tenant = db.query_one(
        conn, "INSERT INTO tenants (name, slug) VALUES (%s, %s) RETURNING id", (org, slug)
    )
    tid = tenant["id"]
    user = db.query_one(
        conn,
        """
        INSERT INTO users (tenant_id, email, name, role) VALUES (%s, %s, %s, 'owner')
        RETURNING id, tenant_id, email, name, role
        """,
        (tid, email, name.strip()),
    )
    db.execute(
        conn,
        """
        INSERT INTO people (tenant_id, name, kind, email, user_id)
        VALUES (%s, %s, 'human', %s, %s)
        """,
        (tid, name.strip() or email, email, user["id"]),
    )
    db.execute(
        conn,
        """
        INSERT INTO projects (tenant_id, key, name, goal, is_inbox)
        VALUES (%s, 'INBOX', 'Inbox', 'One-off tasks', true)
        """,
        (tid,),
    )
    return user, True


def workspaces_here(conn: db.AdminConn) -> list[dict[str, Any]]:
    """Every workspace on this install and who opens it (its first owner),
    most recently signed into first. Only for this machine's own person."""
    rows = db.query(
        conn,
        """
        SELECT DISTINCT ON (t.id) t.id, t.name, u.name AS person, t.created_at,
            (SELECT max(s.created_at) FROM auth_sessions s WHERE s.user_id = u.id) AS last_in
        FROM tenants t JOIN users u ON u.tenant_id = t.id AND u.role = 'owner'
        ORDER BY t.id, u.created_at, u.id
        """,
    )
    rows.sort(key=lambda r: (r["last_in"] or r["created_at"]), reverse=True)
    return [{"id": str(r["id"]), "name": r["name"], "person": r["person"]} for r in rows]


def workspace_owner(conn: db.AdminConn, tenant_id: UUID) -> dict[str, Any] | None:
    """The person who opens a workspace from this machine: its first owner."""
    return db.query_one(
        conn,
        """
        SELECT id, tenant_id, email, name, role FROM users
        WHERE tenant_id = %s AND role = 'owner' ORDER BY created_at, id LIMIT 1
        """,
        (tenant_id,),
    )


# --- Sessions ---------------------------------------------------------------


def create_session(user_id: UUID, tenant_id: UUID) -> str:
    """Mint a session token for a user and return the raw token (cookie value)."""
    with db.admin_conn() as conn:
        return session_in(conn, user_id, tenant_id)


def session_in(conn: db.AdminConn, user_id: UUID, tenant_id: UUID) -> str:
    """``create_session`` inside the caller's transaction (a sign-in that must
    stand or fall with the write that granted it). Returns the raw token."""
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(days=settings.session_ttl_days)
    db.execute(
        conn,
        "INSERT INTO auth_sessions (token_hash, user_id, tenant_id, expires_at) VALUES (%s, %s, %s, %s)",
        (_hash(token), user_id, tenant_id, expires),
    )
    return token


def resolve_token(token: str) -> Session | None:
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            SELECT u.id, u.tenant_id, u.role, u.name, u.email
            FROM auth_sessions s JOIN users u ON u.id = s.user_id AND u.tenant_id = s.tenant_id
            WHERE s.token_hash = %s AND s.expires_at > now()
            """,
            (_hash(token),),
        )
    if row is None:
        return None
    return Session(
        tenant_id=row["tenant_id"],
        user_id=row["id"],
        role=Role(row["role"]),
        name=row["name"],
        email=row["email"],
    )


def revoke_token(token: str) -> None:
    with db.admin_conn() as conn:
        db.execute(conn, "DELETE FROM auth_sessions WHERE token_hash = %s", (_hash(token),))


def token_from_request(request: Request) -> str | None:
    token = request.cookies.get(COOKIE)
    if token:
        return token
    # Non-browser clients (scripts, channels) may send the same token as a bearer.
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


_FORWARD_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")


def _is_loopback(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host.strip().strip('"').strip("[]"))
    except ValueError:
        return False
    # A dual-stack listener reports an IPv4 peer as ::ffff:127.0.0.1.
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def is_this_machine(request: Request) -> bool:
    """THE one answer to "is this request really from this machine?" — every
    dev-only convenience that trusts the local person (dev-login, the name-only
    start, instant signup, the unauthenticated dev tick) asks here.

    True only when the peer is loopback AND no forwarding header names anyone
    else. A proxy on this machine (the web dev server, a reverse proxy) makes
    every visitor's connection arrive from 127.0.0.1; it must pass the real
    address on (``X-Forwarded-For``; the web dev server does, ``xfwd``). Every
    hop of every such header has to be loopback; an unreadable one counts as
    someone else. A caller can only ever make this stricter by sending such a
    header, never looser."""
    host = request.client.host if request.client else ""
    # The in-process test client reports "testclient"; sockets give an IP.
    if host != "testclient" and not _is_loopback(host):
        return False
    for header in _FORWARD_HEADERS:
        raw = request.headers.get(header)
        if raw is None:
            continue
        hops = [h.strip() for h in raw.split(",")]
        if header == "forwarded":
            hops = re.findall(r"for=([^;,\s]+)", raw, re.I) or [""]
        if not all(_is_loopback(hop) for hop in hops):
            return False
    return True


def _is_trusted_proxy(host: str) -> bool:
    """A reverse proxy named in ``TRUSTED_PROXIES`` (an IP or a network)."""
    try:
        ip = ipaddress.ip_address(host.strip().strip('"').strip("[]"))
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    for entry in settings.trusted_proxy_list:
        try:
            if ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def _forwarded(request: Request) -> bool:
    return any(request.headers.get(h) is not None for h in _FORWARD_HEADERS)


def request_address(request: Request) -> str:
    """Who is asking: the peer, or — when the peer is a proxy on this machine or
    one named in ``TRUSTED_PROXIES`` — the address that proxy added last
    (earlier hops are the caller's own words)."""
    host = request.client.host if request.client else ""
    raw = request.headers.get("x-forwarded-for")
    if not raw or not (host == "testclient" or _is_loopback(host) or _is_trusted_proxy(host)):
        return host
    return raw.split(",")[-1].strip() or host


def nearby_address(request: Request) -> str:
    """``request_address`` for local-network decisions (device asks, the
    desktop app's same-computer tie), or '' when that cannot be known: the
    request came through a proxy that is not trusted to say who is behind it.
    Behind such a proxy every visitor would share the proxy's own (local)
    address, so nobody counts as nearby until the proxy is in TRUSTED_PROXIES."""
    host = request.client.host if request.client else ""
    trusted = host == "testclient" or _is_loopback(host) or _is_trusted_proxy(host)
    if _forwarded(request) and not trusted:
        return ""
    if _is_trusted_proxy(host) and not request.headers.get("x-forwarded-for"):
        return ""  # the proxy itself, not whoever it is passing on
    return request_address(request)


def current_session(request: Request) -> Session:
    """FastAPI dependency: the authenticated Session, or 401."""
    token = token_from_request(request)
    session = resolve_token(token) if token else None
    if session is None:
        raise HTTPException(status_code=401, detail="not signed in")
    return session


# --- Magic links (stub delivery: logged to stdout) --------------------------


def create_magic_link(
    email: str, signup: dict[str, Any] | None = None, join: dict[str, Any] | None = None
) -> str:
    """Store a single-use login token and return the link. Delivery is a stub:
    the caller prints it. ``signup`` ({name, org_name}) makes it a pending
    signup: nothing is created until the link is consumed (email proven).
    ``join`` ({link: <join link hash>, name}) is a pending join by invite, the
    same way: the member is added when this link is consumed."""
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(minutes=settings.magic_link_ttl_minutes)
    payload = db.Jsonb({"signup": signup}) if signup else None
    if join and not signup:
        payload = db.Jsonb({"join": join})
    with db.admin_conn() as conn:
        db.execute(
            conn,
            """
            INSERT INTO magic_links (token_hash, email, expires_at, payload)
            VALUES (%s, %s, %s, %s)
            """,
            (_hash(token), normalize_email(email), expires, payload),
        )
    return f"{settings.public_url.rstrip('/')}/api/auth/magic/{token}"


def consume_magic_link(token: str) -> dict[str, Any] | None:
    """Mark the link used and return its user, or None if invalid/expired/used
    or no user has that email. A pending-signup link provisions the tenant +
    owner now (an existing account for the email simply signs in). A pending
    JOIN (an invite whose email had to be proven first) adds the member now,
    consuming the invite; if the invite has gone meanwhile, nothing is
    created and the answer is None."""
    with db.admin_conn() as conn:
        link = db.query_one(
            conn,
            """
            UPDATE magic_links SET used_at = now()
            WHERE token_hash = %s AND used_at IS NULL AND expires_at > now()
            RETURNING email, payload
            """,
            (_hash(token),),
        )
        if link is None:
            return None
        user = find_user(conn, link["email"])
        signup = (link.get("payload") or {}).get("signup")
        if user is None and signup:
            user, _ = provision(
                conn,
                name=str(signup.get("name") or ""),
                email=link["email"],
                org_name=signup.get("org_name"),
            )
        join = (link.get("payload") or {}).get("join")
        if user is None and join:
            invite = _take_join_link(conn, str(join.get("link") or ""), hashed=True)
            if invite is None or invite["for_user_id"] is not None:
                return None
            user = add_member(
                conn, invite["tenant_id"], name=str(join.get("name") or ""), email=link["email"]
            )
        return user


# --- Join links: invite a person, sign in another device --------------------

LOCAL_DOMAIN = "local.invalid"  # reserved TLD: never deliverable, never someone's address


class JoinError(ValueError):
    """A join that cannot go ahead; the message is safe to show."""


def add_member(conn: db.AdminConn, tenant_id: UUID, *, name: str, email: str) -> dict[str, Any]:
    """Add a ``member`` user (+ their ``people`` row) to an existing tenant."""
    email = normalize_email(email)
    name = name.strip()
    if not name:
        raise JoinError("a name is required")
    if find_user(conn, email) is not None:
        raise JoinError("that address already has an account")
    user = db.query_one(
        conn,
        """
        INSERT INTO users (tenant_id, email, name, role) VALUES (%s, %s, %s, 'member')
        RETURNING id, tenant_id, email, name, role
        """,
        (tenant_id, email, name),
    )
    db.execute(
        conn,
        """
        INSERT INTO people (tenant_id, name, kind, email, user_id)
        VALUES (%s, %s, 'human', %s, %s)
        """,
        (tenant_id, name, None if email.endswith("@" + LOCAL_DOMAIN) else email, user["id"]),
    )
    return user


def member_local_address(name: str) -> str:
    """A generated sign-in address for a member who joined with a name alone
    (never deliverable; they come back with a device link)."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "member"
    return f"{slug}-{secrets.token_hex(4)}@{LOCAL_DOMAIN}"


def join_base() -> str:
    """Where another device opens a join link: this machine's numeric address
    when one is set (a .local name is not found by every device), else PUBLIC_URL."""
    return (settings.public_url_address or settings.public_url).rstrip("/")


def create_join_link(session: Session, *, device: bool) -> dict[str, Any]:
    """Mint a single-use join link. ``device=False``: an invite (the caller
    must be the owner; checked by the route) for one new member, opened at
    ``/join/<token>``. ``device=True``: a short code that signs the CALLER'S
    OWN account in elsewhere, typed there or opened as ``/join#<code>`` (a
    fragment: the code never reaches a server log). A person keeps at most
    ``DEVICE_CODES_LIVE`` live codes; a new one ends the oldest. Returns
    ``{id, link, path, expires_at}`` (+ ``code``); the secret is only here."""
    if session.user_id is None or session.is_agent:
        raise PermissionError("only a signed-in person makes join links")
    ttl = (
        timedelta(minutes=settings.device_link_ttl_minutes)
        if device
        else timedelta(days=settings.invite_ttl_days)
    )
    expires = datetime.now(UTC) + ttl
    with db.admin_conn() as conn:
        if device:
            db.execute(
                conn,
                """
                DELETE FROM join_links WHERE token_hash IN (
                    SELECT token_hash FROM join_links
                    WHERE tenant_id = %s AND for_user_id = %s AND used_at IS NULL
                      AND expires_at > now()
                    ORDER BY created_at DESC, token_hash OFFSET %s)
                """,
                (session.tenant_id, session.user_id, DEVICE_CODES_LIVE - 1),
            )
        while True:  # a code may repeat an old, used one: draw again
            secret = new_device_code() if device else secrets.token_urlsafe(32)
            row = db.query_one(
                conn,
                """
                INSERT INTO join_links (token_hash, tenant_id, created_by, for_user_id, expires_at)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (token_hash) DO NOTHING
                RETURNING token_hash
                """,
                (_hash(secret), session.tenant_id, session.user_id,
                 session.user_id if device else None, expires),
            )  # fmt: skip
            if row is not None:
                break
    if device:
        code = format_code(secret)
        path = f"/join#{code}"
    else:
        path = f"/join/{secret}"
    out = {
        "id": _hash(secret)[:16],
        "link": f"{join_base()}{path}",
        "path": path,
        "expires_at": expires.isoformat(),
    }
    if device:
        out["code"] = code
    return out


def pending_join_links(session: Session, *, device: bool) -> list[dict[str, Any]]:
    """Live (unused, unexpired) join links. ``device=True``: the caller's OWN
    device links. ``device=False``: the workspace's invites (the route lets
    only the owner ask). ``id`` is a prefix of the stored hash — enough to
    name a link, useless for opening one (the token itself is never kept)."""
    mine = "AND l.for_user_id = %s" if device else "AND l.for_user_id IS NULL"
    params: tuple = (session.tenant_id, session.user_id) if device else (session.tenant_id,)
    with db.admin_conn() as conn:
        rows = db.query(
            conn,
            f"""
            SELECT left(l.token_hash, 16) AS id, l.created_at, l.expires_at, u.name AS created_by
            FROM join_links l JOIN users u ON u.id = l.created_by AND u.tenant_id = l.tenant_id
            WHERE l.tenant_id = %s {mine} AND l.used_at IS NULL AND l.expires_at > now()
            ORDER BY l.created_at, l.token_hash
            """,
            params,
        )
    return [
        {
            "id": r["id"],
            "created_by": r["created_by"],
            "created_at": r["created_at"].isoformat(),
            "expires_at": r["expires_at"].isoformat(),
        }
        for r in rows
    ]


def cancel_join_link(session: Session, link_id: str, *, device: bool) -> bool:
    """Cancel one pending link (same scoping as ``pending_join_links``). The
    row is removed, so the link then fails exactly like a used one."""
    if not re.fullmatch(r"[0-9a-f]{16}", link_id):
        return False
    mine = "AND for_user_id = %s" if device else "AND for_user_id IS NULL"
    params: tuple = (session.tenant_id, link_id)
    if device:
        params += (session.user_id,)
    with db.admin_conn() as conn:
        n = db.execute(
            conn,
            f"DELETE FROM join_links WHERE tenant_id = %s AND left(token_hash, 16) = %s {mine} "
            "AND used_at IS NULL",
            params,
        )
    return n > 0


_LIVE_JOIN = "token_hash = %s AND used_at IS NULL AND expires_at > now()"


def join_link_tenant(token: str) -> UUID | None:
    """The workspace a live join link is for (without using it), or None."""
    digest = _hash(token)
    with db.admin_conn() as conn:  # auth lookup: whose link, before any tenant is known
        row = db.query_one(conn, f"SELECT token_hash, tenant_id FROM join_links WHERE {_LIVE_JOIN}",
                           (digest,))  # fmt: skip
    if row is None or not hmac.compare_digest(row["token_hash"], digest):
        return None
    return row["tenant_id"]


def peek_join_link(token: str) -> dict[str, Any] | None:
    """What a live link is for, WITHOUT using it (the join screen asks first):
    ``{kind: invite|device, workspace, name}``. None if unknown/used/expired."""
    digest = _hash(token)
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            f"""
            SELECT l.token_hash, l.for_user_id, t.name AS workspace, u.name AS user_name
            FROM join_links l JOIN tenants t ON t.id = l.tenant_id
            LEFT JOIN users u ON u.id = l.for_user_id AND u.tenant_id = l.tenant_id
            WHERE l.{_LIVE_JOIN}
            """,
            (digest,),
        )
    if row is None or not hmac.compare_digest(row["token_hash"], digest):
        return None
    device = row["for_user_id"] is not None
    return {
        "kind": "device" if device else "invite",
        "workspace": row["workspace"],
        "name": row["user_name"] if device else None,
    }


def _take_join_link(conn: db.AdminConn, token: str, *, hashed: bool = False) -> dict | None:
    """Atomically mark a live link used (single use: a second taker gets None).
    Runs in the caller's transaction, so a join that then fails un-uses it."""
    digest = token if hashed else _hash(token)
    row = db.query_one(
        conn,
        f"UPDATE join_links SET used_at = now() WHERE {_LIVE_JOIN} "
        "RETURNING token_hash, tenant_id, for_user_id",
        (digest,),
    )
    if row is None or not hmac.compare_digest(row["token_hash"], digest):
        return None
    return row


def consume_join_link(
    token: str, *, name: str | None = None, email: str | None = None
) -> dict[str, Any] | None:
    """Use a join link and return the user to sign in, or None if the link is
    unknown, used or expired. A device link returns its own user. An invite
    creates a member from ``name`` and ``email`` (the caller decides whether
    an email is needed and proven); ``JoinError`` leaves the link unused."""
    with db.admin_conn() as conn:
        link = _take_join_link(conn, token)
        if link is None:
            return None
        if link["for_user_id"] is not None:
            return db.query_one(
                conn,
                "SELECT id, tenant_id, email, name, role FROM users "
                "WHERE id = %s AND tenant_id = %s",
                (link["for_user_id"], link["tenant_id"]),
            )
        if not (name or "").strip():
            raise JoinError("a name is required")
        return add_member(
            conn, link["tenant_id"], name=name, email=email or member_local_address(name)
        )


def join_link_hash(token: str) -> str:
    """The stored form of a join token (to carry a pending join on a magic link)."""
    return _hash(token)


# --- Device codes: your own account, on another device ------------------------

# No 0/O or 1/I/L: a code is read off one screen and typed on another.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LEN = 8  # 31^8 ≈ 8.5e11; with CodeTries, guessing one live code is hopeless
DEVICE_CODES_LIVE = 3


def new_device_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


def format_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


def normalize_code(raw: str) -> str | None:
    """``k7qm 3txp`` / ``K7QM-3TXP`` → ``K7QM3TXP``; None if it cannot be a code."""
    code = re.sub(r"[\s-]+", "", raw or "").upper()
    if len(code) != CODE_LEN or any(c not in CODE_ALPHABET for c in code):
        return None
    return code


def consume_device_code(raw: str) -> dict[str, Any] | None:
    """Use a live device code and return the user it signs in, or None. Only a
    device code (never an invite) is taken here, and only once."""
    code = normalize_code(raw)
    if code is None:
        return None
    digest = _hash(code)
    with db.admin_conn() as conn:
        link = db.query_one(
            conn,
            f"UPDATE join_links SET used_at = now() WHERE {_LIVE_JOIN} AND for_user_id IS NOT NULL "
            "RETURNING token_hash, tenant_id, for_user_id",
            (digest,),
        )
        if link is None or not hmac.compare_digest(link["token_hash"], digest):
            return None
        return db.query_one(
            conn,
            "SELECT id, tenant_id, email, name, role FROM users WHERE id = %s AND tenant_id = %s",
            (link["for_user_id"], link["tenant_id"]),
        )


class CodeTries:
    """Failed code tries in a sliding window, per address and in all: past
    either limit every try is refused until old ones age out. In memory, per
    API process (one process serves the app)."""

    def __init__(self, *, window_s: float = 900, per_address: int = 10, in_all: int = 50):
        self.window_s, self.per_address, self.in_all = window_s, per_address, in_all
        self._lock = threading.Lock()
        self._fails: deque[tuple[float, str]] = deque()

    def _trim(self, now: float) -> None:
        while self._fails and self._fails[0][0] <= now - self.window_s:
            self._fails.popleft()

    def blocked(self, address: str) -> bool:
        with self._lock:
            self._trim(time.monotonic())
            if len(self._fails) >= self.in_all:
                return True
            return sum(1 for _, a in self._fails if a == address) >= self.per_address

    def failed(self, address: str) -> None:
        with self._lock:
            self._fails.append((time.monotonic(), address))

    def clear(self) -> None:
        with self._lock:
            self._fails.clear()


code_tries = CodeTries()
