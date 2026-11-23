"""/api/settings/llm: the key is write-only and never leaves the server."""

from __future__ import annotations

from backend import db, llm
from backend.session import Role, Session

SECRET = "sk-test-very-secret-123"


def test_get_defaults(client):
    body = client.get("/api/settings/llm").json()
    assert set(body) == {
        "provider",
        "cli",
        "base_url",
        "default_model",
        "apps",
        "prices",
        "key_set",
        "connected",
    }
    assert body["provider"] == "fake" and body["key_set"] is False and body["connected"] is False


def test_a_local_model_without_a_key_is_connected(client):
    """A model on this machine needs no key: it is connected, not "not connected"."""
    r = client.put("/api/settings/llm", json={"provider": "openai_compat",
                                              "base_url": "http://127.0.0.1:8090/v1", "default_model": "m"})  # fmt: skip
    assert r.status_code == 200, r.text
    body = client.get("/api/settings/llm").json()
    assert body["key_set"] is False and body["connected"] is True


def test_put_stores_key_write_only(client, two_tenants):
    a, b = two_tenants
    r = client.put(
        "/api/settings/llm",
        json={
            "provider": "openai_compat",
            "base_url": "http://localhost:11434/v1",
            "default_model": "local-model",
            "apps": {"research_ai": "small-model"},
            "prices": {"local-model": {"in": 0.5, "out": 1.5}},
            "api_key": SECRET,
        },
    )
    assert r.status_code == 200
    assert SECRET not in r.text
    body = r.json()
    assert body["key_set"] is True and body["provider"] == "openai_compat"
    assert body["apps"] == {"research_ai": "small-model"}
    assert body["prices"] == {"local-model": {"in": 0.5, "out": 1.5}}
    got = client.get("/api/settings/llm")
    assert SECRET not in got.text and got.json()["default_model"] == "local-model"
    with db.tenant_conn(a) as conn:
        assert (
            db.query_one(conn, "SELECT value FROM secrets WHERE key = 'llm_api_key'")["value"]
            == SECRET
        )
        assert llm.llm_config(conn)["key_set"] is True
    with db.tenant_conn(b) as conn:
        assert llm.llm_config(conn)["key_set"] is False

    # partial update keeps the key and other fields; "" clears the key
    client.put("/api/settings/llm", json={"default_model": "other"})
    assert client.get("/api/settings/llm").json()["key_set"] is True
    body = client.put("/api/settings/llm", json={"api_key": ""}).json()
    assert body["key_set"] is False and body["default_model"] == "other"


def test_put_validation_and_owner_only(client, two_tenants):
    assert client.put("/api/settings/llm", json={"provider": "other"}).status_code == 422
    assert client.put("/api/settings/llm", json={"base_url": "ftp://x"}).status_code == 422
    a, _ = two_tenants
    member = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.MEMBER)
    from backend.auth import current_session
    from backend.main import app

    app.dependency_overrides[current_session] = lambda: member
    try:
        assert client.put("/api/settings/llm", json={"default_model": "x"}).status_code == 403
        assert client.get("/api/settings/llm").status_code == 200
    finally:
        app.dependency_overrides.clear()
