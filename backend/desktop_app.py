"""The desktop app: where its builds live, the tie a download carries, and the
name a computer gives itself.

* **Builds** live under ``DATA_DIR/apps/<kind>/`` (``mac`` · ``windows`` ·
  ``linux``), never in the repository: ``make desktop`` puts a fresh build there.
  The newest installer of each kind is served; a kind with none is not offered.
* **The tie.** A download made by a signed-in person (owner or member) mints a
  tie: a random secret kept only as its SHA-256, single use, ``APP_TIE_MINUTES``
  (60), bound to that person and workspace, the kind of build, and the address
  the download came from. It is used once, one of two ways:

  - by its secret, which rides in the downloaded file's NAME (Windows, Linux).
    The installer is the same signed file for everyone; only its name differs,
    so no signature is touched. The app reads its installer's name on first
    launch and opens ``/app#tie=<secret>`` (after ``#``: never in a server log);
  - by the address, for the app's first open from the very address the
    download came from (the same computer; a Mac's disk image name does not
    reach the app). Local network only, never loopback: a tunnel on this
    machine would look like loopback (asks follow the same rule).

  A used, expired or unknown tie gets nobody in; the app then asks like any
  other device (``device_asks``). Failed secrets are counted like device codes.
* **Updates.** ``make desktop`` also signs an update for each kind (the build's
  private key stays on that machine, under ``DATA_DIR/keys``) and writes its version
  beside it. An app asks ``/app/update/<kind>/<its version>`` on launch, or when the
  page sees a newer version in what Home already returns; only a newer version is
  offered, and the app takes it only if its signature checks against the key built
  into it. The update files are no secret (the same app everyone gets).
* **Devices.** A signed-in app names its computer (``name_device``); the name is
  kept on that sign-in (``auth_sessions.device_name``), listed in Settings, and
  given to agent sessions that computer sends ("Agent sessions from <name>").

``app_ties`` is a platform table (no tenant until it is used); only this module
touches it, through ``admin_conn``.
"""

from __future__ import annotations

import base64
import hmac
import ipaddress
import re
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import auth, db, device_asks
from .config import settings
from .session import Role, Session

# kind -> (what a person calls it, installer suffixes, whether the file's name
# reaches the app: a Windows installer reads its own name, an AppImage runs in
# place under it; a disk image's or a package's name is lost on the way)
KINDS: dict[str, tuple[str, tuple[str, ...], bool]] = {
    "mac": ("Mac", (".dmg",), False),
    "windows": ("Windows PC", (".exe", ".msi"), True),
    "linux": ("Linux computer", (".AppImage", ".deb"), True),
}
# what an installed app takes to update itself, signed (``<file>.sig`` beside it)
UPDATES: dict[str, str] = {"mac": ".app.tar.gz", "windows": ".exe", "linux": ".AppImage"}
_VERSION = re.compile(r"\d{1,5}\.\d{1,5}\.\d{1,5}")
TIES_LIVE = 3  # a person's live ties; a new one ends the oldest
SECRET_BYTES = 12  # 96 bits: single use, short-lived, failed tries counted
TIE_VERSION = 1
NAME_CHARS = 60

tie_tries = auth.CodeTries()


class NotReady(Exception):
    """Before the migration: no ties, no device names (the rest still works)."""


def _ready_errors() -> tuple[type[Exception], ...]:
    import psycopg  # noqa: PLC0415

    return (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn)


# --- builds -----------------------------------------------------------------------------


def apps_dir() -> Path:
    return Path(settings.data_dir) / "apps"


def build_of(kind: str) -> Path | None:
    """The newest installer of this kind, or None."""
    if kind not in KINDS:
        return None
    folder = apps_dir() / kind
    try:
        found = [
            p for p in folder.iterdir()
            if p.is_file() and not p.is_symlink() and p.name.endswith(KINDS[kind][1])
            and not p.name.startswith(".")
        ]  # fmt: skip
    except OSError:
        return None
    return max(found, key=lambda p: (p.stat().st_mtime, p.name)) if found else None


def builds() -> list[dict[str, Any]]:
    """The kinds there is a build for: ``[{kind, label, bytes, version}]``."""
    out = []
    for kind, (label, _, _) in KINDS.items():
        path = build_of(kind)
        if path is not None:
            out.append({"kind": kind, "label": label, "bytes": path.stat().st_size,
                        "version": version_of(kind)})  # fmt: skip
    return out


