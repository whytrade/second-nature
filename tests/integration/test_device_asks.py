"""Device asks: a device on the local network opens the address and asks; a
person signed in on a nearby screen accepts with one press and it is in.
Bound to the asking browser's own secret, single use, short-lived, limited,
local network only, answered by a person only, undone for a short while."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend import auth, db, device_asks
from backend.main import app
from backend.session import Session

from .test_packs_api import client_for

PHONE = "192.168.1.20"
LAPTOP = "192.168.1.10"  # a signed-in screen on the same network


def device(address: str = PHONE, **headers: str) -> TestClient:
    return TestClient(app, client=(address, 5000), headers=headers or None)


def screen(session: Session, address: str = LAPTOP) -> TestClient:
    c = TestClient(app, client=(address, 5001))
    c.cookies.set(auth.COOKIE, auth.create_session(session.user_id, session.tenant_id))
    return c


def ask(client: TestClient, kind: str | None = "phone"):
    return client.post("/api/auth/ask", json={"kind": kind} if kind else {})


def rows() -> list[dict]:
    with db.admin_conn() as conn:
        return db.query(conn, "SELECT * FROM device_asks ORDER BY created_at")


def shift(column: str, by: timedelta, ask_id: str) -> None:
    """Move one ask's clock back (time passing, without waiting)."""
    assert column in ("expires_at", "answered_at", "created_at")
    with db.admin_conn() as conn:
        db.execute(
            conn, f"UPDATE device_asks SET {column} = {column} - %s WHERE id = %s", (by, ask_id)
        )


def sessions_of(session: Session) -> int:
    with db.admin_conn() as conn:
        return db.query_one(
            conn, "SELECT count(*) AS n FROM auth_sessions WHERE user_id = %s", (session.user_id,)
        )["n"]


@pytest.fixture(autouse=True)
def _no_asks(db_ready):
    with db.admin_conn() as conn:
        db.execute(conn, "DELETE FROM device_asks")
    yield


# --- the whole way ---------------------------------------------------------------------


def test_a_phone_asks_a_person_accepts_and_it_is_in(two_tenants):
    a, _ = two_tenants
    phone = device()
    r = ask(phone)
    assert r.status_code == 200, r.text
    asked = r.json()
    assert asked["state"] == "asking" and asked["kind"] == "phone" and 0 <= asked["mark"] <= 215
    secret = r.cookies.get("sn_ask")
    assert secret and "httponly" in r.headers["set-cookie"].lower()
    assert "path=/api/auth/ask" in r.headers["set-cookie"].lower()
    [row] = rows()
    assert row["secret_hash"] == auth.token_hash(secret) and secret not in str(row)
    assert str(row["address"]) == PHONE and row["answer"] is None and row["tenant_id"] is None
    left = (row["expires_at"] - row["created_at"]).total_seconds()
    assert device_asks.ASK_SECONDS - 5 < left <= device_asks.ASK_SECONDS

    public = {k: asked[k] for k in ("id", "mark", "kind")}
    assert phone.get("/api/auth/ask").json() == {"state": "asking", **public, "seen": False}
    laptop = screen(a)
    shown = laptop.get("/api/auth/asks").json()
    # no address, no secret (``joined``: uses of this person's own links, none here)
    assert shown == {"asks": [public], "answered": [], "joined": []}
    # being shown on a signed-in screen is a stage the phone sees too
    assert phone.get("/api/auth/ask").json() == {"state": "asking", **public, "seen": True}

    before = sessions_of(a)
    assert laptop.post(f"/api/auth/asks/{asked['id']}/accept").status_code == 200
    assert laptop.get("/api/auth/asks").json() == {
        "asks": [],
        "answered": [{**public, "stage": "accepted"}],
        "joined": [],
    }
    assert phone.get("/api/auth/ask").json() == {"state": "accepted"}
    assert phone.get("/api/auth/me").status_code == 401  # not in until it takes it

    done = phone.post("/api/auth/ask/in")
    assert done.status_code == 200, done.text
    assert done.json()["user"]["id"] == str(a.user_id) and done.json()["tenant"]["id"] == str(
        a.tenant_id
    )
    assert phone.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)
    # the screen that accepted sees it is in: both land together
    assert laptop.get("/api/auth/asks").json()["answered"] == [{**public, "stage": "in"}]
    assert not phone.cookies.get("sn_ask")  # the ask's cookie is gone
    assert sessions_of(a) == before + 1
    # the session lasts like any other sign-in
    with db.admin_conn() as conn:
        s = db.query_one(conn, "SELECT expires_at - now() AS left FROM auth_sessions "
                               "WHERE token_hash = %s", (rows()[0]["session_hash"],))  # fmt: skip
    assert s["left"] > timedelta(days=29)


