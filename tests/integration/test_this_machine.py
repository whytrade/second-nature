"""The app opened to the local network (``LAN=1 make dev``): the web dev server
proxies ``/api`` to the API on loopback, so EVERY visitor's connection reaches
the API from 127.0.0.1. The proxy passes the real address on
(``X-Forwarded-For``) and ``auth.is_this_machine`` is the one check behind
every dev convenience that trusts the local person. A visitor from the network
gets the sign-in screen and nothing else."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from backend import auth, db
from backend.config import settings
from backend.main import app

LAN_PHONE = "192.168.1.20"
# What the web dev server's proxy sends for a visitor from the network.
VIA_PROXY = [
    {"X-Forwarded-For": LAN_PHONE},
    {"X-Forwarded-For": f"127.0.0.1, {LAN_PHONE}"},  # the visitor sent a forged first hop
    {"X-Forwarded-For": f"::ffff:{LAN_PHONE}"},
    {"X-Real-IP": LAN_PHONE},
    {"Forwarded": f'for="{LAN_PHONE}";proto=http'},
    {"X-Forwarded-For": "unknown"},
]
# ...and for the person at this machine's own browser.
VIA_PROXY_LOCAL = [
    {},
    {"X-Forwarded-For": "127.0.0.1"},
    {"X-Forwarded-For": "::1"},
    {"X-Forwarded-For": "::ffff:127.0.0.1"},
    {"Forwarded": 'for="[::1]"'},
]


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setattr(settings, "smtp_url", "")  # whatever the operator's .env says
    auth.code_tries.clear()


VISITOR_MODE = {"local_owner": False, "this_machine": False, "mail": False}


def _visitor(headers: dict) -> TestClient:
    return TestClient(app, client=("127.0.0.1", 5555), headers=headers)


def _tenants() -> int:
    with db.admin_conn() as conn:
        return db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"]


def _request(peer: str, headers: dict) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "client": (peer, 1), "headers": raw})


@pytest.mark.parametrize("headers", VIA_PROXY)
def test_forwarded_for_someone_else_is_not_this_machine(headers):
    assert auth.is_this_machine(_request("127.0.0.1", headers)) is False
    assert auth.is_this_machine(_request("::1", headers)) is False


@pytest.mark.parametrize("headers", VIA_PROXY_LOCAL)
def test_this_machine_through_the_proxy_or_directly(headers):
    for peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        assert auth.is_this_machine(_request(peer, headers)) is True


def test_a_network_peer_is_never_this_machine_whatever_it_claims():
    for headers in ({}, {"X-Forwarded-For": "127.0.0.1"}, {"Forwarded": "for=127.0.0.1"}):
        assert auth.is_this_machine(_request(LAN_PHONE, headers)) is False
        assert auth.is_this_machine(_request("203.0.113.9", headers)) is False


@pytest.mark.parametrize("headers", VIA_PROXY)
def test_network_visitor_cannot_dev_login(two_tenants, headers):
    a, _ = two_tenants
    c = _visitor(headers)
    r = c.post("/api/auth/dev-login", json={"email": a.email})
    assert r.status_code == 404 and not c.cookies.get(auth.COOKIE)


@pytest.mark.parametrize("headers", VIA_PROXY)
def test_network_visitor_cannot_start_by_name_or_sign_up_instantly(two_tenants, headers, capsys):
    a, _ = two_tenants
    c = _visitor(headers)
    assert c.get("/api/auth/mode").json() == VISITOR_MODE
    assert c.post("/api/auth/signup", json={"name": "Eve"}).status_code == 422
    # with an email: nothing is created and nobody is signed in until it is proven...
    capsys.readouterr()
    r = c.post("/api/auth/signup", json={"name": "Eve", "email": "eve@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True}
    # ...and naming an EXISTING account's address does not sign in as it
    r = c.post("/api/auth/signup", json={"name": "Eve", "email": a.email})
    assert r.json() == {"sent": True}
    assert not c.cookies.get(auth.COOKIE) and _tenants() == 2
    assert c.get("/api/auth/me").status_code == 401
    # the sign-in links went to the operator's log, not to the visitor
    assert len(re.findall(r"/api/auth/magic/", capsys.readouterr().out)) == 2


@pytest.mark.parametrize("headers", VIA_PROXY)
def test_network_visitor_cannot_run_the_dev_tick(db_ready, headers):
    assert _visitor(headers).post("/api/dev/tick").status_code == 404


@pytest.mark.parametrize("headers", VIA_PROXY_LOCAL)
def test_this_machines_person_keeps_every_dev_convenience(two_tenants, headers):
    a, _ = two_tenants
    c = _visitor(headers)
    mode = c.get("/api/auth/mode").json()
    assert mode["local_owner"] is mode["this_machine"] is True and "workspaces" in mode
    assert c.post("/api/dev/tick").status_code == 200
    r = c.post("/api/auth/dev-login", json={"email": a.email})
    assert r.status_code == 200 and c.cookies.get(auth.COOKIE)
    fresh = _visitor(headers)
    r = fresh.post("/api/auth/signup", json={"name": "Ada", "email": "ada@example.com"})
    assert r.status_code == 200 and r.json()["user"]["email"] == "ada@example.com"
    named = _visitor(headers)
    assert named.post("/api/auth/signup", json={"name": "Bo Local"}).status_code == 200


# What anyone who can reach the server may call without signing in. Everything
# else under /api must refuse a visitor with no session, key or link.
OPEN = {
    ("GET", "/api/health"),  # up or not
    ("GET", "/api/auth/mode"),  # {local_owner: false} for a visitor
    ("POST", "/api/auth/signup"),  # sends a link to the log; creates nothing
    ("POST", "/api/auth/magic-link"),  # same
    ("GET", "/api/auth/magic/{token}"),  # the static confirm page
    ("POST", "/api/auth/magic/{token}"),  # needs a real token
    ("GET", "/api/auth/preview.png"),  # one static picture
    ("POST", "/api/auth/logout"),  # ends the caller's own session, if any
    ("GET", "/api/auth/join/{token}"),  # needs a real token
    ("POST", "/api/auth/join/{token}"),  # needs a real token
    ("POST", "/api/auth/code"),  # needs a live device code; failed tries are limited
    ("POST", "/api/auth/ask"),  # a device asks to come in: nothing until a person accepts
    ("GET", "/api/auth/ask"),  # where this browser's own ask stands
    ("POST", "/api/auth/ask/in"),  # needs this browser's own accepted ask
    ("GET", "/api/mcp"),  # 405
    ("GET", "/api/folder-links/client.py"),  # the linked-folder client: public code, no data
    ("GET", "/api/app/hello"),  # "this is one of these": the desktop app looking on the network
    ("POST", "/api/app/tie"),  # needs a live tie: its secret, or the address that downloaded it
    ("GET", "/api/app/update/{kind}/{version}"),  # a newer signed build, if any: the same app for all
    ("GET", "/api/app/update-file/{kind}"),  # that file (checked by the app against its own key)
    ("POST", "/api/app/get/peek"),  # needs a live link's code; failed tries are limited
    ("POST", "/api/app/get/take"),  # the same, once: what that one link gives
    ("GET", "/api/app/get/state"),  # where this browser's own use of a link stands
    ("GET", "/api/mark/join/{token}"),  # the workspace's mark for its own live join link only
    ("POST", "/api/mark/get"),  # the same for a live app link's code; failed tries are limited
}


def test_a_network_visitor_without_a_link_reaches_nothing_else(two_tenants):
    """Walk every API route as a visitor from the network with no credentials."""
    c = _visitor({"X-Forwarded-For": LAN_PHONE})
    walked = 0
    for path, item in sorted(app.openapi()["paths"].items()):
        assert path.startswith("/api/"), path
        for method in sorted(m.upper() for m in item if m in ("get", "post", "put", "patch", "delete")):
            if (method, path) in OPEN:
                continue
            url = re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000000", path)
            body = {"email": "owner@acme.test"} if path == "/api/auth/dev-login" else {}
            r = c.request(method, url, json=body)
            walked += 1
            assert r.status_code in (401, 403, 404), (
                f"{method} {path} -> {r.status_code} {r.text[:200]}"
            )
    assert walked > 60 and not c.cookies.get(auth.COOKIE)
    # the open ones give a visitor nothing to hold on to
    token = "x" * 43
    assert c.get(f"/api/auth/join/{token}").status_code == 400
    assert c.post(f"/api/auth/join/{token}", json={"name": "Eve"}).status_code == 400
    assert c.post(f"/api/auth/magic/{token}").status_code == 400
    assert c.post("/api/auth/code", json={"code": "AAAA-AAAA"}).status_code == 400
    assert c.get("/api/auth/ask").json() == {"state": "none"}
    assert c.post("/api/auth/ask/in").status_code == 400
    assert c.get("/api/mcp").status_code == 405
    assert c.post("/api/app/tie", json={"kind": "windows"}).status_code == 400
    assert c.post("/api/app/tie", json={"token": "a" * 20, "kind": "windows"}).status_code == 400
    assert c.get("/api/app/hello").json().keys() == {"app", "name"}
    assert c.get("/api/health").json().keys() == {"status", "db"}
    assert c.get(f"/api/mark/join/{token}").status_code == 400
    assert c.post("/api/mark/get", json={"code": "AAAA-AAAA"}).status_code == 400
    assert _tenants() == 2 and not c.cookies.get(auth.COOKIE)


@pytest.mark.parametrize("origin", ["http://ada-laptop.local:5173", "http://192.168.1.5:5173"])
def test_a_device_code_signs_in_over_plain_http_on_a_network_address(two_tenants, origin):
    """Dev cookies are not ``Secure``, so the session holds on http://<name>.local
    or http://<lan address>; the cross-site check accepts the page's own origin."""
    from .test_packs_api import client_for

    a, _ = two_tenants
    code = client_for(a).post("/api/auth/device-link").json()["code"]
    # this machine's name or address, as the phone sees it
    phone = TestClient(app, base_url=origin, client=("127.0.0.1", 5555),
                       headers={"X-Forwarded-For": LAN_PHONE, "Origin": origin})  # fmt: skip
    r = phone.post("/api/auth/code", json={"code": code})
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    assert phone.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)
    # still not "this machine": the dev conveniences stay shut for the signed-in phone
    assert phone.get("/api/auth/mode").json() == VISITOR_MODE
    assert phone.post("/api/auth/dev-login", json={"email": a.email}).status_code == 404
