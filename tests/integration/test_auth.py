"""Auth: signup (the one tenant-minting door), dev-login, magic link, me, logout."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from backend import auth, db
from backend.config import settings
from backend.main import app


@pytest.fixture
def anon(db_ready):
    return TestClient(app)


def test_signup_provisions_tenant_user_inbox_and_person(anon):
    r = anon.post(
        "/api/auth/signup", json={"name": "Ada", "email": "Ada@Example.com", "org_name": "Ada Labs"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["email"] == "ada@example.com" and body["user"]["role"] == "owner"
    assert body["tenant"] == {"id": body["tenant"]["id"], "name": "Ada Labs", "color": None,
                              "logo": None, "onboarded": False}  # fmt: skip
    assert body["user"]["color"] is None  # none chosen yet: the screen picks one from the name
    assert anon.cookies.get(auth.COOKIE)
    with db.admin_conn() as conn:
        tid = body["tenant"]["id"]
        t = db.query_one(conn, "SELECT slug FROM tenants WHERE id = %s", (tid,))
        inbox = db.query(conn, "SELECT key, is_inbox FROM projects WHERE tenant_id = %s", (tid,))
        people = db.query(
            conn, "SELECT name, kind, user_id FROM people WHERE tenant_id = %s", (tid,)
        )
    assert t["slug"] == "ada-labs"
    assert inbox == [{"key": "INBOX", "is_inbox": True}]
    assert (
        len(people) == 1
        and people[0]["kind"] == "human"
        and str(people[0]["user_id"]) == body["user"]["id"]
    )


def test_a_persons_name_is_never_the_workspace_name(anon):
    r = anon.post("/api/auth/signup", json={"name": "Dana Ortiz", "email": "dana@example.com"})
    assert r.json()["user"]["name"] == "Dana Ortiz" and r.json()["tenant"]["name"] == "Workspace"


def test_signup_is_idempotent_per_email(anon):
    first = anon.post("/api/auth/signup", json={"name": "Ada", "email": "ada@example.com"}).json()
    again = TestClient(app).post(
        "/api/auth/signup", json={"name": "Other", "email": "ADA@example.com"}
    )
    assert again.status_code == 200
    assert again.json()["tenant"]["id"] == first["tenant"]["id"]
    assert again.json()["user"]["name"] == "Ada"
    with db.admin_conn() as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"] == 1
        assert db.query_one(conn, "SELECT count(*) AS n FROM users")["n"] == 1


def _link_token(capsys) -> str:
    return re.findall(r"/api/auth/magic/(\S+)", capsys.readouterr().out)[-1]


def test_prod_signup_creates_nothing_until_link_consumed(db_ready, monkeypatch, capsys):
    monkeypatch.setattr(settings, "app_env", "prod")
    anon = TestClient(app, base_url="https://testserver")  # prod cookies are Secure
    r = anon.post(
        "/api/auth/signup", json={"name": "Ada", "email": "ada@example.com", "org_name": "Ada Labs"}
    )
    assert r.status_code == 200 and r.json() == {"sent": True}
    assert not anon.cookies.get(auth.COOKIE)
    with db.admin_conn() as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"] == 0
    token = _link_token(capsys)
    r = anon.post(f"/api/auth/magic/{token}", headers={"Accept": "application/json"})
    assert r.status_code == 200, r.text
    assert r.json()["tenant"]["name"] == "Ada Labs" and r.json()["user"]["role"] == "owner"
    assert anon.get("/api/auth/me").json()["user"]["email"] == "ada@example.com"


def test_prod_signup_cannot_preclaim_someone_elses_email(db_ready, monkeypatch, capsys):
    """Review probe: an attacker signing up with the victim's email used to get
    a session on the tenant the victim later landed in."""
    monkeypatch.setattr(settings, "app_env", "prod")
    attacker = TestClient(app, base_url="https://testserver")
    r = attacker.post("/api/auth/signup", json={"name": "x", "email": "victim@corp.test"})
    assert r.json() == {"sent": True} and not attacker.cookies.get(auth.COOKIE)
    attacker_token = _link_token(capsys)  # delivered to the victim's inbox, not the attacker
    victim = TestClient(app, base_url="https://testserver")
    assert victim.post(
        "/api/auth/signup", json={"name": "V", "email": "victim@corp.test", "org_name": "Mine"}
    ).json() == {"sent": True}
    victim_token = _link_token(capsys)
    victim.post(f"/api/auth/magic/{victim_token}", follow_redirects=False)
    me_v = victim.get("/api/auth/me").json()
    assert me_v["tenant"]["name"] == "Mine"
    assert attacker.get("/api/auth/me").status_code == 401
    # The earlier (attacker-initiated) link now just signs the owner in; no 2nd tenant.
    victim.post(f"/api/auth/magic/{attacker_token}", follow_redirects=False)
    with db.admin_conn() as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"] == 1


def test_prod_signup_existing_email_does_not_disclose(anon, monkeypatch):
    anon.post("/api/auth/signup", json={"name": "Ada", "email": "ada@example.com"})
    monkeypatch.setattr(settings, "app_env", "prod")
    r = TestClient(app).post("/api/auth/signup", json={"name": "X", "email": "ada@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True}


def test_slug_collision_gets_suffix(anon):
    anon.post("/api/auth/signup", json={"name": "A", "email": "a@x.test", "org_name": "Same"})
    TestClient(app).post(
        "/api/auth/signup", json={"name": "B", "email": "b@x.test", "org_name": "Same"}
    )
    with db.admin_conn() as conn:
        slugs = [r["slug"] for r in db.query(conn, "SELECT slug FROM tenants ORDER BY slug")]
    assert slugs == ["same", "same-2"]


def test_signup_validates_input(anon):
    r = anon.post("/api/auth/signup", json={"name": "", "email": "nope"})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)


def test_me_requires_auth(anon):
    r = anon.get("/api/auth/me")
    assert r.status_code == 401 and r.json() == {"detail": "not signed in"}
    anon.cookies.set(auth.COOKIE, "garbage")
    assert anon.get("/api/auth/me").status_code == 401


def test_me_returns_own_user_and_tenant(client, two_tenants):
    a, _ = two_tenants
    r = client.get("/api/auth/me")
    assert r.status_code == 200
    assert r.json()["user"]["id"] == str(a.user_id)
    assert r.json()["tenant"]["id"] == str(a.tenant_id)


def test_bearer_token_works(two_tenants, db_ready):
    a, _ = two_tenants
    token = auth.create_session(a.user_id, a.tenant_id)
    r = TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["user"]["id"] == str(a.user_id)


def test_dev_login(anon, two_tenants):
    a, _ = two_tenants
    r = anon.post("/api/auth/dev-login", json={"email": a.email})
    assert r.status_code == 200 and r.json()["tenant"]["id"] == str(a.tenant_id)
    assert anon.get("/api/auth/me").status_code == 200
    assert anon.post("/api/auth/dev-login", json={"email": "nobody@x.test"}).status_code == 404


def test_dev_login_disabled_in_prod(anon, two_tenants, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    assert anon.post("/api/auth/dev-login", json={"email": two_tenants[0].email}).status_code == 404


def test_dev_login_refuses_non_loopback_clients(two_tenants, db_ready):
    remote = TestClient(app, client=("203.0.113.9", 5555))
    assert remote.post("/api/auth/dev-login", json={"email": two_tenants[0].email}).status_code == 404
    local = TestClient(app, client=("127.0.0.1", 5555))
    assert local.post("/api/auth/dev-login", json={"email": two_tenants[0].email}).status_code == 200


def test_dev_tick_needs_loopback_or_session(two_tenants, db_ready, monkeypatch):
    remote = TestClient(app, client=("203.0.113.9", 5555))
    assert remote.post("/api/dev/tick").status_code == 404
    token = auth.create_session(two_tenants[0].user_id, two_tenants[0].tenant_id)
    r = remote.post("/api/dev/tick", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert TestClient(app, client=("127.0.0.1", 1)).post("/api/dev/tick").status_code == 200
    monkeypatch.setattr(settings, "app_env", "prod")
    assert TestClient(app, client=("127.0.0.1", 1)).post("/api/dev/tick").status_code == 404


def test_app_env_defaults_to_prod(monkeypatch):
    from backend.config import Settings

    monkeypatch.delenv("APP_ENV", raising=False)
    assert Settings(_env_file=None).app_env == "prod"


def test_logout_revokes_session(client):
    assert client.get("/api/auth/me").status_code == 200
    token = client.cookies.get(auth.COOKIE)
    assert client.post("/api/auth/logout").json() == {"ok": True}
    assert auth.resolve_token(token) is None
    other = TestClient(app)
    other.cookies.set(auth.COOKIE, token)
    assert other.get("/api/auth/me").status_code == 401


def test_magic_link_flow(anon, two_tenants, capsys):
    a, _ = two_tenants
    r = anon.post("/api/auth/magic-link", json={"email": a.email})
    assert r.json() == {"sent": True}
    out = capsys.readouterr().out
    token = re.search(r"/api/auth/magic/(\S+)", out).group(1)

    # GET only renders a confirm page: it neither consumes the link nor signs in
    # (mail scanners prefetch links; a GET must not be a login).
    page = anon.get(f"/api/auth/magic/{token}", follow_redirects=False)
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert f'action="/api/auth/magic/{token}"' in page.text and page.headers["cache-control"] == "no-store"
    assert not anon.cookies.get(auth.COOKIE)
    assert anon.get(f"/api/auth/magic/{token}").status_code == 200  # still unused

    r = anon.post(f"/api/auth/magic/{token}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert anon.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)
    # single use
    assert (
        TestClient(app).post(f"/api/auth/magic/{token}", follow_redirects=False).status_code == 400
    )


def test_magic_link_post_refuses_cross_site_origin(anon, two_tenants, capsys):
    anon.post("/api/auth/magic-link", json={"email": two_tenants[0].email})
    token = _link_token(capsys)
    r = anon.post(f"/api/auth/magic/{token}", headers={"Origin": "https://evil.test"})
    assert r.status_code == 403 and not anon.cookies.get(auth.COOKIE)
    r = anon.post(f"/api/auth/magic/{token}", headers={"Accept": "application/json"})
    assert r.status_code == 200 and r.json()["user"]["email"] == two_tenants[0].email


def test_magic_link_unknown_email_does_not_disclose(anon, capsys):
    assert anon.post("/api/auth/magic-link", json={"email": "ghost@x.test"}).json() == {
        "sent": True
    }
    token = re.search(r"/api/auth/magic/(\S+)", capsys.readouterr().out).group(1)
    assert anon.post(f"/api/auth/magic/{token}", follow_redirects=False).status_code == 400


def test_platform_tables_store_only_hashes(client):
    token = client.cookies.get(auth.COOKIE)
    with db.admin_conn() as conn:
        rows = db.query(conn, "SELECT token_hash FROM auth_sessions")
    assert token not in [r["token_hash"] for r in rows]


def test_health(anon):
    assert anon.get("/api/health").json() == {"status": "ok", "db": True}