def test_replay_of_an_accepted_ask_gets_nothing(two_tenants):
    a, _ = two_tenants
    phone = device()
    r = ask(phone)
    secret, ask_id = r.cookies.get("sn_ask"), r.json()["id"]
    screen(a).post(f"/api/auth/asks/{ask_id}/accept")
    # another browser cannot take it: the secret is the asking browser's own
    other = device("192.168.1.21")
    other.cookies.set("sn_ask", "x" * 43, path="/api/auth/ask")
    assert other.post("/api/auth/ask/in").status_code == 400
    assert device("192.168.1.22").post("/api/auth/ask/in").status_code == 400
    assert phone.post("/api/auth/ask/in").status_code == 200
    taken = sessions_of(a)
    # the same secret again (replayed): nothing
    again = device()
    again.cookies.set("sn_ask", secret, path="/api/auth/ask")
    late = again.post("/api/auth/ask/in")
    assert late.status_code == 400 and not late.cookies.get(auth.COOKIE)
    assert again.get("/api/auth/ask").json() == {"state": "none"}
    assert sessions_of(a) == taken
    # and it cannot be answered again
    assert screen(a).post(f"/api/auth/asks/{ask_id}/accept").status_code == 409


def test_a_reload_keeps_the_same_ask_and_a_new_one_ends_the_last(two_tenants):
    phone = device()
    first = ask(phone).json()
    assert ask(phone).json() == first  # the same browser, the same mark
    other = ask(device()).json()  # another browser at the same address
    assert other["id"] != first["id"]
    assert phone.get("/api/auth/ask").json() == {"state": "no_answer"}
    assert len([r for r in rows() if r["answer"] is None]) == 2  # the first ended, not answered


# --- where an ask may come from, and who sees it ------------------------------------------


@pytest.mark.parametrize(
    "client",
    [
        {"address": "203.0.113.9"},  # the internet
        {"address": "100.64.1.1"},  # shared carrier space is not the local network
        {"address": "127.0.0.1"},  # this machine (or a tunnel on it that names nobody)
        {"address": "127.0.0.1", "X-Forwarded-For": "203.0.113.9"},  # through the web server
        # a forged first hop does not make a local device: the proxy's own hop is last
        {"address": "127.0.0.1", "X-Forwarded-For": "192.168.1.20, 203.0.113.9"},
        # a header from a caller that is not this machine's proxy is not believed
        {"address": "203.0.113.9", "X-Forwarded-For": "192.168.1.20"},
        {"address": "127.0.0.1", "X-Forwarded-For": "unknown"},
    ],
)
def test_an_ask_from_outside_the_local_network_is_refused(two_tenants, client):
    address = client.pop("address")
    r = ask(device(address, **client))
    assert r.status_code == 403 and not r.cookies.get("sn_ask")
    assert rows() == []


@pytest.mark.parametrize(
    "address,headers,stored",
    [
        ("127.0.0.1", {"X-Forwarded-For": "192.168.1.30"}, "192.168.1.30"),  # via the dev proxy
        ("127.0.0.1", {"X-Forwarded-For": "::ffff:192.168.1.31"}, "192.168.1.31"),
        ("10.0.0.7", {}, "10.0.0.7"),
        ("fd12::7", {}, "fd12::7"),
    ],
)
def test_an_ask_from_the_local_network_is_taken(two_tenants, address, headers, stored):
    r = ask(device(address, **headers))
    assert r.status_code == 200, r.text
    assert [str(x["address"]) for x in rows()] == [stored]


def test_a_screen_off_the_local_network_sees_nothing_and_cannot_answer(two_tenants):
    a, _ = two_tenants
    ask_id = ask(device()).json()["id"]
    far = screen(a, "203.0.113.5")
    assert far.get("/api/auth/asks").json() == {"asks": [], "answered": [], "joined": []}
    assert far.post(f"/api/auth/asks/{ask_id}/accept").status_code == 403
    # this machine itself is nearby
    assert len(screen(a, "127.0.0.1").get("/api/auth/asks").json()["asks"]) == 1


