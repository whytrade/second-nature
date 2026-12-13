"""The app answers only to its own names (DNS rebinding), and every answer
carries the browser security headers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.config import settings
from backend.main import app, host_allowed


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setattr(settings, "smtp_url", "")


def test_a_rebound_name_cannot_reach_this_machines_trust(db_ready):
    """A page on another site points its own name at 127.0.0.1: the browser
    then sends that name as Host, from this machine. It must not get the
    name-only start, the list of workspaces here, or a sign-in."""
    here = TestClient(app, client=("127.0.0.1", 5555))
    made = here.post("/api/auth/signup", json={"name": "Ada Moreno"}).json()
    rebound = TestClient(app, client=("127.0.0.1", 5555), base_url="http://evil.example:8000",
                         headers={"Origin": "http://evil.example:8000"})  # fmt: skip
    r = rebound.get("/api/auth/mode")
    assert r.status_code == 400 and r.text == "Unknown host"
    r = rebound.post(f"/api/auth/open/{made['tenant']['id']}")
    assert r.status_code == 400 and not rebound.cookies
    assert rebound.post("/api/auth/signup", json={"name": "Mallory"}).status_code == 400
    # the same machine by its own names still works
    for base in ("http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000",
                 "http://ada-laptop.local:5173"):  # fmt: skip
        ok = TestClient(app, client=("127.0.0.1", 5555), base_url=base)
        assert ok.get("/api/auth/mode").json()["this_machine"] is True, base


def test_the_public_name_is_answered(db_ready, monkeypatch):
    monkeypatch.setattr(settings, "public_url", "https://work.example.org")
    c = TestClient(app, base_url="https://work.example.org")
    assert c.get("/api/health").status_code == 200
    assert TestClient(app, base_url="https://other.example.org").get("/api/health").status_code == 400


@pytest.mark.parametrize(
    "host,ok",
    [
        ("localhost", True), ("LOCALHOST:8000", True), ("app.localhost:5173", True),
        ("127.0.0.1:8000", True), ("192.168.1.20:5173", True), ("[::1]:8000", True),
        ("[fe80::1%25en0]", True), ("ada-mac.local", True), ("ada-mac.local.:5173", True),
        ("work.example.org", True), ("work.example.org:443", True), ("work.example.org.", True),
        ("", False), ("evil.example", False), ("localhost.evil.example", False),
        ("127.0.0.1.nip.io", False), ("evil.example:8000", False), ("local", False),
    ],
)  # fmt: skip
def test_host_names(monkeypatch, host, ok):
    monkeypatch.setattr(settings, "public_url", "https://work.example.org")
    monkeypatch.setattr(settings, "public_url_address", "")
    assert host_allowed(host) is ok


def test_every_answer_carries_the_security_headers(client):
    for path in ("/api/health", "/api/auth/me", "/api/nothing-here"):
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff", path
        assert h["x-frame-options"] == "SAMEORIGIN"
        assert h["content-security-policy"] == "frame-ancestors 'self'"
        assert h["referrer-policy"] == "same-origin"


def test_a_routes_own_header_wins(client):
    # the sign-in link page sets its own Referrer-Policy; it is kept, not doubled
    r = client.get("/api/auth/magic/" + "a" * 32)
    assert r.headers.get_list("referrer-policy") == ["same-origin"]
    assert r.headers.get_list("x-content-type-options") == ["nosniff"]