def version_of(kind: str) -> str:
    """The version of the build of this kind (its ``version`` file), or ''."""
    if kind not in KINDS:
        return ""
    try:
        text = (apps_dir() / kind / "version").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return text if _VERSION.fullmatch(text) else ""


def versions() -> dict[str, str]:
    """``{kind: version}`` of every kind with an update to give."""
    return {k: v for k in KINDS if (v := version_of(k)) and update_of(k) is not None}


def newer(candidate: str, current: str) -> bool:
    """Whether ``candidate`` is a later version than ``current`` (never equal, never older)."""
    def parts(v: str) -> tuple[int, ...] | None:
        m = re.match(r"(\d+)\.(\d+)\.(\d+)", v.strip())
        return tuple(int(x) for x in m.groups()) if m else None

    a, b = parts(candidate), parts(current)
    return a is not None and b is not None and a > b


def update_of(kind: str) -> tuple[Path, str] | None:
    """The signed update of this kind and its signature, or None."""
    if kind not in UPDATES:
        return None
    folder = apps_dir() / kind
    try:
        found = [p for p in folder.iterdir()
                 if p.is_file() and not p.is_symlink() and p.name.endswith(UPDATES[kind])]  # fmt: skip
    except OSError:
        return None
    for path in sorted(found, key=lambda p: (p.stat().st_mtime, p.name), reverse=True):
        try:
            signature = path.with_name(path.name + ".sig").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if signature:
            return path, signature
    return None


def kind_from_agent(user_agent: str) -> str:
    """The kind of computer a browser says it is ('' for a phone or a tablet)."""
    ua = user_agent or ""
    if re.search(r"iPhone|iPad|iPod|Android", ua):
        return ""
    if "Windows" in ua:
        return "windows"
    if "Macintosh" in ua or "Mac OS X" in ua:
        return "mac"
    if "Linux" in ua or "X11" in ua:
        return "linux"
    return ""


# --- the tie ----------------------------------------------------------------------------


