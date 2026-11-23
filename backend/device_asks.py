"""Device asks: another device opens this app's address and asks to come in;
a person already signed in accepts it with one press, and it is in.

* ``ask``     the new device asks. Only from the local network; one ask per
  address; a few per address an hour and a few waiting in all; an address that
  was turned away waits a while. The row keeps the SHA-256 of a secret that
  lives only in that browser's cookie, a pairing mark both screens draw, and
  what the device is (phone, tablet, computer: never a browser or maker name).
* ``waiting`` what signed-in screens poll: the asks still waiting. Being shown
  marks an ask seen, and the asking device shows it was noticed.
* ``answered`` the asks this person accepted a moment ago, and whether the
  device has taken its sign-in yet (both screens show the same stages:
  asked, seen, accepted, in).
* ``answer``  a signed-in PERSON accepts (the device signs in as that person,
  in that person's workspace) or turns it away. Never an agent key, a linked
  folder or the system.
* ``state`` / ``take``  the asking device polls; once accepted it takes the
  sign-in, once (single use, bound to its own secret, within a short while).
* ``undo``    the person who accepted signs that device back out, for a
  short while after.

Who sees an ask: every person signed in on this server whose screen reaches it
from the local network (or this machine). An ask cannot say whose it is
without something typed, which is the point; the device signs in as whoever
accepts, so a screen in another workspace may see it, and accepting there
signs the device into that workspace only. Screens reaching the server from
outside the local network never see asks.

``device_asks`` is a platform table (no tenant until answered); only this
module touches it, through ``admin_conn``.
"""

from __future__ import annotations

import hmac
import ipaddress
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

from . import auth, db
from .session import Session

ASK_SECONDS = 120  # an ask waits this long for an answer
TAKE_SECONDS = 120  # an accept the device has not taken by then lapses
UNDO_SECONDS = 60  # how long the person who accepted may sign the device back out
HOLD_OFF = timedelta(minutes=15)  # after a turn-away (or an undo), that address waits
PER_ADDRESS_HOUR = 10
WAITING_MAX = 4  # asks waiting at once, in all
KINDS = ("phone", "tablet", "computer")

# The local network: private ranges, link-local. Not loopback (this machine is
# already signed in, and a tunnel on this machine that names nobody would
# otherwise look local), not shared carrier space, not the internet.
_LOCAL = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "fc00::/7",
        "fe80::/10",
    )
)


class NotLocal(Exception):
    """Asked from outside the local network."""


class HeldOff(Exception):
    """This address was turned away a short while ago."""


class TooMany(Exception):
    """Past a limit: per address, or waiting in all."""


