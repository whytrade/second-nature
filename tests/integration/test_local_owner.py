"""Name-only start (``LOCAL_OWNER``): this machine's own person creates the
workspace with a name alone, and opens the workspaces on this computer from a
list. A new name always makes a new workspace (a workspace is never found by
name). Never in prod, never for a remote caller, never through a forwarding
proxy; with an email, signup is exactly as before."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from backend import auth, db
from backend.config import Settings, settings
from backend.main import app

VISITOR_MODE = {"local_owner": False, "this_machine": False, "mail": False}


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setattr(settings, "smtp_url", "")  # whatever the operator's .env says


def _tenants() -> int:
    with db.admin_conn() as conn:
        return db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"]


def test_loopback_with_flag_starts_with_a_name(db_ready):
    local = TestClient(app, client=("127.0.0.1", 5555))
    assert local.get("/api/auth/mode").json() == {
        "local_owner": True, "this_machine": True, "mail": False, "workspaces": []}  # fmt: skip
    r = local.post("/api/auth/signup", json={"name": "Ada Moreno"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["name"] == "Ada Moreno" and body["user"]["role"] == "owner"
    assert re.fullmatch(r"ada-moreno-[0-9a-f]{8}@local\.invalid", body["user"]["email"])
    assert body["tenant"]["onboarded"] is False and local.cookies.get(auth.COOKIE)
    assert local.get("/api/auth/me").status_code == 200


def test_a_new_name_always_makes_a_new_workspace(db_ready):
    """Two people may share a name: typing one never opens someone's workspace."""
    first = TestClient(app, client=("127.0.0.1", 5555))
    a = first.post("/api/auth/signup", json={"name": "Ada Moreno", "org_name": "Plumbing"}).json()
    second = TestClient(app, client=("127.0.0.1", 6666))
    b = second.post("/api/auth/signup", json={"name": "ada moreno", "org_name": "Quotes"}).json()
    assert b["tenant"]["id"] != a["tenant"]["id"] and _tenants() == 2
    assert b["user"]["email"] != a["user"]["email"]