def _b32(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=").lower()


def _unb32(text: str) -> bytes:
    text = text.strip().upper()
    return base64.b32decode(text + "=" * (-len(text) % 8))


def _is_loopback_host(host: str) -> bool:
    if host in ("localhost",) or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def server_origin(host_header: str, scheme: str = "http") -> str:
    """Where another computer reaches this server, for the tie: the address the
    download was asked through when that is not this machine's loopback, else
    the configured network address (``PUBLIC_URL_ADDRESS``, ``PUBLIC_URL``).
    '' when nothing better than loopback is known (the app then looks for it)."""
    host = (host_header or "").strip()
    if re.fullmatch(r"[A-Za-z0-9.\-]{1,253}(:\d{1,5})?|\[[0-9A-Fa-f:.]{2,45}\](:\d{1,5})?", host):
        name = urlsplit(f"//{host}").hostname or ""
        if name and not _is_loopback_host(name):
            return f"{scheme}://{host}".lower()
    for url in (settings.public_url_address, settings.public_url):
        parts = urlsplit(url.strip())
        if parts.scheme in ("http", "https") and parts.hostname and not _is_loopback_host(
            parts.hostname
        ):
            return f"{parts.scheme}://{parts.netloc}".lower()
    return ""


def tie_blob(secret: bytes, origin: str) -> str:
    """What the file's name carries: the secret and where the server is."""
    return _b32(bytes([TIE_VERSION]) + secret + origin.encode("utf-8"))


def read_blob(blob: str) -> tuple[str, str] | None:
    """``(secret text, origin)`` from a file name's blob (the app's reading of
    it, here for tests); None if it is not one."""
    try:
        raw = _unb32(blob)
    except (ValueError, TypeError):
        return None
    if len(raw) < 1 + SECRET_BYTES or raw[0] != TIE_VERSION:
        return None
    try:
        origin = raw[1 + SECRET_BYTES :].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return _b32(raw[1 : 1 + SECRET_BYTES]), origin


def file_name(kind: str, build: Path, blob: str) -> str:
    """The downloaded file's name: the build's own name, with the tie in it
    where the name reaches the app."""
    if not KINDS[kind][2] or not blob:
        return build.name
    stem, dot, ext = build.name.rpartition(".")
    return f"{stem} [{blob}].{ext}" if dot else f"{build.name} [{blob}]"


def _address(address: str) -> str | None:
    ip = device_asks._ip(address or "")
    return str(ip) if ip is not None else None


def make_tie(session: Session, kind: str, *, address: str, origin: str) -> str:
    """Mint a tie for this person and workspace (the caller checked who may).
    Returns the blob the file's name carries. Raises ``NotReady`` before the
    migration."""
    if not is_person(session) or kind not in KINDS:
        raise PermissionError("only a signed-in person gets the app")
    secret = secrets.token_bytes(SECRET_BYTES)
    try:
        with db.admin_conn() as conn:
            db.execute(
                conn,
                "DELETE FROM app_ties WHERE expires_at < now() - interval '1 day'",
            )
            db.execute(
                conn,
                """
                UPDATE app_ties SET expires_at = now() WHERE id IN (
                    SELECT id FROM app_ties
                    WHERE tenant_id = %s AND user_id = %s AND used_at IS NULL
                      AND expires_at > now()
                    ORDER BY created_at DESC, id OFFSET %s)
                """,
                (session.tenant_id, session.user_id, TIES_LIVE - 1),
            )
            db.execute(
                conn,
                """
                INSERT INTO app_ties (secret_hash, tenant_id, user_id, kind, address, expires_at)
                VALUES (%s, %s, %s, %s, %s, now() + %s)
                """,
                (auth.token_hash(_b32(secret)), session.tenant_id, session.user_id, kind,
                 _address(address), timedelta(minutes=settings.app_tie_minutes)),
            )  # fmt: skip
    except _ready_errors() as e:
        raise NotReady from e
    return tie_blob(secret, origin)


_SECRET = re.compile(r"[a-z2-7]{16,40}")


def redeem(*, token: str | None, address: str, kind: str) -> str | None:
    """Use a tie and return a new session token for its person, once. By its
    secret (``token``: whichever app holds it), or with none by the caller's
    ``address`` (the computer that downloaded it, local network only, and only
    an app of the ``kind`` downloaded there: a Mac that fetched the Windows
    build for the PC does not use up the PC's tie). None when no live tie fits."""
    address = _address(address) or ""
    if kind not in KINDS:
        return None
    try:
        with db.admin_conn() as conn:
            if token is not None:
                digest = auth.token_hash(token.strip().lower())
                row = db.query_one(
                    conn,
                    """
                    SELECT id, secret_hash, tenant_id, user_id FROM app_ties
                    WHERE secret_hash = %s AND used_at IS NULL AND expires_at > now()
                    FOR UPDATE
                    """,
                    (digest,),
                )
                if row is None or not hmac.compare_digest(row["secret_hash"], digest):
                    return None
            else:
                if not device_asks.on_local_network(address):
                    return None
                row = db.query_one(
                    conn,
                    """
                    SELECT id, tenant_id, user_id FROM app_ties
                    WHERE address = %s AND kind = %s AND used_at IS NULL AND expires_at > now()
                    ORDER BY created_at DESC, id LIMIT 1
                    FOR UPDATE
                    """,
                    (address, kind),
                )
                if row is None:
                    return None
            session_token = auth.session_in(conn, row["user_id"], row["tenant_id"])
            db.execute(
                conn,
                "UPDATE app_ties SET used_at = now(), session_hash = %s WHERE id = %s",
                (auth.token_hash(session_token), row["id"]),
            )
    except _ready_errors():
        return None
    return session_token


def is_secret(token: str) -> bool:
    return bool(_SECRET.fullmatch(token.strip().lower()))


def tie_hash(blob: str) -> str:
    """How a tie is kept (``app_ties.secret_hash``), from the blob ``make_tie`` gave."""
    found = read_blob(blob)
    return auth.token_hash(found[0]) if found else ""


def tie_used(secret_hash: str) -> bool:
    """Whether this tie has already signed a computer in."""
    with db.admin_conn() as conn:
        row = db.query_one(
            conn, "SELECT used_at FROM app_ties WHERE secret_hash = %s", (secret_hash,)
        )
    return bool(row and row["used_at"])


def end_tie(secret_hash: str, *, sign_out: bool = False) -> None:
    """End one tie: unused, it gets nobody in; used and ``sign_out``, the
    sign-in it made ends too (a computer let in by mistake)."""
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            "UPDATE app_ties SET expires_at = least(expires_at, now()) WHERE secret_hash = %s "
            "RETURNING session_hash",
            (secret_hash,),
        )
        if sign_out and row and row["session_hash"]:
            db.execute(
                conn, "DELETE FROM auth_sessions WHERE token_hash = %s", (row["session_hash"],)
            )