def _ip(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(address.strip().strip('"').strip("[]").split("%")[0])
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def on_local_network(address: str) -> bool:
    """May a device at this address ask? (Loopback: no; see ``_LOCAL``.)"""
    ip = _ip(address)
    return ip is not None and any(ip in net for net in _LOCAL)


def nearby(address: str) -> bool:
    """May a signed-in screen at this address see and answer asks? The local
    network, or this machine itself."""
    ip = _ip(address)
    return ip is not None and (ip.is_loopback or on_local_network(address))


def kind_from_agent(user_agent: str) -> str:
    """A fallback when the device did not say: the standard ``Mobi`` token."""
    return "phone" if "mobi" in (user_agent or "").lower() else "computer"


# --- the mark ---------------------------------------------------------------------------
# 0..215 = top hue (0-5) * 36 + bottom hue (0-5) * 6 + shape (0-5). Hues index the app's
# six glyph hues; the two always differ. The web draws it (components/DeviceAsk.tsx).


def split_mark(mark: int) -> tuple[int, int, int]:
    return mark // 36, (mark // 6) % 6, mark % 6


def pick_mark(marks: list[int]) -> int:
    """A mark whose colours none of ``marks`` (asks waiting beside it) repeat:
    two asks side by side never share a top or a bottom colour."""
    tops = {split_mark(m)[0] for m in marks}
    bottoms = {split_mark(m)[1] for m in marks}
    pairs = [(t, b) for t in range(6) for b in range(6) if t != b]
    free = [(t, b) for t, b in pairs if t not in tops and b not in bottoms] or pairs
    t, b = secrets.choice(free)
    return t * 36 + b * 6 + secrets.randbelow(6)


def _waiting_marks(conn: db.AdminConn) -> list[int]:
    rows = db.query(
        conn, "SELECT mark FROM device_asks WHERE answer IS NULL AND expires_at > now()"
    )
    return [r["mark"] for r in rows]


def waiting_marks() -> list[int]:
    """The marks of the asks waiting now (a link's ask avoids their colours)."""
    with db.admin_conn() as conn:
        return _waiting_marks(conn)


def _new_mark(conn: db.AdminConn) -> int:
    return pick_mark(_waiting_marks(conn))


def _public(row: dict) -> dict[str, Any]:
    return {"id": str(row["id"]), "mark": row["mark"], "kind": row["kind"]}


# --- the asking device ------------------------------------------------------------------


def ask(*, address: str, kind: str, secret: str | None = None) -> tuple[str, dict[str, Any]]:
    """Ask, or keep asking (``secret``: this browser's ask still waiting, the
    same mark after a reload). Returns ``(secret, {id, mark, kind})``; the
    secret goes only into this browser's cookie."""
    if not on_local_network(address):
        raise NotLocal
    address = str(_ip(address))  # one spelling per device (an IPv4 seen through IPv6 too)
    kind = kind if kind in KINDS else "computer"
    with db.admin_conn() as conn:
        # one asker at a time decides limits and marks
        db.execute(conn, "SELECT pg_advisory_xact_lock(hashtext('device_asks'))")
        db.execute(conn, "DELETE FROM device_asks WHERE created_at < now() - interval '1 day'")
        if secret:
            digest = auth.token_hash(secret)
            row = db.query_one(
                conn,
                "SELECT id, secret_hash, mark, kind FROM device_asks WHERE secret_hash = %s "
                "AND answer IS NULL AND expires_at > now() AND address = %s",
                (digest, address),
            )
            if row is not None and hmac.compare_digest(row["secret_hash"], digest):
                return secret, _public(row)
        held = db.query_one(
            conn,
            "SELECT 1 AS x FROM device_asks WHERE address = %s "
            "AND answer IN ('turned_away', 'undone') AND answered_at > now() - %s",
            (address, HOLD_OFF),
        )
        if held:
            raise HeldOff
        recent = db.query_one(
            conn,
            "SELECT count(*) AS n FROM device_asks "
            "WHERE address = %s AND created_at > now() - interval '1 hour'",
            (address,),
        )
        if recent["n"] >= PER_ADDRESS_HOUR:
            raise TooMany
        # one ask per address: a new one ends the last
        db.execute(
            conn,
            "UPDATE device_asks SET expires_at = now() "
            "WHERE address = %s AND answer IS NULL AND expires_at > now()",
            (address,),
        )
        waiting = db.query_one(
            conn,
            "SELECT count(*) AS n FROM device_asks WHERE answer IS NULL AND expires_at > now()",
        )
        if waiting["n"] >= WAITING_MAX:
            raise TooMany
        secret = secrets.token_urlsafe(32)
        row = db.query_one(
            conn,
            """
            INSERT INTO device_asks (secret_hash, mark, kind, address, expires_at)
            VALUES (%s, %s, %s, %s, now() + %s)
            RETURNING id, mark, kind
            """,
            (auth.token_hash(secret), _new_mark(conn), kind, address,
             timedelta(seconds=ASK_SECONDS)),
        )  # fmt: skip
    return secret, _public(row)


def state(secret: str) -> dict[str, Any]:
    """Where this browser's ask stands: ``asking`` (+ id, mark, kind, and
    ``seen``: a signed-in screen is showing it), ``accepted`` (take it),
    ``no_answer``, ``turned_away``, or ``none``."""
    digest = auth.token_hash(secret)
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            SELECT id, secret_hash, mark, kind, answer, taken_at, seen_at,
                   expires_at > now() AS live, answered_at > now() - %s AS fresh
            FROM device_asks WHERE secret_hash = %s
            """,
            (timedelta(seconds=TAKE_SECONDS), digest),
        )
    if row is None or not hmac.compare_digest(row["secret_hash"], digest):
        return {"state": "none"}
    if row["answer"] is None:
        if not row["live"]:
            return {"state": "no_answer"}
        return {"state": "asking", **_public(row), "seen": row["seen_at"] is not None}
    if row["answer"] in ("turned_away", "undone"):
        return {"state": "turned_away"}
    if row["taken_at"] is None and row["fresh"]:
        return {"state": "accepted"}
    return {"state": "none"}


def take(secret: str) -> str | None:
    """The sign-in an accept made, for the browser holding the ask's secret:
    a session token, once. None if not accepted, already taken, or lapsed."""
    digest = auth.token_hash(secret)
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            SELECT id, secret_hash, tenant_id, user_id FROM device_asks
            WHERE secret_hash = %s AND answer = 'accepted' AND taken_at IS NULL
              AND answered_at > now() - %s
            FOR UPDATE
            """,
            (digest, timedelta(seconds=TAKE_SECONDS)),
        )
        if row is None or not hmac.compare_digest(row["secret_hash"], digest):
            return None
        token = auth.session_in(conn, row["user_id"], row["tenant_id"])
        db.execute(
            conn,
            "UPDATE device_asks SET taken_at = now(), session_hash = %s WHERE id = %s",
            (auth.token_hash(token), row["id"]),
        )
    return token