def test_this_machine_opens_the_workspaces_here_from_a_list(db_ready):
    laptop = TestClient(app, client=("127.0.0.1", 5555))
    a = laptop.post("/api/auth/signup", json={"name": "Ada Moreno", "org_name": "Plumbing"}).json()
    b = TestClient(app, client=("127.0.0.1", 5555)).post(
        "/api/auth/signup", json={"name": "Bo Lind", "org_name": "Quotes"}).json()  # fmt: skip
    fresh = TestClient(app, client=("127.0.0.1", 7777))
    here = fresh.get("/api/auth/mode").json()["workspaces"]
    assert {(w["name"], w["person"]) for w in here} == {("Plumbing", "Ada Moreno"),
                                                       ("Quotes", "Bo Lind")}  # fmt: skip
    assert here[0]["name"] == "Quotes"  # the one signed into last comes first
    r = fresh.post(f"/api/auth/open/{a['tenant']['id']}")
    assert r.status_code == 200 and r.json()["user"]["id"] == a["user"]["id"]
    assert fresh.get("/api/auth/me").json()["tenant"]["id"] == a["tenant"]["id"]
    assert b["tenant"]["id"] != a["tenant"]["id"]
    # an unknown workspace, a cross-site post: nothing
    other = TestClient(app, client=("127.0.0.1", 7777))
    assert other.post("/api/auth/open/00000000-0000-0000-0000-000000000000").status_code == 404
    evil = other.post(f"/api/auth/open/{a['tenant']['id']}", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 404 and not other.cookies.get(auth.COOKIE)


@pytest.mark.parametrize("client", [("203.0.113.9", 5555), ("192.168.1.20", 5000)])
def test_no_one_else_sees_or_opens_the_workspaces_here(db_ready, client):
    laptop = TestClient(app, client=("127.0.0.1", 5555))
    a = laptop.post("/api/auth/signup", json={"name": "Ada Moreno"}).json()
    for c in (TestClient(app, client=client),
              TestClient(app, client=("127.0.0.1", 5555), headers={"X-Forwarded-For": client[0]})):
        assert c.get("/api/auth/mode").json() == VISITOR_MODE
        assert c.post(f"/api/auth/open/{a['tenant']['id']}").status_code == 404
        assert not c.cookies.get(auth.COOKIE)


def test_prod_refuses_a_name_only_start(db_ready, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    for flag in (None, True):  # the operator flag cannot turn it on in prod
        monkeypatch.setattr(settings, "local_owner", flag)
        local = TestClient(app, client=("127.0.0.1", 5555), base_url="https://testserver")
        assert local.get("/api/auth/mode").json() == {
            "local_owner": False, "this_machine": True, "mail": False}  # fmt: skip
        assert local.post("/api/auth/open/00000000-0000-0000-0000-000000000000").status_code == 404
        r = local.post("/api/auth/signup", json={"name": "Ada"})
        assert r.status_code == 422 and not local.cookies.get(auth.COOKIE)
    assert _tenants() == 0


def test_prod_signup_with_email_is_unchanged(db_ready, monkeypatch, capsys):
    monkeypatch.setattr(settings, "app_env", "prod")
    anon = TestClient(app, client=("127.0.0.1", 5555), base_url="https://testserver")
    r = anon.post("/api/auth/signup", json={"name": "Ada", "email": "ada@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True}
    assert not anon.cookies.get(auth.COOKIE) and _tenants() == 0
    assert "/api/auth/magic/" in capsys.readouterr().out


def test_flag_off_refuses(db_ready, monkeypatch):
    monkeypatch.setattr(settings, "local_owner", False)
    local = TestClient(app, client=("127.0.0.1", 5555))
    assert local.get("/api/auth/mode").json() == {**VISITOR_MODE, "this_machine": True}
    assert local.post("/api/auth/signup", json={"name": "Ada"}).status_code == 422
    assert _tenants() == 0
    # with an email, dev signup still works as before
    r = local.post("/api/auth/signup", json={"name": "Ada", "email": "ada@example.com"})
    assert r.status_code == 200 and r.json()["user"]["email"] == "ada@example.com"


def test_remote_caller_is_refused(db_ready):
    remote = TestClient(app, client=("203.0.113.9", 5555))
    assert remote.get("/api/auth/mode").json() == VISITOR_MODE
    assert remote.post("/api/auth/signup", json={"name": "Ada"}).status_code == 422
    assert _tenants() == 0


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-For": "203.0.113.9"},
        {"X-Forwarded-For": "127.0.0.1, 203.0.113.9"},
        {"X-Real-IP": "203.0.113.9"},
        {"Forwarded": "for=203.0.113.9;proto=https"},
        {"X-Forwarded-For": "not-an-address"},
    ],
)
def test_forwarded_for_someone_else_is_refused(db_ready, headers):
    """A reverse proxy on the same host makes every visitor look like loopback."""
    proxied = TestClient(app, client=("127.0.0.1", 5555), headers=headers)
    assert proxied.get("/api/auth/mode").json() == VISITOR_MODE
    assert proxied.post("/api/auth/signup", json={"name": "Ada"}).status_code == 422
    assert _tenants() == 0


def test_forwarded_from_this_machine_is_allowed(db_ready):
    local = TestClient(app, client=("127.0.0.1", 5555), headers={"X-Forwarded-For": "127.0.0.1"})
    assert local.get("/api/auth/mode").json()["local_owner"] is True


def test_flag_defaults(monkeypatch):
    monkeypatch.delenv("LOCAL_OWNER", raising=False)
    assert Settings(_env_file=None, app_env="dev").local_owner_allowed is True
    assert Settings(_env_file=None, app_env="test").local_owner_allowed is True
    assert Settings(_env_file=None, app_env="prod").local_owner_allowed is False
    assert Settings(_env_file=None, app_env="prod", local_owner=True).local_owner_allowed is False
    assert Settings(_env_file=None, app_env="dev", local_owner=False).local_owner_allowed is False
