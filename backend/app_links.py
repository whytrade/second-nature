"""A link that brings another computer in: the maker's own, or someone else's.

A signed-in person makes a link in "Another device" and hands it on by any
means. Opened in a browser on the other computer, it knows what kind of
computer that is and offers the right app; **Download** gets it already tied
(``desktop_app``: the tie rides in the file's name, or, for a Mac, the address
that downloaded it), so the app is in when it first opens. Where there is no
app (a phone), **Continue** signs that browser in. Nobody has to be at the
first computer: the link is the permission.

* **Two kinds.** ``me``: the maker's own other device, signed in as the maker,
  ``LINK_MINUTES`` (15). ``someone`` (the owner only): a new person, who gives
  a name once there and arrives as a ``member``; it lasts as long as an invite
  (``INVITE_TTL_DAYS``), as it may be opened much later.
* **What keeps it safe.** The code rides after ``#`` (never in a server log)
  and goes to the server in request bodies only; it is kept as its SHA-256.
  Single use: the first computer to complete it uses it up, and any later try
  gets "This link was already used". Wrong, used and expired codes are counted
  per address and in all (``link_tries``); past the limit every try is refused
  for a while. The maker can cancel a link before it is used, and sees it used
  afterwards as a fact (``joined``), with **Remove**: the tie ends and what it
  signed in is signed out (a person: everywhere).
* **One computer per link.** Using a link gives one thing: an app of one kind
  to the browser that used it (its own secret, a cookie on ``/api/app/get``
  only) from the address that used it, or one browser sign-in. That browser may
  download again for ``DOWNLOAD_MINUTES`` (a broken download); each download
  ends the tie the one before made, and once a tie has signed a computer in,
  the link gives no more. It never makes another link, code or invite.

``app_links`` is a tenant table (RLS). A code's or a taker's hash is looked up
with ``admin_conn`` only to find whose link it is; writes run on the maker's
tenant connection (a new member is added through ``auth.add_member``, the one
door for that).
"""

from __future__ import annotations

import hmac
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from . import auth, db, desktop_app, device_asks
from .config import settings
from .session import Role, Session

LINK_MINUTES = 15  # your own other device
LINKS_LIVE = 10  # unused links a person keeps per kind; a new one ends the oldest
DOWNLOAD_MINUTES = 10  # after use, the browser that used it may download again
JOINED_HOURS = 24  # how long a use waits to be said to its maker
BROWSER = ("phone", "tablet", "computer")  # a browser sign-in, by what the device is

link_tries = auth.CodeTries()


class Gone(Exception):
    """No live link fits (unknown, expired, cancelled)."""


class Used(Exception):
    """The link was already used."""


class NoBuild(Exception):
    """No app of that kind on this server."""


class NeedName(Exception):
    """A link for someone needs their name."""


def _life(for_whom: str) -> timedelta:
    if for_whom == "someone":
        return timedelta(days=settings.invite_ttl_days)
    return timedelta(minutes=LINK_MINUTES)


def _address(address: str) -> str | None:
    ip = device_asks._ip(address or "")
    return str(ip) if ip is not None else None


# --- the person who makes it --------------------------------------------------------------


def create(session: Session, *, for_whom: str = "me") -> dict[str, Any]:
    """A new link: ``{id, code, path, link, expires_at, for_whom}``. The code is
    only here (kept as its hash). A link for someone else is the owner's to make."""
    if not desktop_app.is_person(session):
        raise PermissionError("only a signed-in person makes a link")
    if for_whom not in ("me", "someone"):
        raise ValueError(for_whom)
    if for_whom == "someone" and session.role != Role.OWNER:
        raise PermissionError("only the owner brings someone in")
    with db.tenant_conn(session) as conn:
        db.execute(
            conn,
            "DELETE FROM app_links WHERE expires_at < now() - interval '8 days' "
            "AND (used_at IS NULL OR used_at < now() - interval '8 days')",
        )
        db.execute(
            conn,
            """
            UPDATE app_links SET expires_at = now() WHERE id IN (
                SELECT id FROM app_links
                WHERE user_id = %s AND for_whom = %s AND used_at IS NULL AND expires_at > now()
                ORDER BY created_at DESC, id OFFSET %s)
            """,
            (session.user_id, for_whom, LINKS_LIVE - 1),
        )
        while True:  # a code may repeat one kept a while: draw again
            code = auth.new_device_code()
            row = db.query_one(
                conn,
                """
                INSERT INTO app_links (tenant_id, user_id, code_hash, for_whom, expires_at)
                VALUES (%s, %s, %s, %s, now() + %s) ON CONFLICT (code_hash) DO NOTHING
                RETURNING id, expires_at
                """,
                (session.tenant_id, session.user_id, auth.token_hash(code), for_whom,
                 _life(for_whom)),
            )  # fmt: skip
            if row is not None:
                break
    shown = auth.format_code(code)
    path = f"/get#{shown}"
    return {
        "id": str(row["id"]),
        "code": shown,
        "path": path,
        "link": f"{auth.join_base()}{path}",
        "expires_at": row["expires_at"].isoformat(),
        "for_whom": for_whom,
    }


