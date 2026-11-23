"""A pasted key through the API: POST /api/settings/llm/key recognises whose it
is (by shape, or by asking only the listed providers' own model lists), lists
what it can use and picks the model to start on; the key is never returned,
never sent anywhere but the provider list's own endpoints, and a stored key
only to the endpoint it was saved for. Also the plain ``reason`` on a failed
check, the rate cap, and a saved key dropped when the endpoint changes. Every
HTTP call goes to an httpx MockTransport (never a real provider)."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.auth import current_session
from backend.main import app
from backend.routers import settings as settings_router
from backend.session import Role, Session

from ..unit.test_model_pick import ANTHROPIC_LIST, GOOGLE_LIST, OPENAI_LIST, OPENROUTER_LIST

ANTHROPIC_KEY = "sk-ant-api03-" + "FAKEfake" * 10 + "-AA"
OPENROUTER_KEY = "sk-or-v1-" + "0123456789abcdef" * 4
GOOGLE_KEY = "AIza" + "SyFAKE-not_a_real_key_0123456789abc"
PROJECT_KEY = "sk-proj-" + "FAKEfake" * 20
OLD_KEY = "sk-" + "FAKEfakeT3BlbkFJ" * 3
ODD_KEY = "zz-fake-unknown-shape-0123456789"

HOSTS = {
    "api.anthropic.com": ANTHROPIC_LIST,
    "api.openai.com": OPENAI_LIST,
    "generativelanguage.googleapis.com": GOOGLE_LIST,
    "openrouter.ai": OPENROUTER_LIST,
}


class Providers:
    """The four providers' model lists, faked. ``accepts[host]`` is the one key
    that host takes (any key, for the public list); ``status`` overrides."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.accepts: dict[str, str | None] = {}
        self.status: dict[str, int] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        host = req.url.host
        if host not in HOSTS:
            return httpx.Response(404)
        if host in self.status:
            return httpx.Response(self.status[host], json={"error": {"message": "nope"}})
        sent = req.headers.get("x-api-key") or req.headers.get("authorization", "")
        sent = sent.removeprefix("Bearer ")
        want = self.accepts.get(host)
        if host != "openrouter.ai" and (not want or sent != want):
            return httpx.Response(401, json={"error": {"message": "invalid key"}})
        return httpx.Response(200, json=HOSTS[host])

    def hosts(self) -> list[str]:
        return sorted({r.url.host for r in self.seen})


@pytest.fixture
def providers(monkeypatch):
    fake = Providers()
    monkeypatch.setattr(settings_router, "_transport", httpx.MockTransport(fake))
    return fake


def _key(client: TestClient, **body) -> dict:
    r = client.post("/api/settings/llm/key", json=body)
    assert r.status_code == 200, r.text
    for k in (ANTHROPIC_KEY, OPENROUTER_KEY, GOOGLE_KEY, PROJECT_KEY, OLD_KEY, ODD_KEY):
        assert k not in r.text  # never comes back
    return r.json()


def test_a_key_is_known_by_its_shape_and_only_its_provider_is_asked(client, providers, caplog):
    caplog.set_level(logging.DEBUG)
    providers.accepts["api.anthropic.com"] = ANTHROPIC_KEY
    got = _key(client, api_key=ANTHROPIC_KEY)
    assert (got["provider"], got["how"], got["problem"], got["listed"]) == (
        "anthropic", "shape", None, True)  # fmt: skip
    assert got["recommended"] == "claude-opus-4-1-20250805"
    assert got["choices"][:3] == ["claude-opus-4-1-20250805", "claude-sonnet-4-5-20250929",
                                  "claude-haiku-4-5-20251001"]  # fmt: skip
    assert providers.hosts() == ["api.anthropic.com"]
    req = providers.seen[0]
    assert str(req.url) == "https://api.anthropic.com/v1/models?limit=1000"
    assert req.headers["x-api-key"] == ANTHROPIC_KEY and "authorization" not in req.headers
    assert req.headers["anthropic-version"]
    assert ANTHROPIC_KEY not in caplog.text  # never logged
    assert ANTHROPIC_KEY not in str(req.url)  # never in a URL

    providers.seen.clear()
    providers.accepts["generativelanguage.googleapis.com"] = GOOGLE_KEY
    got = _key(client, api_key=GOOGLE_KEY)
    assert (got["provider"], got["recommended"]) == ("google", "gemini-2.5-pro")
    assert providers.hosts() == ["generativelanguage.googleapis.com"]
    assert providers.seen[0].headers["authorization"] == f"Bearer {GOOGLE_KEY}"
    assert "key=" not in str(providers.seen[0].url)

    providers.seen.clear()
    providers.accepts["api.openai.com"] = PROJECT_KEY
    got = _key(client, api_key=PROJECT_KEY)
    assert (got["provider"], got["how"], got["recommended"]) == ("openai", "shape", "gpt-5.5")
    assert providers.hosts() == ["api.openai.com"]


