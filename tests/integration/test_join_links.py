"""Join links: an owner's invite makes one new member; a person's device code
signs their own account in elsewhere. Single use, expiring, hashed at rest;
reading a link never uses it; failed code tries are limited; production
signup rules are not weakened."""

from __future__ import annotations

import hashlib
import re

import pytest
from fastapi.testclient import TestClient

from backend import auth, db
from backend.config import settings
from backend.main import app
from backend.session import Role, Session

from .test_packs_api import client_for

GONE = "link invalid, expired or already used"


def _token(link: dict) -> str:
    assert link["link"].endswith(link["path"]) and link["path"].startswith("/join/")
    return link["path"].removeprefix("/join/")


def _invite(owner) -> str:
    r = client_for(owner).post("/api/people/invites")
    assert r.status_code == 200, r.text
    return _token(r.json())


def _users(session) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT id, name, email, role FROM users ORDER BY created_at")


def _expire(token: str) -> None:
    with db.admin_conn() as conn:
        db.execute(
            conn,
            "UPDATE join_links SET expires_at = now() - interval '1 second' WHERE token_hash = %s",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )


# --- invites -------------------------------------------------------------------------------


def test_invite_joins_as_a_member_with_a_name_alone(two_tenants):
    a, b = two_tenants
    token = _invite(a)
    with db.admin_conn() as conn:
        [row] = db.query(conn, "SELECT * FROM join_links")
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in str(row) and row["role"] == "member" and row["for_user_id"] is None
    assert row["tenant_id"] == a.tenant_id and row["created_by"] == a.user_id

    guest = TestClient(app)
    seen = guest.get(f"/api/auth/join/{token}")
    assert seen.status_code == 200
    assert seen.json() == {"kind": "invite", "workspace": "Acme", "name": None,
                           "needs_email": False}  # fmt: skip
    # reading the link (twice, as a previewer would) did not use it
    assert guest.get(f"/api/auth/join/{token}").status_code == 200

    r = guest.post(f"/api/auth/join/{token}", json={"name": "Mo Field"})
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["user"]["name"] == "Mo Field" and me["user"]["role"] == "member"
    assert me["user"]["email"].endswith("@local.invalid")
    assert me["tenant"]["id"] == str(a.tenant_id)
    assert guest.get("/api/auth/me").json()["user"]["id"] == me["user"]["id"]

    assert [(u["name"], u["role"]) for u in _users(a)] == [
        ("Acme Owner", "owner"), ("Mo Field", "member")]  # fmt: skip
    assert len(_users(b)) == 1  # the other workspace gained nobody
    with db.tenant_conn(a) as conn:
        person = db.query_one(conn, "SELECT kind, email FROM people WHERE name = 'Mo Field'")
    assert person == {"kind": "human", "email": None}
    # the new member sees this workspace's people, and is not an owner
    assert guest.get("/api/people").status_code == 200
    assert guest.post("/api/people/invites").status_code == 403


def test_invite_is_single_use(two_tenants):
    a, _ = two_tenants
    token = _invite(a)
    assert TestClient(app).post(f"/api/auth/join/{token}", json={"name": "Mo"}).status_code == 200
    late = TestClient(app)
    assert late.get(f"/api/auth/join/{token}").status_code == 400
    r = late.post(f"/api/auth/join/{token}", json={"name": "Eve"})
    assert r.status_code == 400 and r.json()["detail"] == GONE
    assert not late.cookies.get(auth.COOKIE) and len(_users(a)) == 2


def test_invite_expires(two_tenants):
    a, _ = two_tenants
    token = _invite(a)
    _expire(token)
    late = TestClient(app)
    assert late.get(f"/api/auth/join/{token}").json()["detail"] == GONE
    r = late.post(f"/api/auth/join/{token}", json={"name": "Eve"})
    assert r.status_code == 400 and r.json()["detail"] == GONE
    assert not late.cookies.get(auth.COOKIE) and len(_users(a)) == 1


def test_a_join_that_fails_leaves_the_link_unused(two_tenants):
    a, _ = two_tenants
    token = _invite(a)
    guest = TestClient(app)
    assert guest.post(f"/api/auth/join/{token}", json={}).status_code == 422
    assert guest.post(f"/api/auth/join/{token}", json={"name": "   "}).status_code == 422
    assert guest.post(f"/api/auth/join/{token}", json={"name": "Mo"}).status_code == 200


def test_made_up_and_malformed_links_fail_closed(two_tenants):
    guest = TestClient(app)
    for token in ("x" * 43, "short", "bad token!"):
        assert guest.get(f"/api/auth/join/{token}").status_code == 400
        r = guest.post(f"/api/auth/join/{token}", json={"name": "Eve"})
        assert r.status_code == 400 and r.json()["detail"] == GONE
    assert not guest.cookies.get(auth.COOKIE)