_JOINED = """
    SELECT l.id, l.for_whom, l.got, l.used_at, u.name
    FROM app_links l LEFT JOIN users u ON u.id = l.joined_user_id AND u.tenant_id = l.tenant_id
"""


def _joined(row: dict) -> dict[str, Any]:
    """A use, as the maker's screen says it: who (a person's name) and what."""
    got = row["got"]
    label = desktop_app.KINDS[got][0] if got in desktop_app.KINDS else got
    return {"id": str(row["id"]), "for_whom": row["for_whom"], "name": row["name"],
            "got": got, "label": label, "app": got in desktop_app.KINDS}  # fmt: skip


def status(session: Session, link_id: UUID) -> dict[str, Any]:
    """One of this person's links: ``{live, expires_at, joined}`` (``joined``:
    the use, once it is used)."""
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn,
            """
            SELECT l.id, l.for_whom, l.got, l.used_at, l.expires_at, u.name,
                   l.expires_at > now() AND l.used_at IS NULL AS live
            FROM app_links l LEFT JOIN users u ON u.id = l.joined_user_id AND u.tenant_id = l.tenant_id
            WHERE l.id = %s AND l.user_id = %s
            """,
            (link_id, session.user_id),
        )
    if row is None:
        return {"live": False, "expires_at": None, "joined": None}
    return {
        "live": bool(row["live"]),
        "expires_at": row["expires_at"].isoformat(),
        "joined": _joined(row) if row["used_at"] else None,
    }


def cancel(session: Session, link_id: UUID) -> bool:
    """End one of this person's links before it is used."""
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn,
            "UPDATE app_links SET expires_at = now() WHERE id = %s AND user_id = %s "
            "AND used_at IS NULL AND expires_at > now() RETURNING id",
            (link_id, session.user_id),
        )
    return row is not None


def joined(session: Session) -> list[dict[str, Any]]:
    """This person's links used lately and not yet said on any of their screens."""
    with db.tenant_conn(session) as conn:
        rows = db.query(
            conn,
            _JOINED + " WHERE l.user_id = %s AND l.used_at > now() - %s AND l.told_at IS NULL "
            "AND l.removed_at IS NULL ORDER BY l.used_at, l.id",
            (session.user_id, timedelta(hours=JOINED_HOURS)),
        )
    return [_joined(r) for r in rows]


def told(session: Session, link_id: UUID) -> bool:
    """A screen of the maker's has said this use."""
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn,
            "UPDATE app_links SET told_at = coalesce(told_at, now()) WHERE id = %s AND user_id = %s "
            "AND used_at IS NOT NULL RETURNING id",
            (link_id, session.user_id),
        )
    return row is not None


def remove(session: Session, link_id: UUID) -> bool:
    """Take back what a used link let in, at once: its tie ends, the sign-in it
    made ends, and a person it brought in is signed out everywhere."""
    if not desktop_app.is_person(session):
        raise PermissionError("only a signed-in person removes")
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn,
            """
            UPDATE app_links SET removed_at = coalesce(removed_at, now()), told_at = coalesce(told_at, now())
            WHERE id = %s AND user_id = %s AND used_at IS NOT NULL
            RETURNING tenant_id, tie_hash, session_hash, joined_user_id
            """,
            (link_id, session.user_id),
        )
    if row is None:
        return False
    if row["tie_hash"]:
        desktop_app.end_tie(row["tie_hash"], sign_out=True)
    if row["session_hash"]:
        desktop_app.end_session(row["session_hash"])
    if row["joined_user_id"]:
        sign_out_person(session, row["joined_user_id"])
    return True