# --- the signed-in person ---------------------------------------------------------------


def is_person(session: Session) -> bool:
    """Only a person answers: never an agent key, a linked folder or the system."""
    return (
        session.user_id is not None
        and not session.is_agent
        and session.link_id is None
        and not session.is_system
    )


def waiting() -> list[dict[str, Any]]:
    """The asks still waiting, oldest first, now seen (the caller checks who
    may see them: being shown here is what marks an ask seen)."""
    with db.admin_conn() as conn:
        db.execute(
            conn,
            "UPDATE device_asks SET seen_at = now() "
            "WHERE answer IS NULL AND expires_at > now() AND seen_at IS NULL",
        )
        rows = db.query(
            conn,
            "SELECT id, mark, kind FROM device_asks "
            "WHERE answer IS NULL AND expires_at > now() ORDER BY created_at, id",
        )
    return [_public(r) for r in rows]


def answered(session: Session) -> list[dict[str, Any]]:
    """Asks this person accepted a moment ago: ``stage`` is ``accepted`` until
    the device takes its sign-in, then ``in``."""
    with db.admin_conn() as conn:
        rows = db.query(
            conn,
            """
            SELECT id, mark, kind, taken_at FROM device_asks
            WHERE tenant_id = %s AND user_id = %s AND answer = 'accepted'
              AND answered_at > now() - %s
            ORDER BY answered_at, id
            """,
            (session.tenant_id, session.user_id, timedelta(seconds=TAKE_SECONDS)),
        )
    return [{**_public(r), "stage": "in" if r["taken_at"] else "accepted"} for r in rows]


def answer(session: Session, ask_id: UUID, *, accept: bool) -> bool:
    """Accept or turn away one waiting ask. False if it is no longer waiting."""
    if not is_person(session):
        raise PermissionError("only a signed-in person answers a device")
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            UPDATE device_asks
            SET answer = %s, answered_at = now(), tenant_id = %s, user_id = %s
            WHERE id = %s AND answer IS NULL AND expires_at > now()
            RETURNING id
            """,
            ("accepted" if accept else "turned_away", session.tenant_id, session.user_id, ask_id),
        )
    return row is not None


def undo(session: Session, ask_id: UUID) -> bool:
    """The person who accepted signs that device back out (and that address
    waits, as after a turn-away). False once the short while has passed."""
    if not is_person(session):
        raise PermissionError("only a signed-in person answers a device")
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            UPDATE device_asks SET answer = 'undone'
            WHERE id = %s AND answer = 'accepted' AND tenant_id = %s AND user_id = %s
              AND answered_at > now() - %s
            RETURNING session_hash
            """,
            (ask_id, session.tenant_id, session.user_id, timedelta(seconds=UNDO_SECONDS)),
        )
        if row is None:
            return False
        if row["session_hash"]:
            db.execute(
                conn, "DELETE FROM auth_sessions WHERE token_hash = %s", (row["session_hash"],)
            )
    return True