def end_session(session_hash: str) -> None:
    """End one sign-in, by its kept hash."""
    with db.admin_conn() as conn:
        db.execute(conn, "DELETE FROM auth_sessions WHERE token_hash = %s", (session_hash,))


def sign_out_person(tenant_id: Any, user_id: Any) -> int:
    """Sign one person out everywhere in this workspace: every sign-in ends, and
    nothing they hold gets them back in (their unused ties and device codes, their
    agents' keys). Returns the sign-ins ended. (Their own links: ``app_links``.)"""
    with db.admin_conn() as conn:
        db.execute(
            conn,
            "UPDATE app_ties SET expires_at = least(expires_at, now()) "
            "WHERE tenant_id = %s AND user_id = %s AND used_at IS NULL",
            (tenant_id, user_id),
        )
        db.execute(
            conn,
            "DELETE FROM join_links WHERE tenant_id = %s AND for_user_id = %s AND used_at IS NULL",
            (tenant_id, user_id),
        )
        db.execute(
            conn,
            "UPDATE access_keys SET revoked_at = now() "
            "WHERE tenant_id = %s AND created_by = %s AND revoked_at IS NULL",
            (tenant_id, user_id),
        )
        return db.execute(
            conn,
            "DELETE FROM auth_sessions WHERE tenant_id = %s AND user_id = %s",
            (tenant_id, user_id),
        )


# --- who may, and devices ---------------------------------------------------------------


def is_person(session: Session) -> bool:
    """A signed-in owner or member (never an agent key, a linked folder or the system)."""
    return device_asks.is_person(session) and session.role in (Role.OWNER, Role.MEMBER)


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁠-⁩﻿]")


def clean_name(name: str) -> str:
    """A computer's name as it is shown: one line, no control or invisible
    characters, at most ``NAME_CHARS``."""
    return " ".join(_CONTROL.sub(" ", name or "").split())[:NAME_CHARS].strip()


def name_device(token: str, *, name: str, kind: str) -> bool:
    """Name the computer this sign-in is on. False if the name is empty."""
    name = clean_name(name)
    if not name or kind not in KINDS:
        return False
    try:
        with db.admin_conn() as conn:
            n = db.execute(
                conn,
                "UPDATE auth_sessions SET device_name = %s, device_kind = %s "
                "WHERE token_hash = %s AND expires_at > now()",
                (name, kind, auth.token_hash(token)),
            )
    except _ready_errors() as e:
        raise NotReady from e
    return n > 0


def device_of(token: str | None) -> str:
    """The name this sign-in's computer gave itself, or ''."""
    if not token:
        return ""
    try:
        with db.admin_conn() as conn:
            row = db.query_one(
                conn,
                "SELECT device_name FROM auth_sessions WHERE token_hash = %s AND expires_at > now()",
                (auth.token_hash(token),),
            )
    except _ready_errors():
        return ""
    return (row or {}).get("device_name") or ""


def devices(session: Session, token: str) -> list[dict[str, Any]]:
    """This person's computers with the app, newest sign-in first: ``[{id, name,
    kind, label, this, since}]``. ``id`` names a sign-in without opening it."""
    try:
        with db.admin_conn() as conn:
            rows = db.query(
                conn,
                """
                SELECT left(token_hash, 16) AS id, token_hash, device_name, device_kind, created_at
                FROM auth_sessions
                WHERE tenant_id = %s AND user_id = %s AND expires_at > now()
                  AND device_name IS NOT NULL
                ORDER BY created_at DESC, token_hash
                """,
                (session.tenant_id, session.user_id),
            )
    except _ready_errors():
        return []
    mine = auth.token_hash(token)
    return [
        {
            "id": r["id"],
            "name": r["device_name"],
            "kind": r["device_kind"],
            "label": KINDS.get(r["device_kind"] or "", ("Computer",))[0],
            "this": hmac.compare_digest(r["token_hash"], mine),
            "since": r["created_at"].isoformat(),
        }
        for r in rows
    ]


def sign_out_device(session: Session, device_id: str) -> bool:
    """End one of this person's own sign-ins (a computer listed in Settings)."""
    if not re.fullmatch(r"[0-9a-f]{16}", device_id):
        return False
    with db.admin_conn() as conn:
        n = db.execute(
            conn,
            "DELETE FROM auth_sessions WHERE tenant_id = %s AND user_id = %s "
            "AND left(token_hash, 16) = %s",
            (session.tenant_id, session.user_id, device_id),
        )
    return n > 0