def test_only_a_signed_in_person_answers(two_tenants):
    a, _ = two_tenants
    ask_id = ask(device()).json()["id"]
    assert device(LAPTOP).get("/api/auth/asks").status_code == 401
    assert device(LAPTOP).post(f"/api/auth/asks/{ask_id}/accept").status_code == 401
    # an agent key is not a person (and never reaches these routes at all)
    secret = client_for(a).post("/api/access-keys", json={"name": "k", "scope": "read_write"})
    agent = TestClient(app, client=(LAPTOP, 5002),
                       headers={"Authorization": f"Bearer {secret.json()['secret']}"})  # fmt: skip
    assert agent.get("/api/auth/asks").status_code == 401
    assert agent.post(f"/api/auth/asks/{ask_id}/accept").status_code == 401
    # ...nor is a linked folder, nor the system, whatever route reaches the module
    for who in (
        Session(tenant_id=a.tenant_id, user_id=a.user_id, role=a.role, key_id=a.user_id),
        Session(tenant_id=a.tenant_id, user_id=a.user_id, role=a.role, link_id=a.user_id),
        Session.system(a.tenant_id),
    ):
        with pytest.raises(PermissionError):
            device_asks.answer(who, ask_id, accept=True)
    assert rows()[0]["answer"] is None


def test_another_workspace_sees_the_ask_and_accepting_there_signs_in_there(two_tenants):
    a, b = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    assert len(screen(a).get("/api/auth/asks").json()["asks"]) == 1
    assert len(screen(b, "192.168.1.11").get("/api/auth/asks").json()["asks"]) == 1
    assert screen(b, "192.168.1.11").post(f"/api/auth/asks/{ask_id}/accept").status_code == 200
    assert screen(a).post(f"/api/auth/asks/{ask_id}/accept").status_code == 409  # first one wins
    me = phone.post("/api/auth/ask/in").json()
    assert me["user"]["id"] == str(b.user_id) and me["tenant"]["id"] == str(b.tenant_id)


# --- answers ---------------------------------------------------------------------------


def test_turned_away_and_that_address_waits(two_tenants):
    a, _ = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    assert screen(a).post(f"/api/auth/asks/{ask_id}/turn-away").status_code == 200
    assert phone.get("/api/auth/ask").json() == {"state": "turned_away"}
    assert phone.post("/api/auth/ask/in").status_code == 400
    # asking again from there is held off, from a fresh browser too
    assert ask(device()).json() == {"state": "turned_away"}
    assert len(rows()) == 1
    # another device is not
    assert ask(device("192.168.1.40")).json()["state"] == "asking"
    # the hold-off passes
    shift("answered_at", device_asks.HOLD_OFF + timedelta(seconds=5), ask_id)
    assert ask(device()).json()["state"] == "asking"


def test_an_ask_nobody_answers_expires(two_tenants):
    a, _ = two_tenants
    phone = device()
    first = ask(phone).json()
    shift("expires_at", timedelta(seconds=device_asks.ASK_SECONDS + 1), first["id"])
    assert phone.get("/api/auth/ask").json() == {"state": "no_answer"}
    assert screen(a).get("/api/auth/asks").json()["asks"] == []
    assert screen(a).post(f"/api/auth/asks/{first['id']}/accept").status_code == 409
    again = ask(phone).json()  # ask again: a new ask
    assert again["state"] == "asking" and again["id"] != first["id"]


def test_an_accept_the_device_never_took_lapses(two_tenants):
    a, _ = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    screen(a).post(f"/api/auth/asks/{ask_id}/accept")
    shift("answered_at", timedelta(seconds=device_asks.TAKE_SECONDS + 1), ask_id)
    assert phone.get("/api/auth/ask").json() == {"state": "none"}
    assert phone.post("/api/auth/ask/in").status_code == 400


