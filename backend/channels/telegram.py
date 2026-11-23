"""Telegram adapter (optional): long-polling the Bot HTTP API.

Off unless ``TELEGRAM_BOT_TOKEN`` is set. Only chats listed in
``TELEGRAM_ALLOWED_CHATS`` are accepted; everything else is dropped unread.

    TELEGRAM_BOT_TOKEN=123:abc
    TELEGRAM_ALLOWED_CHATS=111111:owner@example.com,222222   # chat id[:user email]
    TELEGRAM_USER_EMAIL=owner@example.com                    # user for bare chat ids

Each allowed id acts as one existing user (by email) of one workspace, so
the tenant still comes from a resolved Session, never from the message.
Authorization is per PERSON: in a group chat (chat id ≠ sender id) only
senders whose own user id is mapped are heard, and a button tap always acts as
the tapping person (``callback_query.from.id``), never as the chat.
Inbound text → ``handle_inbound`` (a task or project request). ``run_forever``
also pushes pending decisions not yet sent to each allowed chat (tracked as
outbound ``channel_messages``) with an inline keyboard (one tap =
accept/reject/option KEY); taps go through the engine's resolve door.

The bot token is a credential: it is never logged (httpx request logging is
silenced) and is redacted from any error text.

Run: ``python -m backend.channels.telegram`` (separate process).
"""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Any

import httpx

from .. import auth, db
from ..session import Role, Session
from .base import (
    InboundMessage,
    InboundResult,
    OutboundPrompt,
    decision_prompt,
    handle_inbound,
    record_outbound,
    resolve_answer,
)

log = logging.getLogger(__name__)
API_BASE = "https://api.telegram.org"
PUSH_LIMIT = 10  # pending decisions pushed per chat per poll
# httpx/httpcore log every request URL at INFO — the URL carries the bot token.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


class TelegramError(RuntimeError):
    """A Bot API failure, with the token redacted from its text."""


def parse_allowed(raw: str) -> dict[int, str | None]:
    out: dict[int, str | None] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        chat, _, email = part.partition(":")
        try:
            out[int(chat.strip())] = email.strip().lower() or None
        except ValueError:
            log.warning("TELEGRAM_ALLOWED_CHATS: ignoring %r (not a chat id)", part)
    return out


