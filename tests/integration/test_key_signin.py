"""Sign in for a key through the API (backend/key_signin.py, routers/plans.py):
the row on /settings/providers and /settings/plans, Log in (owner, this
machine, ALLOW_PLAN_CLI), the callback that stores the key exactly as a pasted
one and points the workspace at the endpoint, and the state + PKCE verifier
bound to the session, single use, short-lived. Both HTTP calls (the code
exchange and the model list) go to an httpx MockTransport — never the real
service."""

from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import auth, db, key_signin
from backend.auth import current_session
from backend.config import settings
from backend.main import app
from backend.routers import settings as settings_router
from backend.session import Role, Session

BASE = "https://openrouter.ai/api/v1"
ISSUED = "sk-or-v1-issued0123456789abcdef0123456789"
CODE = "code-from-the-provider-0123456789"
AWAY = {"X-Forwarded-For": "203.0.113.9"}
CALLBACK = "/api/settings/plans/openrouter/callback"


class Provider:
    """The provider's two endpoints, faked: it remembers the challenge it was
    shown and only issues a key for that code + a verifier that hashes to it."""

    def __init__(self, listed: list[str]):
        self.listed = listed
        self.challenge = ""
        self.exchanges: list[dict] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/api/v1/auth/keys":
            body = json.loads(req.content)
            self.exchanges.append(body)
            ok = (
                body["code"] == CODE
                and key_signin.challenge(body["code_verifier"]) == self.challenge
            )
            return httpx.Response(200, json={"key": ISSUED}) if ok else httpx.Response(403, json={})
        if req.method == "GET" and req.url.path == "/api/v1/models":
            assert req.headers["authorization"] == f"Bearer {ISSUED}"
            return httpx.Response(200, json={"data": [{"id": m} for m in self.listed]})
        return httpx.Response(404)


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(settings, "allow_plan_cli", True)
    fake = Provider(["x/first", "openai/gpt-5.5", "~anthropic/claude-opus-latest"])
    transport = httpx.MockTransport(fake)
    monkeypatch.setattr(key_signin, "_transport", transport)
    monkeypatch.setattr(settings_router, "_transport", transport)
    key_signin.forget()
    yield fake
    key_signin.forget()


def _row(body: dict) -> dict:
    return next(r for r in body["plans"] if r["key"] == "openrouter")


def _log_in(client: TestClient, provider: Provider) -> str:
    body = client.post("/api/settings/plans/openrouter/login").json()
    go = urlsplit(body["go"])
    q = {k: v[0] for k, v in parse_qs(go.query).items()}
    assert (go.scheme, go.netloc, go.path) == ("https", "openrouter.ai", "/auth")
    assert q["callback_url"] == f"{settings.public_url.rstrip('/')}{CALLBACK}"
    assert q["code_challenge_method"] == "S256"
    provider.challenge = q["code_challenge"]
    return q["state"]


def _stored(session: Session) -> str | None:
    with db.tenant_conn(session) as conn:
        row = db.query_one(conn, "SELECT value FROM secrets WHERE key = %s", ("llm_api_key",))
    return row["value"] if row else None


def test_log_in_stores_the_key_like_a_pasted_one(client, two_tenants, provider, caplog):
    caplog.set_level(logging.DEBUG)
    a, b = two_tenants
    body = client.get("/api/settings/providers").json()
    tile = next(p for p in body["providers"] if p["key"] == "openrouter")
    assert tile["sign_in"] is True  # the flag only: the provider's endpoints stay server-side
    assert tile["cli"] == {"key": "openrouter", "provider": "openrouter", "state": "log_in",
                           "link": None, "models": []}  # fmt: skip

    state = _log_in(client, provider)
    r = client.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/welcome"  # not onboarded yet
    assert _stored(a) == ISSUED and _stored(b) is None
    cfg = client.get("/api/settings/llm").json()
    assert (cfg["provider"], cfg["base_url"], cfg["default_model"], cfg["key_set"]) == (
        "openai_compat", BASE, "~anthropic/claude-opus-latest", True,
    )  # fmt: skip
    plans = client.get("/api/settings/plans").json()
    assert _row(plans)["state"] == "signed_in"
    for answer in (cfg, plans, client.get("/api/settings/providers").json()):
        assert ISSUED not in json.dumps(answer)  # never returned to the browser
    assert ISSUED not in caplog.text  # the key is never logged
    server = [r.getMessage() for r in caplog.records if not r.name.startswith("httpx")]
    assert not any(CODE in m for m in server)  # (the test client logs its own request line)

    # single use: the same callback again exchanges nothing
    client.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
    assert len(provider.exchanges) == 1


def test_onboarded_comes_back_to_connections(client, two_tenants, provider):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE tenants SET onboarded_at = now() WHERE id = %s", (a.tenant_id,))
    state = _log_in(client, provider)
    r = client.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
    assert r.headers["location"] == "/settings/connections"


def test_another_session_cannot_finish_it(client, two_tenants, provider):
    a, b = two_tenants
    state = _log_in(client, provider)
    for other in (auth.create_session(a.user_id, a.tenant_id),  # the same person, another browser
                  auth.create_session(b.user_id, b.tenant_id)):  # fmt: skip
        c = TestClient(app)
        c.cookies.set(auth.COOKIE, other)
        r = c.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
        assert r.status_code == 303
    assert provider.exchanges == [] and _stored(a) is None and _stored(b) is None
    # …and the state is used up: the browser that pressed Log in cannot reuse it either
    client.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
    assert provider.exchanges == [] and _stored(a) is None


def test_expired_denied_or_wrong_code_changes_nothing(client, two_tenants, provider, monkeypatch):
    a, _ = two_tenants
    monkeypatch.setattr(key_signin, "PENDING_TTL", -1.0)
    state = _log_in(client, provider)
    client.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
    monkeypatch.setattr(key_signin, "PENDING_TTL", 600.0)
    client.get(CALLBACK, follow_redirects=False)  # denied: no code, no state
    state = _log_in(client, provider)
    client.get(CALLBACK, params={"code": "another-code", "state": state}, follow_redirects=False)
    assert len(provider.exchanges) == 1  # only the wrong code reached the provider
    assert _stored(a) is None
    assert _row(client.get("/api/settings/plans").json())["state"] == "log_in"


def test_the_model_comes_from_the_live_list_never_a_written_name(client, two_tenants, provider):
    provider.listed = ["x/first", "y/second"]  # none of the known families
    state = _log_in(client, provider)
    client.get(CALLBACK, params={"code": CODE, "state": state}, follow_redirects=False)
    assert client.get("/api/settings/llm").json()["default_model"] in provider.listed


def test_only_from_this_machine_the_owner_and_with_the_flag(
    client, two_tenants, provider, monkeypatch
):
    r = client.post("/api/settings/plans/openrouter/login", headers=AWAY)
    assert r.status_code == 403 and key_signin._pending == {}
    a, _ = two_tenants
    member = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.MEMBER)
    app.dependency_overrides[current_session] = lambda: member
    try:
        assert client.post("/api/settings/plans/openrouter/login").status_code == 403
        assert client.get(CALLBACK, params={"code": CODE, "state": "x"}).status_code == 403
    finally:
        app.dependency_overrides.clear()
    monkeypatch.setattr(settings, "allow_plan_cli", False)
    assert client.post("/api/settings/plans/openrouter/login").status_code == 403
    tile = next(p for p in client.get("/api/settings/providers").json()["providers"]
                if p["key"] == "openrouter")  # fmt: skip
    assert "cli" not in tile  # no row without the plan tab
    assert provider.exchanges == []