def test_undo_signs_the_device_back_out(two_tenants):
    a, b = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    laptop = screen(a)
    laptop.post(f"/api/auth/asks/{ask_id}/accept")
    assert phone.post("/api/auth/ask/in").status_code == 200
    assert phone.get("/api/auth/me").status_code == 200
    # only the person who accepted may undo
    assert screen(b, "192.168.1.11").post(f"/api/auth/asks/{ask_id}/undo").status_code == 409
    assert laptop.post(f"/api/auth/asks/{ask_id}/undo").status_code == 200
    assert phone.get("/api/auth/me").status_code == 401  # signed back out
    assert laptop.get("/api/auth/me").status_code == 200  # the person stays in
    assert ask(device()).json() == {"state": "turned_away"}  # and that address waits


def test_undo_before_the_device_took_it_turns_it_away(two_tenants):
    a, _ = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    laptop = screen(a)
    laptop.post(f"/api/auth/asks/{ask_id}/accept")
    assert laptop.post(f"/api/auth/asks/{ask_id}/undo").status_code == 200
    assert phone.get("/api/auth/ask").json() == {"state": "turned_away"}
    assert phone.post("/api/auth/ask/in").status_code == 400


def test_undo_is_for_a_short_while_only(two_tenants):
    a, _ = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    laptop = screen(a)
    laptop.post(f"/api/auth/asks/{ask_id}/accept")
    phone.post("/api/auth/ask/in")
    shift("answered_at", timedelta(seconds=device_asks.UNDO_SECONDS + 1), ask_id)
    assert laptop.post(f"/api/auth/asks/{ask_id}/undo").status_code == 409
    assert phone.get("/api/auth/me").status_code == 200  # it stays in


# --- limits ----------------------------------------------------------------------------


def test_asks_per_address_are_limited(two_tenants):
    for _ in range(device_asks.PER_ADDRESS_HOUR):
        assert ask(device()).json()["state"] == "asking"
    r = ask(device())
    assert r.status_code == 429 and not r.cookies.get("sn_ask")
    assert ask(device("192.168.1.41")).status_code == 200  # another device is not


def test_asks_waiting_in_all_are_limited_and_never_share_a_colour(two_tenants):
    marks = [
        ask(device(f"192.168.1.{50 + i}")).json()["mark"] for i in range(device_asks.WAITING_MAX)
    ]
    r = ask(device("192.168.1.99"))
    assert r.status_code == 429
    parts = [device_asks.split_mark(m) for m in marks]
    assert len({t for t, _, _ in parts}) == len(parts)  # every top colour differs
    assert len({b for _, b, _ in parts}) == len(parts)  # every bottom colour differs
    assert all(t != b for t, b, _ in parts)


def test_cross_site_asks_and_answers_are_refused(two_tenants):
    a, _ = two_tenants
    evil = {"Origin": "https://evil.example"}
    assert ask(device(**evil)).status_code == 403
    ask_id = ask(device()).json()["id"]
    laptop = screen(a)
    assert laptop.post(f"/api/auth/asks/{ask_id}/accept", headers=evil).status_code == 403
    assert rows()[0]["answer"] is None


def test_a_device_says_what_it_is_or_the_server_guesses(two_tenants):
    assert ask(device("192.168.1.60"), kind="tablet").json()["kind"] == "tablet"
    mobile = device("192.168.1.61", **{"User-Agent": "Something/1.0 (Mobile) Mobi"})
    assert ask(mobile, kind=None).json()["kind"] == "phone"
    assert ask(device("192.168.1.62"), kind=None).json()["kind"] == "computer"
    assert device("192.168.1.63").post("/api/auth/ask", json={"kind": "toaster"}).status_code == 422


def test_before_the_migration_the_poll_fails_quietly(two_tenants, monkeypatch):
    a, _ = two_tenants

    def missing(*_a, **_k):
        raise psycopg.errors.UndefinedTable("relation device_asks does not exist")

    for name in ("waiting", "ask", "state"):
        monkeypatch.setattr(device_asks, name, missing)
    assert screen(a).get("/api/auth/asks").json() == {"asks": [], "answered": [], "joined": []}
    assert ask(device()).status_code == 503
    phone = device()
    phone.cookies.set("sn_ask", "x" * 43, path="/api/auth/ask")
    assert phone.get("/api/auth/ask").json() == {"state": "none"}


def test_the_address_another_device_opens(two_tenants, monkeypatch):
    a, _ = two_tenants
    from backend.config import settings

    monkeypatch.setattr(settings, "public_url", "http://studio.local:5173")
    monkeypatch.setattr(settings, "public_url_address", "http://192.168.50.58:5173")
    assert screen(a).get("/api/auth/address").json()["address"] == "http://192.168.50.58:5173"
    assert device(LAPTOP).get("/api/auth/address").status_code == 401  # signed-in only


