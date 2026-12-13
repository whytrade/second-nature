"""Sign-in link delivery: one ``deliver(email, link)``, pluggable adapters.

| Adapter | When | How |
|---|---|---|
| log | no ``SMTP_URL`` (the default) | prints ``[magic-link] <email> -> <link>`` |
| smtp | ``SMTP_URL`` set | stdlib ``smtplib``: plain text + a minimal HTML button |
| channel | ``MAGIC_LINK_VIA_CHANNEL=1`` and the person has a linked chat | Telegram chat / iMessage handle mapped to that email |

Callers always answer the same thing whatever happens here (no disclosure of
whether the email has an account); a delivery failure is logged without the
link. The channel adapter only ever sends to chats/handles the operator mapped
to that exact email.

A request hands the link to ``send_later``: one sender thread delivers links in
order, off the request, so a slow or unreachable mail server holds up no
request (and cannot take every request thread). At most ``QUEUE_MAX`` wait; past
that a link is dropped and logged (without the link).
"""

from __future__ import annotations

import html
import logging
import os
import queue
import smtplib
import ssl
import threading
from email.message import EmailMessage
from urllib.parse import parse_qs, unquote, urlsplit

from .config import settings

log = logging.getLogger(__name__)


def instance_name() -> str:
    return settings.instance_name.strip() or "second-nature"


def sends_mail() -> bool:
    """Whether a sign-in link can reach a person by email (else it is only logged)."""
    return bool(settings.smtp_url.strip())


# --- log ---------------------------------------------------------------------------------


def via_log(email: str, link: str) -> bool:
    print(f"[magic-link] {email.strip().lower()} -> {link}", flush=True)
    return True


# --- smtp --------------------------------------------------------------------------------


def build_message(email: str, link: str, *, sender: str) -> EmailMessage:
    name = instance_name()
    msg = EmailMessage()
    msg["Subject"] = f"Sign in to {name}"
    msg["From"] = sender
    msg["To"] = email
    minutes = settings.magic_link_ttl_minutes
    msg.set_content(
        f"Sign in to {name}:\n\n{link}\n\n"
        f"The link works once and expires in {minutes} minutes. "
        "If you did not ask for it, ignore this message.\n"
    )
    safe = html.escape(link, quote=True)
    msg.add_alternative(
        f"""<!doctype html><html><body style="margin:0;padding:32px 16px;background:#f4f4f5;
font-family:-apple-system,'Segoe UI',system-ui,sans-serif;color:#161618">
<div style="max-width:440px;margin:0 auto;background:#fff;border-radius:8px;padding:28px">
<p style="margin:0 0 20px;font-size:17px">Sign in to {html.escape(name)}</p>
<a href="{safe}" style="display:inline-block;background:#4c5ce0;color:#fff;text-decoration:none;
padding:12px 22px;border-radius:6px;font-weight:600">Sign in</a>
<p style="margin:20px 0 0;font-size:13px;color:#67676f">Works once, expires in {minutes} minutes.
If you did not ask for it, ignore this message.</p></div></body></html>""",
        subtype="html",
    )
    return msg


def via_smtp(email: str, link: str, url: str | None = None) -> bool:
    u = urlsplit(url or settings.smtp_url)
    if u.scheme not in ("smtp", "smtps") or not u.hostname:
        raise ValueError("SMTP_URL must be smtp://… or smtps://…")
    q = parse_qs(u.query)
    port = u.port or (465 if u.scheme == "smtps" else 587)
    sender = settings.smtp_from or (unquote(u.username) if u.username and "@" in unquote(u.username)
                                    else f"no-reply@{u.hostname}")  # fmt: skip
    msg = build_message(email, link, sender=sender)
    ctx = ssl.create_default_context()
    if u.scheme == "smtps":
        server: smtplib.SMTP = smtplib.SMTP_SSL(u.hostname, port, timeout=15, context=ctx)
    else:
        server = smtplib.SMTP(u.hostname, port, timeout=15)
    with server:
        if u.scheme == "smtp" and q.get("starttls", ["1"])[0] != "0":
            server.starttls(context=ctx)
        if u.username:
            server.login(unquote(u.username), unquote(u.password or ""))
        server.send_message(msg)
    return True


