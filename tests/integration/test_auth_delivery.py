"""Sign-in links that travel: the confirm page's link-preview tags (no token
validity, no account detail), the preview image, and pluggable delivery —
log, SMTP (a fake server on a local socket), and the person's linked chat."""

from __future__ import annotations

import base64
import email
import re
import socketserver
import threading

import pytest
from fastapi.testclient import TestClient

from backend import auth_delivery
from backend.config import settings
from backend.main import app


@pytest.fixture
def anon(db_ready):
    return TestClient(app)


def _token(capsys) -> str:
    return re.search(r"/api/auth/magic/(\S+)", capsys.readouterr().out).group(1)


def test_confirm_page_has_link_preview_tags_and_leaks_nothing(
    anon, two_tenants, capsys, monkeypatch
):
    monkeypatch.setattr(settings, "instance_name", "Acme Studio")
    a, _ = two_tenants
    anon.post("/api/auth/magic-link", json={"email": a.email})
    good = anon.get(f"/api/auth/magic/{_token(capsys)}").text
    bogus = anon.get("/api/auth/magic/" + "x" * 43).text
    assert '<meta property="og:title" content="Sign in to Acme Studio">' in good
    assert 'og:image" content="http://localhost:5173/api/auth/preview.png"' in good
    assert 'name="twitter:card" content="summary_large_image"' in good
    assert 'name="theme-color"' in good and "prefers-color-scheme: light" in good
    assert good.count("<button") == 1
    # a made-up token gets the same page (only the form target differs)
    assert re.sub(r"/api/auth/magic/\S+\"", "", good) == re.sub(r"/api/auth/magic/\S+\"", "", bogus)
    assert a.email not in good and "Acme Owner" not in good


def test_preview_image_is_a_png(anon):
    r = anon.get("/api/auth/preview.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n" and len(r.content) > 5000


# --- SMTP ----------------------------------------------------------------------------------


class _SMTPHandler(socketserver.StreamRequestHandler):
    def _send(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode())

    def handle(self) -> None:
        box = self.server.box  # type: ignore[attr-defined]
        self._send("220 fake ESMTP")
        data_mode, lines = False, []
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            if data_mode:
                if line == ".":
                    box["data"] = "\r\n".join(lines)
                    data_mode = False
                    self._send("250 queued")
                else:
                    lines.append(line[1:] if line.startswith("..") else line)
                continue
            cmd = line.split(" ", 1)[0].upper()
            if cmd == "EHLO":
                self._send("250-fake")
                self._send("250 AUTH PLAIN")
            elif cmd == "AUTH":
                box["auth"] = base64.b64decode(line.split()[-1]).split(b"\0")[1:]
                self._send("235 ok")
            elif cmd in ("MAIL", "RCPT"):
                box.setdefault(cmd, []).append(line)
                self._send("250 ok")
            elif cmd == "DATA":
                data_mode = True
                self._send("354 go")
            elif cmd == "QUIT":
                self._send("221 bye")
                return
            else:
                self._send("250 ok")


@pytest.fixture
def smtp_server():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SMTPHandler)
    srv.box = {}  # type: ignore[attr-defined]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_smtp_delivery_plain_and_html(anon, two_tenants, smtp_server, monkeypatch, capsys):
    port = smtp_server.server_address[1]
    monkeypatch.setattr(settings, "smtp_url", f"smtp://mailer%40x.test:p%40ss@127.0.0.1:{port}"
                                              "?starttls=0")  # fmt: skip
    a, _ = two_tenants
    assert anon.post("/api/auth/magic-link", json={"email": a.email}).json() == {"sent": True}
    assert "[magic-link]" not in capsys.readouterr().out  # SMTP replaces the log
    box = smtp_server.box
    assert box["auth"] == [b"mailer@x.test", b"p@ss"]
    msg = email.message_from_string(box["data"])
    assert msg["To"] == a.email and msg["Subject"] == "Sign in to second-nature"
    parts = {p.get_content_type(): p.get_payload(decode=True).decode() for p in msg.walk()
             if not p.is_multipart()}  # fmt: skip
    link = re.search(r"http://\S+/api/auth/magic/[A-Za-z0-9_-]+", parts["text/plain"]).group(0)
    assert f'href="{link}"' in parts["text/html"] and ">Sign in</a>" in parts["text/html"]


def test_smtp_failure_is_logged_without_the_link(anon, two_tenants, monkeypatch, caplog, capsys):
    monkeypatch.setattr(settings, "smtp_url", "smtp://127.0.0.1:1?starttls=0")
    a, _ = two_tenants
    assert anon.post("/api/auth/magic-link", json={"email": a.email}).json() == {"sent": True}
    assert "SMTP failed" in caplog.text and "/api/auth/magic/" not in caplog.text
    assert "/api/auth/magic/" not in capsys.readouterr().out