def sign_out_person(session: Session, user_id: UUID) -> None:
    """Sign a person of this workspace out everywhere, links they made included."""
    with db.tenant_conn(session) as conn:
        db.execute(
            conn,
            "UPDATE app_links SET expires_at = least(expires_at, now()) "
            "WHERE user_id = %s AND used_at IS NULL",
            (user_id,),
        )
    desktop_app.sign_out_person(session.tenant_id, user_id)


# --- the other computer -------------------------------------------------------------------

_WHOSE = """
    SELECT l.id, l.code_hash, l.taker_hash, l.tenant_id, l.user_id, l.for_whom, l.got,
           l.address, l.joined_user_id, l.removed_at,
           l.used_at IS NOT NULL AS used, l.expires_at > now() AS live,
           u.role, u.name, u.email, t.name AS workspace
    FROM app_links l
    JOIN users u ON u.id = l.user_id AND u.tenant_id = l.tenant_id
    JOIN tenants t ON t.id = l.tenant_id
"""


def _by_code(raw: str) -> dict | None:
    code = auth.normalize_code(raw)
    if code is None:
        return None
    digest = auth.token_hash(code)
    with db.admin_conn() as conn:  # auth lookup: whose link, before any tenant is known
        row = db.query_one(conn, _WHOSE + " WHERE l.code_hash = %s", (digest,))
    if row is None or not hmac.compare_digest(row["code_hash"], digest):
        return None
    return row


def _maker(row: dict) -> Session:
    return Session(tenant_id=row["tenant_id"], user_id=row["user_id"], role=Role(row["role"]),
                   name=row["name"], email=row["email"])  # fmt: skip


def _subject(row: dict) -> Session | None:
    """Who the link brings in: the maker, or the person it made."""
    if row["for_whom"] == "me":
        return _maker(row)
    if row["joined_user_id"] is None:
        return None
    with db.admin_conn() as conn:  # auth lookup: the member this link made
        user = db.query_one(
            conn,
            "SELECT id, tenant_id, role, name, email FROM users WHERE id = %s AND tenant_id = %s",
            (row["joined_user_id"], row["tenant_id"]),
        )
    if user is None:
        return None
    return Session(tenant_id=user["tenant_id"], user_id=user["id"], role=Role(user["role"]),
                   name=user["name"], email=user["email"])  # fmt: skip


def _mine(row: dict, secret: str | None) -> bool:
    return bool(
        secret
        and row.get("taker_hash")
        and hmac.compare_digest(row["taker_hash"], auth.token_hash(secret))
    )


def peek(code: str, secret: str | None) -> dict[str, Any]:
    """What a link opens, without using it: ``{workspace, for_whom, taken}``
    (``taken``: where this browser's own use of it stands, or None). Raises
    ``Gone`` (unknown, expired, cancelled) or ``Used``."""
    row = _by_code(code)
    if row is None:
        raise Gone
    if _mine(row, secret):
        return {"workspace": row["workspace"], "for_whom": row["for_whom"], "taken": state(secret or "")}
    if row["used"]:
        raise Used
    if not row["live"]:
        raise Gone
    return {"workspace": row["workspace"], "for_whom": row["for_whom"], "taken": None}


