"""Behind a reverse proxy that is NOT on this machine (the compose TLS proxy
reaches the app from its own container address), every visitor arrives from
the proxy's local-network address. Nothing that trusts "this machine" may be
reached that way, whatever forwarding header the visitor adds, and failed
tries are counted against the address the app can see, never one a header
claims. (Earlier tests only used a loopback peer.)"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from backend import auth
from backend.config import settings
from backend.main import app

PROXY = ("172.18.0.5", 40000)  # a container on the compose network
SPOOFS = [{}, {"X-Forwarded-For": "127.0.0.1"}, {"X-Forwarded-For": "::1"},
          {"Forwarded": "for=127.0.0.1"}, {"X-Real-IP": "127.0.0.1"},
          {"X-Forwarded-For": "203.0.113.9, 127.0.0.1"}]  # fmt: skip
VISITOR_MODE = {"local_owner": False, "this_machine": False, "mail": False}


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setattr(settings, "smtp_url", "")
    auth.code_tries.clear()


def _via_proxy(headers: dict) -> TestClient:
    return TestClient(app, client=PROXY, headers=headers)


@pytest.mark.parametrize("headers", SPOOFS)
def test_through_a_proxy_elsewhere_nobody_is_this_machine(two_tenants, headers):
    a, _ = two_tenants
    here = TestClient(app, client=("127.0.0.1", 5555))
    made = here.post("/api/auth/signup", json={"name": "Ada Moreno"}).json()
    c = _via_proxy(headers)
    assert c.get("/api/auth/mode").json() == VISITOR_MODE
    assert c.post("/api/auth/signup", json={"name": "Eve"}).status_code == 422
    assert c.post(f"/api/auth/open/{made['tenant']['id']}").status_code == 404
    assert c.post("/api/auth/dev-login", json={"email": a.email}).status_code == 404
    assert c.post("/api/dev/tick").status_code == 404
    assert not c.cookies.get(auth.COOKIE)


@pytest.mark.parametrize("headers", SPOOFS)
def test_through_a_proxy_elsewhere_the_owner_cannot_move_where_it_runs(two_tenants, headers):
    a, _ = two_tenants
    owner = _via_proxy(headers)
    owner.cookies.set(auth.COOKIE, auth.create_session(a.user_id, a.tenant_id))
    r = owner.post("/api/auth/reach", json={"place": "network"})
    assert r.status_code == 403


def _request(peer: str, headers: dict) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "client": (peer, 1), "headers": raw})


def test_failed_tries_count_the_address_the_app_sees():
    """A visitor behind (or posing as) a proxy elsewhere cannot spread its
    failed code tries over made-up addresses."""
    for claim in ("203.0.113.1", "203.0.113.2", "127.0.0.1"):
        assert auth.request_address(_request(PROXY[0], {"X-Forwarded-For": claim})) == PROXY[0]
    assert (
        auth.request_address(_request("203.0.113.9", {"X-Forwarded-For": "10.0.0.1"}))
        == "203.0.113.9"
    )


def test_code_tries_through_a_proxy_elsewhere_are_limited(two_tenants):
    c = [_via_proxy({"X-Forwarded-For": f"203.0.113.{i}"}) for i in range(12)]
    codes = [x.post("/api/auth/code", json={"code": "AAAA-AAAA"}).status_code for x in c]
    assert 429 in codes  # all twelve count as one address: past its limit, refused