def test_the_public_list_proves_nothing_and_is_never_tried(client, providers):
    got = _key(client, api_key=OPENROUTER_KEY)  # its shape says whose; its list needs no key
    assert (got["provider"], got["how"], got["recommended"]) == (
        "openrouter", "shape", "~anthropic/claude-opus-latest")  # fmt: skip
    providers.seen.clear()
    # a key of no known shape is a secret of unknown origin: sent to no one
    providers.accepts["generativelanguage.googleapis.com"] = ODD_KEY
    got = _key(client, api_key=ODD_KEY)
    assert (got["provider"], got["problem"]) == (None, "unknown_key")
    assert providers.hosts() == []
    # ... until the person names a provider: then to that one only
    got = _key(client, api_key=ODD_KEY, provider="google")
    assert (got["provider"], got["how"]) == ("google", "tried")
    assert providers.hosts() == ["generativelanguage.googleapis.com"]


def test_an_ambiguous_shape_is_settled_by_asking(client, providers):
    providers.accepts["api.openai.com"] = OLD_KEY
    got = _key(client, api_key=OLD_KEY)
    assert (got["provider"], got["how"], got["recommended"]) == ("openai", "tried", "gpt-5.5")
    assert providers.hosts() == ["api.openai.com"]
    # both answer: the person's hint goes first
    providers.accepts["api.openai.com"] = ODD_KEY
    providers.accepts["generativelanguage.googleapis.com"] = ODD_KEY
    assert _key(client, api_key=ODD_KEY, provider="google")["provider"] == "google"
    assert _key(client, api_key=ODD_KEY, provider="openai")["provider"] == "openai"


def test_turned_down_everywhere_names_no_one(client, providers):
    got = _key(client, api_key=ODD_KEY)
    assert (got["provider"], got["problem"], got["models"]) == (None, "unknown_key", [])
    providers.seen.clear()
    providers.accepts.clear()
    got = _key(client, api_key=OLD_KEY)  # asked and turned down: not assumed to be anyone's
    assert (got["provider"], got["problem"]) == (None, "unknown_key")


def test_a_known_shape_turned_down_says_why_and_offers_no_names(client, providers):
    got = _key(client, api_key=ANTHROPIC_KEY)  # not the key that host takes
    assert (got["provider"], got["problem"], got["listed"]) == ("anthropic", "wrong_key", False)
    assert (got["recommended"], got["models"]) == ("", [])  # no name is written in the app
    providers.status["api.anthropic.com"] = 402
    assert _key(client, api_key=ANTHROPIC_KEY)["problem"] == "no_credit"


def test_not_a_key_and_no_network_under_test(client, providers, monkeypatch):
    got = _key(client, api_key="my key is in the other window")
    assert got["problem"] == "not_a_key" and providers.seen == []
    monkeypatch.setattr(settings_router, "_transport", None)  # APP_ENV=test: nothing goes out
    got = _key(client, api_key=ANTHROPIC_KEY)
    assert (got["provider"], got["problem"]) == ("anthropic", "unreachable")
    assert providers.seen == []