# --- channel ------------------------------------------------------------------------------


def _mapped(allowed: dict, default_email: str | None, email: str) -> list:
    email = email.strip().lower()
    default = (default_email or "").strip().lower()
    return [k for k, v in allowed.items() if (v or default) == email]


def via_channel(email: str, link: str) -> bool:
    """Send the link to every chat/handle the operator mapped to this email.
    Only for an existing account (an unknown email gets nothing anywhere)."""
    from . import auth, db  # noqa: PLC0415
    from .channels import imessage, telegram  # noqa: PLC0415

    with db.admin_conn() as conn:
        if auth.find_user(conn, email) is None:
            return False
    text = f"Sign in to {instance_name()}: {link}\n(Works once, expires in " \
           f"{settings.magic_link_ttl_minutes} minutes.)"  # fmt: skip
    sent = False
    tg = telegram.TelegramChannel.from_env()
    if tg is not None:
        for chat in _mapped(tg.allowed, tg.default_email, email):
            try:
                tg.send(chat, text)
                sent = True
            except Exception as e:  # noqa: BLE001
                log.warning("magic link via telegram failed: %s", tg.redact(str(e)))
    ok, _ = imessage.availability()
    if ok:
        im = imessage.IMessageChannel.from_env()
        for handle in _mapped(im.allowed, im.default_email, email):
            try:
                im.send(handle, text)
                sent = True
            except Exception as e:  # noqa: BLE001
                log.warning("magic link via iMessage failed: %s", e)
    return sent


# --- the door -----------------------------------------------------------------------------


def deliver(email: str, link: str) -> list[str]:
    """Deliver a sign-in link; returns the adapters that sent it. Never raises."""
    used: list[str] = []
    if settings.smtp_url:
        try:
            if via_smtp(email, link):
                used.append("smtp")
        except Exception as e:  # noqa: BLE001 — logged without the link
            log.warning("magic link via SMTP failed: %s: %s", type(e).__name__, e)
    else:
        via_log(email, link)
        used.append("log")
    if settings.magic_link_via_channel or os.environ.get("MAGIC_LINK_VIA_CHANNEL") == "1":
        try:
            if via_channel(email, link):
                used.append("channel")
        except Exception as e:  # noqa: BLE001
            log.warning("magic link via channel failed: %s", e)
    return used


# --- off the request ----------------------------------------------------------------------

QUEUE_MAX = 200
# Tests deliver inside the request, so a test reads the link off the log at once
# (tests/integration/conftest.py ``_mail_inline``; ``test_auth_delivery`` turns it off).
INLINE = False
_queue: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=QUEUE_MAX)
_sender: threading.Thread | None = None
_sender_lock = threading.Lock()


def _send_forever() -> None:
    while True:
        email, link = _queue.get()
        try:
            deliver(email, link)
        except Exception:  # noqa: BLE001 — deliver never raises; the sender never stops
            log.exception("sign-in link delivery failed")
        finally:
            _queue.task_done()


def send_later(email: str, link: str) -> bool:
    """Queue a sign-in link for the sender thread; False when it was dropped
    (the queue is full). Never raises, never waits on a mail server."""
    global _sender
    if INLINE:
        deliver(email, link)
        return True
    with _sender_lock:
        if _sender is None or not _sender.is_alive():
            _sender = threading.Thread(target=_send_forever, name="sign-in-mail", daemon=True)
            _sender.start()
    try:
        _queue.put_nowait((email, link))
    except queue.Full:
        log.warning("sign-in link not sent: %d already waiting to be sent", QUEUE_MAX)
        return False
    return True


def wait_sent(timeout: float = 10.0) -> bool:
    """Wait until every queued link has been handed on (tests, shutdown)."""
    done = threading.Event()

    def join() -> None:
        _queue.join()
        done.set()

    threading.Thread(target=join, daemon=True).start()
    return done.wait(timeout)