# --- stages both screens show ------------------------------------------------------------


def test_only_a_nearby_person_being_shown_it_marks_it_seen(two_tenants):
    a, _ = two_tenants
    phone = device()
    ask(phone)
    seen = lambda: phone.get("/api/auth/ask").json()["seen"]  # noqa: E731
    assert screen(a, "203.0.113.5").get("/api/auth/asks").status_code == 200  # far away
    assert device(LAPTOP).get("/api/auth/asks").status_code == 401  # nobody signed in
    secret = client_for(a).post("/api/access-keys", json={"name": "k", "scope": "read"})
    agent = TestClient(app, client=(LAPTOP, 5002),
                       headers={"Authorization": f"Bearer {secret.json()['secret']}"})  # fmt: skip
    assert agent.get("/api/auth/asks").status_code == 401
    assert seen() is False
    screen(a).get("/api/auth/asks")
    assert seen() is True
    first = rows()[0]["seen_at"]
    screen(a).get("/api/auth/asks")
    assert rows()[0]["seen_at"] == first  # the first time it was shown, kept


def test_the_answered_stage_is_the_accepters_own(two_tenants):
    a, b = two_tenants
    phone = device()
    ask_id = ask(phone).json()["id"]
    laptop, other = screen(a), screen(b, "192.168.1.11")
    laptop.post(f"/api/auth/asks/{ask_id}/accept")
    assert other.get("/api/auth/asks").json() == {"asks": [], "answered": [], "joined": []}
    assert [x["stage"] for x in laptop.get("/api/auth/asks").json()["answered"]] == ["accepted"]
    laptop.post(f"/api/auth/asks/{ask_id}/undo")
    assert laptop.get("/api/auth/asks").json()["answered"] == []
    # a turned-away ask is never an answered one
    second = ask(device("192.168.1.44")).json()["id"]
    laptop.post(f"/api/auth/asks/{second}/turn-away")
    assert laptop.get("/api/auth/asks").json() == {"asks": [], "answered": [], "joined": []}


def test_an_answered_stage_lapses_with_the_accept(two_tenants):
    a, _ = two_tenants
    ask_id = ask(device()).json()["id"]
    laptop = screen(a)
    laptop.post(f"/api/auth/asks/{ask_id}/accept")
    shift("answered_at", timedelta(seconds=device_asks.TAKE_SECONDS + 1), ask_id)
    assert laptop.get("/api/auth/asks").json()["answered"] == []


# --- through a proxy (the server's TLS proxy, docker-compose.yml) --------------------------


def test_through_an_untrusted_proxy_nobody_is_on_the_local_network(two_tenants, monkeypatch):
    """The proxy's own address is local: taken as the visitor's, it would let
    anyone on the internet ask, and any screen anywhere see and answer asks."""
    from backend.config import settings  # noqa: PLC0415

    monkeypatch.setattr(settings, "trusted_proxies", "")
    a, _ = two_tenants
    outsider = TestClient(app, client=("172.18.0.3", 5000), headers={"X-Forwarded-For": "203.0.113.9"})
    assert ask(outsider).status_code == 403 and rows() == []
    far_screen = TestClient(app, client=("172.18.0.3", 5001), headers={"X-Forwarded-For": "203.0.113.9"})
    far_screen.cookies.set(auth.COOKIE, auth.create_session(a.user_id, a.tenant_id))
    assert ask(device()).status_code == 200  # a phone straight in, on the network
    assert far_screen.get("/api/auth/asks").json()["asks"] == []


def test_through_a_trusted_proxy_the_visitors_own_address_counts(two_tenants, monkeypatch):
    from backend.config import settings  # noqa: PLC0415

    monkeypatch.setattr(settings, "trusted_proxies", "172.18.0.0/16")
    outsider = TestClient(app, client=("172.18.0.3", 5000), headers={"X-Forwarded-For": "203.0.113.9"})
    assert ask(outsider).status_code == 403
    phone = TestClient(app, client=("172.18.0.3", 5002), headers={"X-Forwarded-For": PHONE})
    assert ask(phone).status_code == 200
    assert str(rows()[0]["address"]) == PHONE
