"""iMessage door, the easy way: a LOCAL adapter for a self-hosted Mac that is
signed into Messages with the owner's own account.

* Off unless ``IMESSAGE_ENABLED=1`` AND the platform is macOS; refuses to
  start otherwise, with a clear message.
* Inbound: polls the Messages database (``IMESSAGE_DB``, default
  ``~/Library/Messages/chat.db``) opened READ-ONLY (``mode=ro`` URI), tables
  ``message`` / ``handle`` (/ ``chat`` via ``chat_message_join``). Only
  handles listed in ``IMESSAGE_ALLOWED_HANDLES`` (``handle[:user email]``,
  comma separated; bare handles act as ``IMESSAGE_USER_EMAIL``) are heard;
  each acts as that existing user, so the tenant comes from a resolved
  Session, never from the message. The last processed ``ROWID`` is kept on
  the inbound ``channel_messages`` rows (``meta.rowid``); a first start begins
  at the newest message (history is never replayed).
* Outbound: ``osascript`` with a list of args (no shell). The handle and the
  text are passed as argv parameters to a FIXED AppleScript; nothing is ever
  interpolated into AppleScript source.
* No buttons: one-tap answers are plain text. Each prompt carries a number
  (``#7``); "Reply 1 to accept, 2 to reject" (or the option numbers). A bare
  number answers the newest prompt still open for that person; ``7.2``
  answers prompt 7. The number maps to the answer's MEANING (decision /
  option key) stored when it was sent, and is looked up again among the
  answers currently offered before the engine's resolve door is used.

Needs Full Disk Access for the process that runs it (to read chat.db) and
Automation permission to control Messages. Untested on a real Mac.

Run: ``python -m backend.channels.imessage`` (separate process).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import auth, db
from ..session import Role, Session
from .base import (
    InboundMessage,
    OutboundPrompt,
    decision_prompt,
    handle_inbound,
    record_outbound,
    resolve_answer,
)

log = logging.getLogger(__name__)
NAME = "imessage"
DEFAULT_DB = "~/Library/Messages/chat.db"
PUSH_LIMIT = 10
POLL_SECONDS = 5.0
_ANSWER = re.compile(r"^\s*(?:#?(\d{1,6})\s*[.:/ ]\s*)?(\d{1,2})\s*[.!]?\s*$")

# Fixed source. argv: 1 = handle, 2 = text. Never formatted with data.
SEND_SCRIPT = """on run argv
    set theHandle to item 1 of argv
    set theText to item 2 of argv
    tell application "Messages"
        set theService to 1st account whose service type = iMessage
        send theText to participant theHandle of theService
    end tell