def test_the_stored_key_lists_only_for_its_own_provider(client, providers):
    providers.accepts["api.anthropic.com"] = ANTHROPIC_KEY
    client.put("/api/settings/llm", json={
        "provider": "openai_compat", "base_url": "https://api.anthropic.com/v1/",
        "default_model": "claude-opus-4-1-20250805", "api_key": ANTHROPIC_KEY})  # fmt: skip
    got = _key(client, provider="anthropic")
    assert (got["provider"], got["how"], got["listed"]) == ("anthropic", "stored", True)
    assert providers.seen[-1].headers["x-api-key"] == ANTHROPIC_KEY
    providers.seen.clear()
    got = _key(client, provider="openai")  # saved on another provider: its key never goes there
    assert (got["how"], got["listed"], providers.seen) == (None, False, [])
    assert (got["recommended"], got["models"]) == ("", [])
    assert client.post("/api/settings/llm/key", json={}).status_code == 422
    assert client.post("/api/settings/llm/key", json={"provider": "custom"}).status_code == 422


def test_a_new_endpoint_without_a_new_key_drops_the_old_one(client, two_tenants):
    a, _ = two_tenants
    client.put("/api/settings/llm", json={
        "provider": "openai_compat", "base_url": "https://api.anthropic.com/v1/",
        "default_model": "m", "api_key": ANTHROPIC_KEY})  # fmt: skip
    # the model alone: the key stays
    assert client.put("/api/settings/llm", json={"default_model": "n"}).json()["key_set"] is True
    body = client.put("/api/settings/llm", json={
        "provider": "openai_compat", "base_url": "https://api.anthropic.com/v1", "default_model": "o",
    }).json()  # fmt: skip
    assert body["key_set"] is True  # the same endpoint, written differently
    body = client.put("/api/settings/llm", json={
        "provider": "openai_compat", "base_url": "http://localhost:11434/v1", "default_model": "p",
    }).json()  # fmt: skip
    assert body["key_set"] is False
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT key FROM secrets") == []


def test_a_failed_check_carries_its_plain_reason(client, monkeypatch):
    monkeypatch.setattr(
        "backend.netguard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    answers = {"status": 401, "message": "Incorrect API key provided"}

    def handler(req: httpx.Request) -> httpx.Response:
        if answers["status"] == 0:
            raise httpx.ConnectError("no route")
        return httpx.Response(answers["status"], json={"error": {"message": answers["message"]}})

    monkeypatch.setattr(settings_router, "_transport", httpx.MockTransport(handler))
    body = {"base_url": "https://api.openai.com/v1", "model": "gpt-5.5", "api_key": PROJECT_KEY}

    def check() -> dict:
        r = client.post("/api/settings/llm/test", json=body)
        assert PROJECT_KEY not in r.text
        return r.json()

    assert check()["reason"] == "wrong_key"
    answers.update(status=429, message="You exceeded your current quota, check billing")
    assert check()["reason"] == "no_credit"
    answers.update(status=404, message="The model does not exist")
    assert check()["reason"] == "no_model"
    answers.update(status=0)
    assert check()["reason"] == "unreachable"


def test_owner_only_and_capped(client, two_tenants, providers, monkeypatch):
    a, _ = two_tenants
    member = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.MEMBER)
    app.dependency_overrides[current_session] = lambda: member
    try:
        assert TestClient(app).post("/api/settings/llm/key",
                                    json={"api_key": ANTHROPIC_KEY}).status_code == 403  # fmt: skip
    finally:
        app.dependency_overrides.clear()
    assert providers.seen == []
    monkeypatch.setitem(settings_router.RATE, "key", 3)
    for _ in range(3):
        _key(client, provider="openai")
    r = client.post("/api/settings/llm/key", json={"api_key": ANTHROPIC_KEY})
    assert r.status_code == 429 and json.loads(r.text)["detail"] == "Too many tries. Wait a minute."
    assert providers.seen == []