# --- the person's own chat -----------------------------------------------------------------


def test_channel_delivery_only_to_chats_mapped_to_that_email(two_tenants, monkeypatch, capsys):
    a, b = two_tenants
    sent: list[tuple] = []

    def fake_send(self, chat_id, text, prompt=None):
        sent.append((chat_id, text))

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:tok")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHATS", f"111:{a.email},222:{b.email},333")
    monkeypatch.setenv("TELEGRAM_USER_EMAIL", b.email)
    monkeypatch.setattr(settings, "magic_link_via_channel", True)
    from backend.channels import telegram

    monkeypatch.setattr(telegram.TelegramChannel, "send", fake_send)
    assert auth_delivery.deliver(a.email, "http://x/api/auth/magic/abc") == ["log", "channel"]
    assert [c for c, _ in sent] == [111] and "http://x/api/auth/magic/abc" in sent[0][1]
    sent.clear()
    assert auth_delivery.deliver(b.email, "http://x/l") == ["log", "channel"]
    assert sorted(c for c, _ in sent) == [222, 333]  # explicit + the bare id acting as b
    sent.clear()
    assert auth_delivery.deliver("ghost@x.test", "http://x/l") == ["log"]  # no account: nothing
    assert sent == []
    capsys.readouterr()


def test_off_by_default(two_tenants, monkeypatch):
    monkeypatch.delenv("MAGIC_LINK_VIA_CHANNEL", raising=False)
    called = []
    monkeypatch.setattr(auth_delivery, "via_channel", lambda e, link: called.append(e) or True)
    assert auth_delivery.deliver(two_tenants[0].email, "http://x/l") == ["log"] and called == []


# --- how many, and off the request ---------------------------------------------------------


def test_sign_in_links_are_limited_per_email_and_per_address(anon, two_tenants, capsys):
    """Unlimited asks would let anyone fill a person's inbox (and the mail
    server's queue) from one place."""
    a, b = two_tenants
    for _ in range(5):
        assert anon.post("/api/auth/magic-link", json={"email": a.email}).status_code == 200
    r = anon.post("/api/auth/magic-link", json={"email": a.email})
    assert r.status_code == 429 and r.headers["retry-after"]
    assert anon.post("/api/auth/magic-link", json={"email": b.email}).status_code == 200
    # the same answer for an address with no account: nothing is disclosed
    for _ in range(5):
        assert anon.post("/api/auth/magic-link", json={"email": "ghost@x.test"}).status_code == 200
    assert anon.post("/api/auth/magic-link", json={"email": "ghost@x.test"}).status_code == 429
    capsys.readouterr()
    # one address asking for many emails
    there = TestClient(app, headers={"X-Forwarded-For": "203.0.113.9"})
    for i in range(20):
        assert there.post("/api/auth/magic-link", json={"email": f"p{i}@x.test"}).status_code == 200
    assert there.post("/api/auth/magic-link", json={"email": "p99@x.test"}).status_code == 429
    elsewhere = TestClient(app, headers={"X-Forwarded-For": "203.0.113.10"})
    assert elsewhere.post("/api/auth/magic-link", json={"email": "p99@x.test"}).status_code == 200
    assert len(re.findall(r"\[magic-link\]", capsys.readouterr().out)) == 21


def test_signup_links_count_too(db_ready, monkeypatch, capsys):
    monkeypatch.setattr(settings, "app_env", "prod")
    anon = TestClient(app, base_url="https://testserver")
    body = {"name": "Ada", "email": "ada@example.com"}
    for _ in range(5):
        assert anon.post("/api/auth/signup", json=body).json() == {"sent": True}
    assert anon.post("/api/auth/signup", json=body).status_code == 429
    capsys.readouterr()


def test_a_slow_mail_server_holds_up_no_request(anon, two_tenants, monkeypatch):
    """The link goes to one sender thread: the answer comes at once while the
    mail server takes its time, and the link still goes out."""
    import time

    monkeypatch.setattr(auth_delivery, "INLINE", False, raising=False)
    sent, release = [], threading.Event()

    def slow(email_, link):
        release.wait(10)
        sent.append(email_)
        return ["smtp"]

    monkeypatch.setattr(auth_delivery, "deliver", slow)
    a, _ = two_tenants
    t0 = time.monotonic()
    for _ in range(3):
        assert anon.post("/api/auth/magic-link", json={"email": a.email}).json() == {"sent": True}
    assert time.monotonic() - t0 < 5 and sent == []
    release.set()
    assert auth_delivery.wait_sent(10) and sent == [a.email] * 3