def take(code: str, got: str, *, address: str, name: str = "") -> dict[str, Any]:
    """Use a link, once: for an app (``got`` a kind of computer) the browser gets
    a secret to download it with; for a browser (``got`` phone | tablet |
    computer) a sign-in. Returns ``{taker}`` or ``{session}`` (the raw values,
    for this browser's cookies only). Raises ``Gone``, ``Used``, ``NoBuild``,
    ``NeedName``."""
    app = got in desktop_app.KINDS
    if not app and got not in BROWSER:
        raise Gone
    row = _by_code(code)
    if row is None:
        raise Gone
    if row["used"]:
        raise Used
    if not row["live"]:
        raise Gone
    if app and desktop_app.build_of(got) is None:
        raise NoBuild
    name = desktop_app.clean_name(name)
    if row["for_whom"] == "someone" and not name:
        raise NeedName
    taker = secrets.token_urlsafe(32) if app else None
    with db.tenant_conn(_maker(row)) as conn:
        used = db.query_one(
            conn,
            """
            UPDATE app_links SET used_at = now(), got = %s, address = %s, taker_hash = %s
            WHERE id = %s AND used_at IS NULL AND expires_at > now() RETURNING id
            """,
            (got, _address(address), auth.token_hash(taker) if taker else None, row["id"]),
        )
        if used is None:
            raise Used  # another computer was a moment ahead
        if row["for_whom"] == "someone":
            with db.admin_conn() as admin:  # the one door that adds a person to a workspace
                member = auth.add_member(
                    admin, row["tenant_id"], name=name, email=auth.member_local_address(name)
                )
            db.execute(
                conn, "UPDATE app_links SET joined_user_id = %s WHERE id = %s",
                (member["id"], row["id"]),
            )  # fmt: skip
            row = {**row, "joined_user_id": member["id"]}
        if app:
            return {"taker": taker}
        subject = _subject(row)
        if subject is None:
            raise Gone
        token = auth.create_session(subject.user_id, subject.tenant_id)
        db.execute(
            conn, "UPDATE app_links SET session_hash = %s WHERE id = %s",
            (auth.token_hash(token), row["id"]),
        )  # fmt: skip
    return {"session": token}


def state(secret: str) -> dict[str, Any]:
    """Where this browser's use of a link stands: ``taken`` (download now),
    ``downloaded`` (it went; again for a while), or ``none``."""
    digest = auth.token_hash(secret)
    with db.admin_conn() as conn:  # auth lookup: the browser's own secret
        row = db.query_one(
            conn,
            """
            SELECT taker_hash, got, downloaded_at, removed_at, used_at > now() - %s AS fresh
            FROM app_links WHERE taker_hash = %s
            """,
            (timedelta(minutes=DOWNLOAD_MINUTES), digest),
        )
    if row is None or not hmac.compare_digest(row["taker_hash"], digest):
        return {"state": "none"}
    if row["removed_at"] or not row["fresh"]:
        return {"state": "none"}
    return {"state": "downloaded" if row["downloaded_at"] else "taken", "got": row["got"]}


def download(secret: str, *, address: str, origin: str) -> tuple[str, Path, str]:
    """The app for the browser that used the link, from the address that used
    it: ``(kind, build, blob)`` with a fresh tie (the one before, if any, ends).
    Raises ``Gone`` or ``NoBuild``."""
    digest = auth.token_hash(secret)
    with db.admin_conn() as conn:  # auth lookup: the browser's own secret
        row = db.query_one(
            conn,
            _WHOSE + " WHERE l.taker_hash = %s AND l.used_at > now() - %s AND l.removed_at IS NULL",
            (digest, timedelta(minutes=DOWNLOAD_MINUTES)),
        )
    if row is None or not hmac.compare_digest(row["taker_hash"], digest):
        raise Gone
    here = _address(address)
    if not here or str(row["address"]) != here:
        raise Gone  # only the computer that used it
    kind = row["got"]
    build = desktop_app.build_of(kind)
    if build is None:
        raise NoBuild
    subject = _subject(row)
    if subject is None:
        raise Gone
    with db.tenant_conn(_maker(row)) as conn:
        link = db.query_one(
            conn, "SELECT removed_at, tie_hash FROM app_links WHERE id = %s FOR UPDATE", (row["id"],)
        )
        if link is None or link["removed_at"]:
            raise Gone
        if link["tie_hash"]:
            if desktop_app.tie_used(link["tie_hash"]):
                raise Gone  # a computer is in by it already: this link has done its work
            desktop_app.end_tie(link["tie_hash"])
        blob = desktop_app.make_tie(subject, kind, address=here, origin=origin)
        db.execute(
            conn,
            "UPDATE app_links SET downloaded_at = coalesce(downloaded_at, now()), tie_hash = %s "
            "WHERE id = %s",
            (desktop_app.tie_hash(blob), row["id"]),
        )
    return kind, build, blob
