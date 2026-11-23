"""Connections: POST /api/settings/llm/test (mocked transport — never a real
model), GET /api/settings/system (no secrets), GET /api/settings/providers,
POST /api/settings/people."""

from __future__ import annotations

import json

import httpx
import pytest

from backend import db
from backend.config import settings
from backend.routers import settings as settings_router

SECRET = "sk-test-connection-secret-42"


@pytest.fixture
def public_dns(monkeypatch):
    monkeypatch.setattr(
        "backend.netguard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )


@pytest.fixture
def transport(monkeypatch):
    seen: list[httpx.Request] = []
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if state["status"] != 200:
            return httpx.Response(
                state["status"],
                json={
                    "error": {
                        "message": "Incorrect API key provided",
                        "type": "invalid_request_error",
                    }
                },
            )
        body = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": body["model"] + "-0601",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8},
        })  # fmt: skip

    monkeypatch.setattr(settings_router, "_transport", httpx.MockTransport(handler))
    return seen, state


def test_test_button_makes_one_call(client, two_tenants, public_dns, transport):
    a, _ = two_tenants
    seen, state = transport
    r = client.post(
        "/api/settings/llm/test",
        json={"base_url": "https://llm.example.com/v1", "model": "m-small", "api_key": SECRET},
    )
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True and body["model"] == "m-small-0601"
    assert isinstance(body["latency_ms"], int) and "error" not in body
    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == "https://llm.example.com/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {SECRET}"
    assert json.loads(req.content)["max_tokens"] == 8
    assert SECRET not in r.text
    with db.tenant_conn(a) as conn:  # the spend is recorded like any call
        row = db.query_one(conn, "SELECT app, tokens_in, tokens_out FROM llm_calls")
        assert (row["app"], row["tokens_in"], row["tokens_out"]) == ("connection_test", 7, 1)
        # testing never saves anything
        assert db.query(conn, "SELECT key FROM secrets") == []

    state["status"] = 401
    body = client.post(
        "/api/settings/llm/test",
        json={"base_url": "https://llm.example.com/v1", "model": "m-small", "api_key": SECRET},
    ).json()
    assert body["ok"] is False and body["error"] == "401 Incorrect API key provided"


def test_stored_key_only_goes_to_its_own_endpoint(client, public_dns, transport):
    seen, _ = transport
    client.put("/api/settings/llm", json={"provider": "openai_compat", "base_url": "https://llm.example.com/v1",
                                          "default_model": "m1", "api_key": SECRET})  # fmt: skip
    assert client.post("/api/settings/llm/test", json={}).json()["ok"] is True
    assert seen[-1].headers["authorization"] == f"Bearer {SECRET}"
    # a different endpoint typed into the form never receives the stored key
    client.post("/api/settings/llm/test", json={"base_url": "https://other.example.net/v1"})
    assert SECRET not in seen[-1].headers["authorization"]
    assert str(seen[-1].url).startswith("https://other.example.net/v1/")


def test_test_button_guards(client, two_tenants, monkeypatch):
    # fake provider, nothing configured: nothing to call
    assert client.post("/api/settings/llm/test", json={}).json() == {
        "ok": True, "model": "fake", "latency_ms": 0, "provider": "fake",
    }  # fmt: skip
    assert (
        client.post("/api/settings/llm/test", json={"base_url": "https://x.example/v1"}).status_code
        == 422
    )
    r = client.post(
        "/api/settings/llm/test", json={"base_url": "http://169.254.169.254/v1", "model": "m"}
    )
    assert r.status_code == 400
    # under APP_ENV=test with no mocked transport the probe refuses to call out
    monkeypatch.setattr(
        "backend.netguard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    body = client.post(
        "/api/settings/llm/test", json={"base_url": "https://x.example/v1", "model": "m"}
    ).json()
    assert body["ok"] is False and "APP_ENV=test" in body["error"]

    from fastapi.testclient import TestClient

    from backend.auth import current_session
    from backend.main import app
    from backend.session import Role, Session

    a, _ = two_tenants
    member = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.MEMBER)
    app.dependency_overrides[current_session] = lambda: member
    try:
        c = TestClient(app)
        assert c.post("/api/settings/llm/test", json={}).status_code == 403
        assert c.get("/api/settings/system").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_system_facts_hold_no_secrets(client, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", SECRET)
    body = client.get("/api/settings/system")
    assert body.status_code == 200
    text = body.text
    assert SECRET not in text
    db_url = settings.database_url
    password = db_url.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]
    assert f":{password}@" not in text and "postgresql://" not in text
    j = body.json()
    assert set(j) >= {"database", "data", "bind_host", "private", "app_env", "worker", "versions"}
    assert j["database"]["host"] == "localhost" and j["database"]["local"] is True
    assert "user" not in j["database"] and "password" not in j["database"]
    assert j["app_env"] == "test" and j["private"] is True
    assert j["worker"]["inline"] is False
    assert j["versions"]["postgres"].split(".")[0].isdigit()


def test_providers(client):
    body = client.get("/api/settings/providers").json()
    tiles = [p for p in body["providers"] if not p.get("plan_only")]  # plan_only: names a plan row
    keys = [p["key"] for p in tiles]
    # the hosted ones first (a pasted key names its own); the expert ways last
    assert keys[-2:] == ["custom", "local"] and len(keys) == 6
    # the key rules stay on the server
    for p in body["providers"]:
        assert not {"keys", "list", "pick"} & set(p) and p.get("sign_in", True) is True
    local = next(p for p in body["providers"] if p["key"] == "local")
    assert local["needs_key"] is False and local["local"] is True
    assert body["local_allowed"] is True  # on in dev/test
    assert all(
        p["base_url"].startswith("https://") for p in tiles if p["kind"] in ("lab", "aggregator")
    )


def test_add_person(client, two_tenants):
    a, b = two_tenants
    r = client.post("/api/settings/people", json={"name": "Sam Rivera", "title": "Editor"})
    assert r.status_code == 200
    assert any(p["name"] == "Sam Rivera" for p in r.json()["people"])
    client.post("/api/settings/people", json={"name": "sam rivera"})  # deduped
    with db.tenant_conn(a) as conn:
        assert (
            db.query_one(conn, "SELECT count(*) AS n FROM people WHERE lower(name) = 'sam rivera'")[
                "n"
            ]
            == 1
        )
        assert db.query(conn, "SELECT tool FROM tool_call_log") == [{"tool": "people.add"}]
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM people WHERE name = 'Sam Rivera'") == []