end run"""

Runner = Callable[..., Any]


class IMessageUnavailable(RuntimeError):
    """The adapter cannot run here (not macOS, not enabled, no access)."""


def parse_allowed(raw: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        handle, _, email = part.partition(":")
        handle = normalize_handle(handle)
        if handle:
            out[handle] = email.strip().lower() or None
    return out


def normalize_handle(h: str) -> str:
    h = (h or "").strip()
    if "@" in h:
        return h.lower()
    digits = re.sub(r"[^\d+]", "", h)
    return digits


def availability(env: dict | None = None, platform: str | None = None) -> tuple[bool, str]:
    env = os.environ if env is None else env
    platform = platform or sys.platform
    if env.get("IMESSAGE_ENABLED", "").strip() != "1":
        return False, "set IMESSAGE_ENABLED=1 on a Mac signed into Messages"
    if platform != "darwin":
        return False, f"needs macOS (this server is {platform})"
    if not parse_allowed(env.get("IMESSAGE_ALLOWED_HANDLES", "")):
        return False, "no IMESSAGE_ALLOWED_HANDLES configured"
    return True, "local Messages database + osascript"


class IMessageChannel:
    name = NAME

    def __init__(
        self,
        allowed: dict[str, str | None],
        *,
        db_path: str | Path = DEFAULT_DB,
        default_email: str | None = None,
        runner: Runner = subprocess.run,
        osascript: str = "/usr/bin/osascript",
    ):
        self.allowed = {normalize_handle(k): v for k, v in allowed.items()}
        self.db_path = Path(os.path.expanduser(str(db_path)))
        self.default_email = (default_email or "").strip().lower() or None
        self.runner = runner
        self.osascript = osascript
        self.last_rowid: int | None = None

    @classmethod
    def from_env(cls, **kw: Any) -> IMessageChannel:
        ok, why = availability()
        if not ok:
            raise IMessageUnavailable(f"iMessage channel is {why}")
        return cls(
            parse_allowed(os.environ.get("IMESSAGE_ALLOWED_HANDLES", "")),
            db_path=os.environ.get("IMESSAGE_DB", DEFAULT_DB),
            default_email=os.environ.get("IMESSAGE_USER_EMAIL"),
            **kw,
        )

    # --- transport ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        try:
            con = sqlite3.connect(f"{self.db_path.as_uri()}?mode=ro", uri=True, timeout=2)
            con.execute("SELECT 1 FROM message LIMIT 1")
        except sqlite3.Error as e:
            raise IMessageUnavailable(
                f"cannot read {self.db_path}: {e}. Give the process Full Disk Access "
                "(System Settings → Privacy & Security)."
            ) from None
        con.row_factory = sqlite3.Row
        return con

    def send(self, handle: str, text: str) -> None:
        """One message via the fixed AppleScript: handle + text are argv."""
        proc = self.runner(
            [self.osascript, "-e", SEND_SCRIPT, handle, text[:4000]],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if getattr(proc, "returncode", 0) != 0:
            err = (getattr(proc, "stderr", b"") or b"").decode(errors="replace").strip()[:200]
            raise RuntimeError(f"osascript failed: {err}")

    # --- sessions ------------------------------------------------------------

    def session_for(self, handle: str) -> Session | None:
        handle = normalize_handle(handle)
        if handle not in self.allowed:
            return None
        email = self.allowed[handle] or self.default_email
        if not email:
            return None
        with db.admin_conn() as conn:
            user = auth.find_user(conn, email)
        if user is None:
            return None
        return Session(tenant_id=user["tenant_id"], user_id=user["id"], role=Role(user["role"]),
                       name=user["name"], email=user["email"])  # fmt: skip

    # --- the cursor --------------------------------------------------------

    def resume_rowid(self, con: sqlite3.Connection) -> int:
        """Highest ROWID already handled (from channel_messages), else the
        newest message in the database: a first start replays nothing."""
        best = None
        for handle in self.allowed:
            s = self.session_for(handle)
            if s is None:
                continue
            with db.tenant_conn(s) as conn:
                row = db.query_one(
                    conn,
                    "SELECT max((meta ->> 'rowid')::bigint) AS r FROM channel_messages"
                    " WHERE channel = %s AND direction = 'in'",
                    (NAME,),
                )
            if row and row["r"] is not None:
                best = max(best or 0, int(row["r"]))
        if best is not None:
            return best
        r = con.execute("SELECT coalesce(max(ROWID), 0) FROM message").fetchone()
        return int(r[0])

    def fetch_new(self, con: sqlite3.Connection) -> list[sqlite3.Row]:
        if self.last_rowid is None:
            self.last_rowid = self.resume_rowid(con)
        return con.execute(
            """
            SELECT m.ROWID AS rowid, m.text AS text, h.id AS handle
            FROM message m LEFT JOIN handle h ON h.ROWID = m.handle_id
            WHERE m.ROWID > ? AND m.is_from_me = 0 AND m.text IS NOT NULL AND m.text <> ''
            ORDER BY m.ROWID LIMIT 100
            """,
            (self.last_rowid,),
        ).fetchall()

    # --- inbound -----------------------------------------------------------

    def _open_prompts(self, conn, handle: str) -> list[dict]:
        return db.query(
            conn,
            """
            SELECT m.meta, m.proposal_id FROM channel_messages m
            JOIN proposals p ON p.id = m.proposal_id
            WHERE m.channel = %s AND m.direction = 'out' AND m.sender = %s
              AND p.status = 'pending' AND m.meta ? 'code'
            ORDER BY m.created_at DESC
            """,
            (NAME, handle),
        )

    def _try_answer(self, conn, session: Session, handle: str, text: str) -> str | None:
        m = _ANSWER.match(text)
        if not m:
            return None
        code, num = m.group(1), int(m.group(2))
        prompts = self._open_prompts(conn, handle)
        target = next((p for p in prompts if code is None or str(p["meta"].get("code")) == code),
                      None)  # fmt: skip
        if target is None:
            return "Nothing open to answer." if code is None else f"#{code} is already decided."
        offered = {str(k): v for k, v in (target["meta"].get("numbers") or {}).items()}
        meant = offered.get(str(num))
        if meant is None:
            return f"Reply one of {', '.join(sorted(offered))}."
        pid = str(target["proposal_id"])
        proposal = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s", (pid,))
        current = decision_prompt(proposal).answers
        a = next((x for x in current
                  if x.decision == meant["decision"] and x.option == meant.get("option")), None)  # fmt: skip
        if a is None:
            return "That choice is no longer offered. Open the app to decide."
        if resolve_answer(conn, session, pid, a.decision, a.option) is None:
            return "Open the app to decide."
        return f"Done: {a.label}."

    def handle_row(self, row: sqlite3.Row | dict) -> str:
        handle = normalize_handle(row["handle"] or "")
        session = self.session_for(handle)
        if session is None:
            log.info("imessage: dropped message rowid %s (handle not allowed)", row["rowid"])
            return "ignored"
        text = str(row["text"] or "")
        with db.tenant_conn(session) as conn:
            reply = self._try_answer(conn, session, handle, text)
            if reply is None:
                result = handle_inbound(conn, session, InboundMessage(
                    channel=NAME, text=text, sender=handle, meta={"rowid": int(row["rowid"])}))  # fmt: skip
                if result.task is not None:
                    reply = f"Queued {result.task.get('ref', '')}: {result.task['title']}".strip()
                elif result.proposal is not None:
                    reply = f"Proposed: {result.proposal['title']}. Decide in the app."
                else:
                    reply = "Received."
            else:
                db.execute(
                    conn,
                    "INSERT INTO channel_messages (tenant_id, channel, direction, sender, text, meta)"
                    " VALUES (%s, %s, 'in', %s, %s, %s)",
                    (
                        conn.tenant_id,
                        NAME,
                        handle,
                        text[:4000],
                        {"rowid": int(row["rowid"]), "answer": True},
                    ),  # fmt: skip
                )
        self.send(handle, reply)
        return "handled"

    def poll_once(self) -> int:
        con = self._connect()
        try:
            rows = self.fetch_new(con)
        finally:
            con.close()
        for row in rows:
            self.last_rowid = max(self.last_rowid or 0, int(row["rowid"]))
            try:
                self.handle_row(row)
            except Exception as e:  # noqa: BLE001 — one bad message never stops the door
                log.warning("imessage: message %s failed: %s", row["rowid"], e)
        return len(rows)

    # --- outbound ------------------------------------------------------------

    def prompt_text(self, prompt: OutboundPrompt, code: int) -> tuple[str, dict]:
        numbers = {str(i + 1): {"decision": a.decision, "option": a.option}
                   for i, a in enumerate(prompt.answers)}  # fmt: skip
        if [a.decision for a in prompt.answers] == ["accept", "reject"]:
            how = f"Reply 1 to {prompt.answers[0].label.lower()}, 2 to reject."
        else:
            how = "Reply " + ", ".join(f"{i + 1} for {a.label}"
                                       for i, a in enumerate(prompt.answers)) + "."  # fmt: skip
        text = f"#{code} {prompt.text}\n\n{how} (Later: {code}.<number>.)"
        return text, numbers

    def notify(self, handle: str, proposal: dict) -> None:
        session = self.session_for(handle)
        if session is None:
            raise PermissionError(f"handle {handle} is not allowed")
        with db.tenant_conn(session) as conn:
            prompt = decision_prompt(proposal)
            row = db.query_one(
                conn,
                "SELECT count(*) AS n FROM channel_messages WHERE channel = %s AND direction = 'out'",
                (NAME,),
            )
            code = int(row["n"]) + 1
            text, numbers = self.prompt_text(prompt, code)
            self.send(handle, text)
            rec = record_outbound(conn, NAME, OutboundPrompt(prompt.proposal_id, text, prompt.answers),
                                  sender=handle)  # fmt: skip
            db.execute(
                conn,
                "UPDATE channel_messages SET meta = meta || %s WHERE id = %s",
                ({"code": code, "numbers": numbers}, rec["id"]),
            )

    def push_pending(self) -> int:
        sent = 0
        for handle in list(self.allowed):
            session = self.session_for(handle)
            if session is None:
                continue
            with db.tenant_conn(session) as conn:
                rows = db.query(
                    conn,
                    """
                    SELECT p.* FROM proposals p
                    WHERE p.status = 'pending' AND p.kind <> 'skill' AND NOT EXISTS (
                        SELECT 1 FROM channel_messages m
                        WHERE m.proposal_id = p.id AND m.channel = %s
                          AND m.direction = 'out' AND m.sender = %s)
                    ORDER BY p.created_at LIMIT %s
                    """,
                    (NAME, handle, PUSH_LIMIT),
                )
            for p in rows:
                self.notify(handle, p)
                sent += 1
        return sent

    def run_forever(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.poll_once()
                self.push_pending()
            except IMessageUnavailable as e:
                log.error("imessage: %s", e)
                stop.wait(60)
            except Exception as e:  # noqa: BLE001 — keep the door open
                log.warning("imessage: loop error: %s; retrying", e)
            stop.wait(POLL_SECONDS)


def main() -> int:  # pragma: no cover — needs a real Mac
    logging.basicConfig(level=logging.INFO)
    from dotenv import load_dotenv  # noqa: PLC0415

    load_dotenv()
    try:
        channel = IMessageChannel.from_env()
    except IMessageUnavailable as e:
        print(f"{e}. Not starting.", file=sys.stderr)
        return 2
    db.init_pool()
    try:
        channel.run_forever()
    finally:
        db.close_pool()
    return 0


if __name__ == "__main__":
    sys.exit(main())