def test_only_the_owner_invites(two_tenants):
    a, _ = two_tenants
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo")
    r = client_for(mo).post("/api/people/invites")
    assert r.status_code == 403 and "owner" in r.json()["detail"]
    assert TestClient(app).post("/api/people/invites").status_code == 401
    with db.admin_conn() as conn:
        assert db.query(conn, "SELECT 1 AS x FROM join_links") == []


def test_cross_site_join_is_refused(two_tenants):
    a, _ = two_tenants
    token = _invite(a)
    r = TestClient(app).post(
        f"/api/auth/join/{token}", json={"name": "Eve"}, headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403 and len(_users(a)) == 1
    # ...and the link is still good for the person it was meant for
    assert TestClient(app).post(f"/api/auth/join/{token}", json={"name": "Mo"}).status_code == 200


def test_email_is_asked_only_when_sign_in_needs_one(two_tenants, monkeypatch):
    a, _ = two_tenants
    monkeypatch.setattr(settings, "local_owner", False)  # not a name-only install
    token = _invite(a)
    guest = TestClient(app)
    assert guest.get(f"/api/auth/join/{token}").json()["needs_email"] is True
    r = guest.post(f"/api/auth/join/{token}", json={"name": "Mo"})
    assert r.status_code == 422 and "email" in r.json()["detail"]
    # an address that already has an account is refused, and the link survives
    taken = guest.post(f"/api/auth/join/{token}", json={"name": "Mo", "email": a.email})
    assert taken.status_code == 409 and not guest.cookies.get(auth.COOKIE)
    r = guest.post(f"/api/auth/join/{token}", json={"name": "Mo", "email": "Mo@Example.com"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["email"] == "mo@example.com" and r.json()["user"]["role"] == "member"


def test_prod_invite_proves_the_email_before_anyone_is_created(two_tenants, monkeypatch, capsys):
    a, _ = two_tenants
    token = _invite(a)
    monkeypatch.setattr(settings, "app_env", "prod")
    guest = TestClient(app, base_url="https://testserver")
    assert guest.get(f"/api/auth/join/{token}").json()["needs_email"] is True
    assert guest.post(f"/api/auth/join/{token}", json={"name": "Mo"}).status_code == 422
    capsys.readouterr()
    r = guest.post(f"/api/auth/join/{token}", json={"name": "Mo", "email": "mo@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True}
    assert not guest.cookies.get(auth.COOKIE) and len(_users(a)) == 1
    with db.admin_conn() as conn:  # the invite is still unused
        assert db.query_one(conn, "SELECT used_at FROM join_links")["used_at"] is None

    magic = re.search(r"/api/auth/magic/([A-Za-z0-9_-]+)", capsys.readouterr().out).group(1)
    done = guest.post(f"/api/auth/magic/{magic}", headers={"Accept": "application/json"})
    assert done.status_code == 200, done.text
    assert done.json()["user"]["role"] == "member"
    assert done.json()["tenant"]["id"] == str(a.tenant_id)
    assert [(u["email"], u["role"]) for u in _users(a)][1] == ("mo@example.com", "member")
    with db.admin_conn() as conn:  # proving the email used the invite
        assert db.query_one(conn, "SELECT used_at FROM join_links")["used_at"] is not None


def test_prod_pending_join_fails_closed_if_the_invite_was_used_meanwhile(
    two_tenants, monkeypatch, capsys
):
    a, _ = two_tenants
    token = _invite(a)
    monkeypatch.setattr(settings, "app_env", "prod")
    guest = TestClient(app, base_url="https://testserver")
    capsys.readouterr()
    for who in ("mo", "eve"):
        guest.post(f"/api/auth/join/{token}", json={"name": who, "email": f"{who}@example.com"})
    first, second = re.findall(r"/api/auth/magic/([A-Za-z0-9_-]+)", capsys.readouterr().out)
    as_json = {"Accept": "application/json"}
    assert guest.post(f"/api/auth/magic/{first}", headers=as_json).status_code == 200
    late = TestClient(app, base_url="https://testserver")
    assert late.post(f"/api/auth/magic/{second}", headers=as_json).status_code == 400
    assert not late.cookies.get(auth.COOKIE)
    assert [u["email"] for u in _users(a)][1:] == ["mo@example.com"]


def test_prod_signup_is_unchanged(db_ready, monkeypatch, capsys):
    monkeypatch.setattr(settings, "app_env", "prod")
    anon = TestClient(app, client=("127.0.0.1", 5555), base_url="https://testserver")
    assert anon.post("/api/auth/signup", json={"name": "Ada"}).status_code == 422
    r = anon.post("/api/auth/signup", json={"name": "Ada", "email": "ada@example.com"})
    assert r.json() == {"sent": True} and not anon.cookies.get(auth.COOKIE)
    with db.admin_conn() as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"] == 0


# --- device codes --------------------------------------------------------------------------

CODE = re.compile(r"[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}")
NO_CODE = "That code does not work"


@pytest.fixture(autouse=True)
def _fresh_tries(monkeypatch):
    monkeypatch.setattr(settings, "smtp_url", "")  # whatever the operator's .env says
    auth.code_tries.clear()
    yield
    auth.code_tries.clear()


def _code(link: dict) -> str:
    """A device code, and the link that carries it after '#' (never sent to a server)."""
    assert CODE.fullmatch(link["code"]) and link["path"] == f"/join#{link['code']}"
    assert link["link"] == f"{settings.public_url.rstrip('/')}{link['path']}"
    return link["code"]


def _use(client: TestClient, code: str):
    return client.post("/api/auth/code", json={"code": code})


def test_device_code_signs_the_same_user_in(two_tenants):
    a, _ = two_tenants
    r = client_for(a).post("/api/auth/device-link")
    assert r.status_code == 200, r.text
    code = _code(r.json())
    bare = code.replace("-", "")
    with db.admin_conn() as conn:
        [row] = db.query(conn, "SELECT * FROM join_links")
    assert row["for_user_id"] == a.user_id and row["tenant_id"] == a.tenant_id
    assert row["token_hash"] == hashlib.sha256(bare.encode()).hexdigest()
    assert bare not in str(row) and code not in str(row)  # only its hash is kept
    left = (row["expires_at"] - row["created_at"]).total_seconds()
    assert 14 * 60 < left <= 15 * 60

    phone = TestClient(app, client=("203.0.113.9", 4444))  # not this machine
    done = _use(phone, f" {bare[:4].lower()} {bare[4:].lower()} ")  # typed by hand
    assert done.status_code == 200, done.text
    assert done.json()["user"]["id"] == str(a.user_id) and done.json()["user"]["role"] == "owner"
    assert phone.get("/api/auth/me").json()["tenant"]["id"] == str(a.tenant_id)
    assert len(_users(a)) == 1  # nobody was created
    # single use
    again = _use(TestClient(app), code)
    assert again.status_code == 400 and again.json()["detail"] == NO_CODE


def test_device_code_expires_and_needs_a_signed_in_person(two_tenants):
    a, _ = two_tenants
    assert TestClient(app).post("/api/auth/device-link").status_code == 401
    code = _code(client_for(a).post("/api/auth/device-link").json())
    _expire(code.replace("-", ""))
    late = TestClient(app)
    assert _use(late, code).status_code == 400 and not late.cookies.get(auth.COOKIE)


def test_a_code_and_an_invite_never_stand_in_for_each_other(two_tenants):
    a, _ = two_tenants
    token = _invite(a)
    assert _use(TestClient(app), token).status_code == 400  # an invite is not a code
    code = _code(client_for(a).post("/api/auth/device-link").json())
    for t in (code, code.replace("-", "")):  # a code is not a link token
        assert TestClient(app).get(f"/api/auth/join/{t}").status_code == 400
        assert TestClient(app).post(f"/api/auth/join/{t}", json={}).status_code == 400
    assert _use(TestClient(app), code).status_code == 200  # ...and it still works
    assert TestClient(app).post(f"/api/auth/join/{token}", json={"name": "Mo"}).status_code == 200


def test_failed_code_tries_are_limited_per_address(two_tenants):
    a, _ = two_tenants
    code = _code(client_for(a).post("/api/auth/device-link").json())
    guesser = TestClient(app, client=("127.0.0.1", 5555), headers={"X-Forwarded-For": "192.168.1.66"})
    for _ in range(10):
        r = _use(guesser, "AAAA-AAAA")
        assert r.status_code == 400 and r.json()["detail"] == NO_CODE
    # past the limit even the right code is refused from there...
    r = _use(guesser, code)
    assert r.status_code == 429 and not guesser.cookies.get(auth.COOKIE)
    # ...a forged first hop does not make a new address (the proxy's own hop is last)...
    forged = TestClient(app, client=("127.0.0.1", 5555),
                        headers={"X-Forwarded-For": "10.9.9.9, 192.168.1.66"})  # fmt: skip
    assert _use(forged, code).status_code == 429
    # ...and the code was not used up: from the person's own device it still works
    assert _use(TestClient(app, client=("192.168.1.20", 5000)), code).status_code == 200


def test_failed_tries_from_many_addresses_shut_codes_for_everyone(two_tenants):
    a, _ = two_tenants
    code = _code(client_for(a).post("/api/auth/device-link").json())
    for i in range(50):
        _use(TestClient(app, client=(f"10.0.0.{i + 1}", 5000)), "AAAA-AAAA")
    late = TestClient(app, client=("192.168.1.20", 5000))
    assert _use(late, code).status_code == 429
    auth.code_tries.clear()  # the window passes
    assert _use(late, code).status_code == 200


def test_a_cross_site_code_is_refused(two_tenants):
    a, _ = two_tenants
    code = _code(client_for(a).post("/api/auth/device-link").json())
    evil = TestClient(app, headers={"Origin": "https://evil.example"})
    assert _use(evil, code).status_code == 403 and not evil.cookies.get(auth.COOKIE)
    assert _use(TestClient(app), code).status_code == 200


def test_a_person_keeps_a_few_live_codes_at_most(two_tenants):
    a, _ = two_tenants
    owner = client_for(a)
    codes = [_code(owner.post("/api/auth/device-link").json()) for _ in range(auth.DEVICE_CODES_LIVE + 1)]
    assert len(owner.get("/api/auth/device-links").json()["links"]) == auth.DEVICE_CODES_LIVE
    assert _use(TestClient(app), codes[0]).status_code == 400  # the oldest one ended
    assert _use(TestClient(app), codes[-1]).status_code == 200


def test_a_code_is_not_printed_or_logged(two_tenants, capsys, caplog):
    a, _ = two_tenants
    caplog.set_level("DEBUG")
    code = _code(client_for(a).post("/api/auth/device-link").json())
    assert _use(TestClient(app), code).status_code == 200
    out = capsys.readouterr()
    for text in (out.out, out.err, caplog.text):
        assert code not in text and code.replace("-", "") not in text


def test_a_member_links_their_own_device_only(two_tenants):
    a, _ = two_tenants
    guest = TestClient(app)
    me = guest.post(f"/api/auth/join/{_invite(a)}", json={"name": "Mo"}).json()
    code = _code(guest.post("/api/auth/device-link").json())
    done = _use(TestClient(app), code)
    assert done.status_code == 200
    assert done.json()["user"]["id"] == me["user"]["id"]
    assert done.json()["user"]["name"] == "Mo" and done.json()["user"]["role"] == "member"


def test_a_name_only_owner_reaches_a_second_device(db_ready):
    laptop = TestClient(app, client=("127.0.0.1", 5555))
    me = laptop.post("/api/auth/signup", json={"name": "Ada Moreno"}).json()
    assert me["user"]["email"].endswith("@local.invalid")
    code = _code(laptop.post("/api/auth/device-link").json())
    phone = TestClient(app, client=("192.168.1.20", 5000))
    # the phone could not start by name (not this machine), but the code works
    assert phone.get("/api/auth/mode").json() == {
        "local_owner": False, "this_machine": False, "mail": False}  # fmt: skip
    done = _use(phone, code)
    assert done.status_code == 200 and done.json()["user"]["id"] == me["user"]["id"]


@pytest.mark.parametrize("path", ["/api/people/invites", "/api/auth/device-link"])
def test_an_access_key_cannot_mint_join_links(two_tenants, path):
    a, _ = two_tenants
    secret = client_for(a).post("/api/access-keys", json={"name": "k", "scope": "read_write"})
    agent = TestClient(app, headers={"Authorization": f"Bearer {secret.json()['secret']}"})
    assert agent.post(path).status_code == 401


# --- pending links: see and cancel -----------------------------------------------------------


def test_owner_sees_and_cancels_pending_invites(two_tenants):
    a, b = two_tenants
    owner = client_for(a)
    first, second = _invite(a), _invite(a)
    _invite(b)  # another workspace's invite is not listed here
    client_for(a).post("/api/auth/device-link")  # nor is a device link
    links = owner.get("/api/people/invites").json()["links"]
    assert len(links) == 2 and {x["created_by"] for x in links} == {"Acme Owner"}
    assert all(set(x) == {"id", "created_by", "created_at", "expires_at"} for x in links)
    assert links[0]["created_at"] < links[0]["expires_at"]
    assert first not in str(links) and second not in str(links)  # never the token

    r = owner.post(f"/api/people/invites/{links[0]['id']}/cancel")
    assert r.status_code == 200 and [x["id"] for x in r.json()["links"]] == [links[1]["id"]]
    # the cancelled link fails exactly like a used one; the other still works
    late = TestClient(app)
    assert late.get(f"/api/auth/join/{first}").json()["detail"] == GONE
    gone = late.post(f"/api/auth/join/{first}", json={"name": "Eve"})
    assert gone.status_code == 400 and gone.json()["detail"] == GONE
    assert not late.cookies.get(auth.COOKIE) and len(_users(a)) == 1
    assert owner.post(f"/api/people/invites/{links[0]['id']}/cancel").status_code == 404
    assert TestClient(app).post(f"/api/auth/join/{second}", json={"name": "Mo"}).status_code == 200
    # a used invite is no longer pending
    assert owner.get("/api/people/invites").json()["links"] == []


def test_invites_are_the_owners_to_see_and_cancel(two_tenants):
    a, b = two_tenants
    guest = TestClient(app)
    guest.post(f"/api/auth/join/{_invite(a)}", json={"name": "Mo"})  # a member of A
    _invite(a)
    [link] = client_for(a).get("/api/people/invites").json()["links"]
    assert guest.get("/api/people/invites").status_code == 403
    assert guest.post(f"/api/people/invites/{link['id']}/cancel").status_code == 403
    # another workspace's owner cannot cancel it either
    assert client_for(b).post(f"/api/people/invites/{link['id']}/cancel").status_code == 404
    assert client_for(b).get("/api/people/invites").json()["links"] == []
    assert TestClient(app).get("/api/people/invites").status_code == 401
    assert len(client_for(a).get("/api/people/invites").json()["links"]) == 1


def test_a_person_sees_and_cancels_their_own_device_links(two_tenants):
    a, _ = two_tenants
    owner, guest = client_for(a), TestClient(app)
    guest.post(f"/api/auth/join/{_invite(a)}", json={"name": "Mo"})
    mine = _code(owner.post("/api/auth/device-link").json())
    theirs = _code(guest.post("/api/auth/device-link").json())
    _invite(a)  # an invite is not a device link

    [link] = owner.get("/api/auth/device-links").json()["links"]
    [other] = guest.get("/api/auth/device-links").json()["links"]
    assert link["id"] != other["id"] and link["created_by"] == "Acme Owner"
    # not even the owner cancels someone else's device link
    assert owner.post(f"/api/auth/device-links/{other['id']}/cancel").status_code == 404
    assert guest.post(f"/api/auth/device-links/{link['id']}/cancel").status_code == 404
    # ...and the invite endpoint does not cancel device links
    assert owner.post(f"/api/people/invites/{link['id']}/cancel").status_code == 404

    r = owner.post(f"/api/auth/device-links/{link['id']}/cancel")
    assert r.status_code == 200 and r.json()["links"] == []
    late = TestClient(app)
    gone = _use(late, mine)
    assert gone.status_code == 400 and gone.json()["detail"] == NO_CODE
    assert not late.cookies.get(auth.COOKIE)
    assert _use(TestClient(app), theirs).status_code == 200
    assert guest.get("/api/auth/device-links").json()["links"] == []
    assert TestClient(app).get("/api/auth/device-links").status_code == 401
    assert owner.post("/api/auth/device-links/nope/cancel").status_code == 404


def test_cancelled_invite_fails_a_pending_proven_join(two_tenants, monkeypatch, capsys):
    a, _ = two_tenants
    token = _invite(a)
    [link] = client_for(a).get("/api/people/invites").json()["links"]
    monkeypatch.setattr(settings, "app_env", "prod")
    guest = TestClient(app, base_url="https://testserver")
    capsys.readouterr()
    guest.post(f"/api/auth/join/{token}", json={"name": "Mo", "email": "mo@example.com"})
    magic = re.search(r"/api/auth/magic/([A-Za-z0-9_-]+)", capsys.readouterr().out).group(1)
    monkeypatch.setattr(settings, "app_env", "test")
    assert client_for(a).post(f"/api/people/invites/{link['id']}/cancel").status_code == 200
    r = guest.post(f"/api/auth/magic/{magic}", headers={"Accept": "application/json"})
    assert r.status_code == 400 and len(_users(a)) == 1


def test_join_links_use_the_numeric_address_when_one_is_set(monkeypatch):
    # a .local name is not found by every device; a number always opens
    monkeypatch.setattr(settings, "public_url", "http://studio.local:5173")
    assert auth.join_base() == "http://studio.local:5173"
    monkeypatch.setattr(settings, "public_url_address", "http://192.168.1.20:5173/")
    assert auth.join_base() == "http://192.168.1.20:5173"