class TelegramChannel:
    name = "telegram"

    def __init__(
        self,
        token: str,
        allowed: dict[int, str | None],
        *,
        default_email: str | None = None,
        transport: httpx.BaseTransport | None = None,
        api_base: str = API_BASE,
        poll_timeout: int = 25,
    ):
        self.token = token
        self.allowed = allowed
        self.default_email = (default_email or "").strip().lower() or None
        self.poll_timeout = poll_timeout
        self.offset = 0
        self._client = httpx.Client(
            base_url=f"{api_base}/bot{token}/",
            transport=transport,
            timeout=httpx.Timeout(poll_timeout + 10, connect=10),
        )

    @classmethod
    def from_env(cls, **kw: Any) -> TelegramChannel | None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            return None
        return cls(
            token,
            parse_allowed(os.environ.get("TELEGRAM_ALLOWED_CHATS", "")),
            default_email=os.environ.get("TELEGRAM_USER_EMAIL"),
            **kw,
        )

    # --- Bot API ------------------------------------------------------------

    def redact(self, text: str) -> str:
        return _TOKEN_RE.sub("bot<redacted>", text.replace(self.token, "<redacted>"))

    def api(self, method: str, payload: dict | None = None) -> Any:
        try:
            resp = self._client.post(method, json=payload or {})
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            # httpx messages embed the request URL (and so the token).
            raise TelegramError(self.redact(f"telegram {method}: {e}")) from None
        if not body.get("ok"):
            raise TelegramError(self.redact(f"telegram {method} failed: {body.get('description')}"))
        return body.get("result")

    def send(self, chat_id: int, text: str, prompt: OutboundPrompt | None = None) -> Any:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:4000]}
        if prompt is not None and prompt.answers:
            payload["reply_markup"] = {"inline_keyboard": [self.keyboard(prompt)]}
        return self.api("sendMessage", payload)

    @staticmethod
    def answer_code(a) -> str:
        """Binds a button to WHAT it means, not its position: "+" accept,
        "-" reject, "=<option key>" answer."""
        return {"accept": "+", "reject": "-"}.get(a.decision) or f"={a.option}"

    @classmethod
    def keyboard(cls, prompt: OutboundPrompt) -> list[dict]:
        # callback_data ≤ 64 bytes: "a:<uuid>:<answer code>"
        out = []
        for a in prompt.answers:
            data = f"a:{prompt.proposal_id}:{cls.answer_code(a)}"
            if len(data.encode()) <= 64:
                out.append({"text": a.label[:40], "callback_data": data})
        return out

    # --- Channel protocol ---------------------------------------------------

    def inbound(self, conn, session: Session, msg: InboundMessage) -> InboundResult:
        return handle_inbound(conn, session, msg)

    def outbound(self, conn, proposal: dict) -> OutboundPrompt:
        return decision_prompt(proposal)

    # --- Sessions -----------------------------------------------------------

    def session_for(self, chat_id: int) -> Session | None:
        if chat_id not in self.allowed:
            return None
        email = self.allowed[chat_id] or self.default_email
        if not email:
            return None
        with db.admin_conn() as conn:
            user = auth.find_user(conn, email)
        if user is None:
            return None
        return Session(
            tenant_id=user["tenant_id"],
            user_id=user["id"],
            role=Role(user["role"]),
            name=user["name"],
            email=user["email"],
        )

    # --- Updates ------------------------------------------------------------

    def notify(self, chat_id: int, proposal: dict) -> None:
        """Send one pending decision with its one-tap answers."""
        session = self.session_for(chat_id)
        if session is None:
            raise PermissionError(f"chat {chat_id} is not allowed")
        with db.tenant_conn(session) as conn:
            prompt = self.outbound(conn, proposal)
            self.send(chat_id, prompt.text, prompt)
            record_outbound(conn, self.name, prompt, sender=str(chat_id))

    def person_session(self, chat_id: int, from_id: int | None) -> Session | None:
        """The acting person's Session. Private chat: the chat's mapping. Group
        chat: the chat must be allowed AND the sender's own id mapped (same
        workspace); the sender is who acts."""
        if from_id is None or from_id == chat_id:
            return self.session_for(chat_id)
        if chat_id not in self.allowed or from_id not in self.allowed:
            return None
        chat_session, person = self.session_for(chat_id), self.session_for(from_id)
        if chat_session is None or person is None:
            return None
        return person if person.tenant_id == chat_session.tenant_id else None

    def push_pending(self) -> int:
        """Send each allowed chat the pending decisions it has not been sent yet."""
        sent = 0
        for chat_id in list(self.allowed):
            session = self.session_for(chat_id)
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
                    (self.name, str(chat_id), PUSH_LIMIT),
                )
            for p in rows:
                self.notify(chat_id, p)
                sent += 1
        return sent

    def handle_update(self, update: dict) -> str:
        if "callback_query" in update:
            return self._handle_callback(update["callback_query"])
        message = update.get("message") or update.get("edited_message")
        if not message or "text" not in message:
            return "skipped"
        chat_id = int(message["chat"]["id"])
        from_id = (message.get("from") or {}).get("id")
        session = self.person_session(chat_id, int(from_id) if from_id is not None else None)
        if session is None:
            log.info("telegram: dropped message from chat %s (not allowed)", chat_id)
            return "ignored"
        sender = (message.get("from") or {}).get("username") or str(chat_id)
        with db.tenant_conn(session) as conn:
            result = self.inbound(
                conn,
                session,
                InboundMessage(
                    channel=self.name,
                    text=message["text"],
                    sender=sender,
                    meta={"chat_id": chat_id, "message_id": message.get("message_id")},
                ),
            )
        if result.task is not None:
            reply = f"Queued {result.task.get('ref', '')}: {result.task['title']}".strip()
        elif result.proposal is not None:
            reply = f"Proposed: {result.proposal['title']}. Decide in the app."
        else:
            reply = "Received."
        self.send(chat_id, reply)
        return "handled"

    def _handle_callback(self, cq: dict) -> str:
        chat_id = int(((cq.get("message") or {}).get("chat") or {}).get("id", 0))
        from_id = (cq.get("from") or {}).get("id")
        if from_id is None:
            return "ignored"  # a tap always names its person; no person, no decision
        session = self.person_session(chat_id, int(from_id))
        if session is None:
            log.info("telegram: dropped tap from user %s in chat %s (not mapped)", from_id, chat_id)
            return "ignored"
        kind, _, rest = (cq.get("data") or "").partition(":")
        pid, _, code = rest.partition(":")
        text = "Open the app to decide."
        if kind == "a" and pid and code:
            with db.tenant_conn(session) as conn:
                proposal = db.query_one(conn, "SELECT * FROM proposals WHERE id::text = %s", (pid,))
                if proposal is None or proposal["status"] != "pending":
                    text = "Already decided."
                else:
                    answers = self.outbound(conn, proposal).answers
                    a = next((x for x in answers if self.answer_code(x) == code), None)
                    if a is None:
                        text = "That choice is no longer offered. Open the app to decide."
                    elif resolve_answer(conn, session, pid, a.decision, a.option) is not None:
                        text = f"Done: {a.label}."
        self.api("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": text})
        return "handled"

    def poll_once(self) -> int:
        updates = self.api(
            "getUpdates",
            {
                "offset": self.offset,
                "timeout": self.poll_timeout,
                "allowed_updates": ["message", "callback_query"],
            },
        )
        for update in updates or []:
            self.offset = max(self.offset, int(update["update_id"]) + 1)
            try:
                self.handle_update(update)
            except Exception as e:  # noqa: BLE001 — one bad update must not stop the loop
                log.warning(
                    "telegram: update %s failed: %s", update.get("update_id"), self.redact(str(e))
                )
        return len(updates or [])

    def run_forever(self, stop: threading.Event | None = None) -> None:
        """Long-poll updates; after each poll push pending decisions not yet sent."""
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.poll_once()
                self.push_pending()
            except TelegramError as e:
                log.warning("telegram: %s; retrying", e)  # already redacted
                stop.wait(5)
            except Exception as e:  # noqa: BLE001 — keep the door open; never log the token
                log.warning("telegram: loop error: %s; retrying", self.redact(str(e)))
                stop.wait(5)


def main() -> None:  # pragma: no cover — needs a real token
    logging.basicConfig(level=logging.INFO)
    from dotenv import load_dotenv  # noqa: PLC0415

    load_dotenv()  # TELEGRAM_* may live in .env like the rest of the config
    channel = TelegramChannel.from_env()
    if channel is None:
        print("TELEGRAM_BOT_TOKEN is not set; the Telegram channel is off.")
        return
    db.init_pool()
    try:
        channel.run_forever()
    finally:
        db.close_pool()


if __name__ == "__main__":
    main()
