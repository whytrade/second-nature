"""Where it runs (``backend/reach.py``): This computer / This network, chosen in the
app by the owner at that computer, and the gate in front of every route and file.

The gate only applies where the server itself listens beyond loopback (``start.sh``
binds every address); then This computer refuses every peer but loopback, This
network every peer off the local network. The peer is the socket's address: no
header widens it. A server (``APP_ENV=prod``) is never gated or switched here."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import auth, reach
from backend.config import Settings, settings
from backend.main import app

LAN_PHONE = "192.168.1.20"
FAR = "203.0.113.9"


@pytest.fixture(autouse=True)
def _own_install(monkeypatch, tmp_path):
    """A person's install as start.sh runs it: every address, its own data folder."""
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "bind_host", "::")
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "port", 8123)
    monkeypatch.setattr(settings, "public_url", "http://localhost:5173")
    monkeypatch.setattr(settings, "public_url_address", "")
    monkeypatch.setattr(reach, "_choice", None)
    monkeypatch.setattr(reach, "_EXPLICIT", set())
    monkeypatch.setattr(reach, "lan_ip", lambda: "192.168.1.5")
    monkeypatch.setattr(reach, "lan_name", lambda: "studio.local")
    reach.apply()


def _as(peer: str, session=None, **headers) -> TestClient:
    c = TestClient(app, client=(peer, 5555), headers=headers)
    if session is not None:
        c.cookies.set(auth.COOKIE, auth.create_session(session.user_id, session.tenant_id))
    return c


def test_a_fresh_install_is_this_computer_only(db_ready):
    assert reach.place() == "computer" and settings.public_url == "http://localhost:8123"
    assert _as("127.0.0.1").get("/api/health").status_code == 200
    assert _as("::1").get("/api/health").status_code == 200
    for peer in (LAN_PHONE, FAR, "::ffff:192.168.1.20", "fd00::5"):
        r = _as(peer).get("/api/health")
        assert r.status_code == 403 and reach.REFUSED in r.text and "status" not in r.text
        # nothing at all: not the sign-in door, not a file, not an unknown path
        assert _as(peer).get("/").status_code == 403
        assert _as(peer).post("/api/auth/signup", json={"name": "Eve"}).status_code == 403


def test_no_header_lets_another_computer_in(db_ready):
    for headers in ({"X-Forwarded-For": "127.0.0.1"}, {"Forwarded": "for=127.0.0.1"},
                    {"X-Real-IP": "::1"}, {"Host": "localhost:8123"}):  # fmt: skip
        assert _as(LAN_PHONE, **headers).get("/api/health").status_code == 403


@pytest.mark.parametrize("word", ["", "NETWORK", "network please", "open", "\x00"])
def test_a_garbled_or_missing_choice_is_this_computer(db_ready, tmp_path, word):
    (tmp_path / reach.FILE).write_text(word)
    reach._choice = None
    assert reach.place() == "computer" and _as(LAN_PHONE).get("/api/health").status_code == 403
    (tmp_path / reach.FILE).unlink()
    reach._choice = None
    assert reach.place() == "computer"


def test_the_owner_here_opens_it_to_the_network_and_shuts_it(make_tenant, tmp_path):
    a = make_tenant("Acme")
    here = _as("127.0.0.1", a)
    facts = here.get("/api/auth/address").json()
    assert facts == {"place": "computer", "open_at": None, "can_change": True,
                     "address": "http://localhost:8123"}  # fmt: skip
    r = here.post("/api/auth/reach", json={"place": "network"})
    assert r.status_code == 200, r.text
    assert r.json() == {"place": "network", "open_at": "http://192.168.1.5:8123",
                        "can_change": True, "address": "http://192.168.1.5:8123"}  # fmt: skip
    assert (tmp_path / reach.FILE).read_text().strip() == "network"
    # links follow at once: by name, and by number for join links
    assert settings.public_url == "http://studio.local:8123"
    assert auth.join_base() == "http://192.168.1.5:8123"
    # the network is in; the internet is not
    assert _as(LAN_PHONE).get("/api/health").status_code == 200
    assert _as("fe80::1").get("/api/health").status_code == 200
    assert _as(FAR).get("/api/health").status_code == 403
    # kept across a restart
    reach._choice = None
    assert reach.place() == "network"
    # and shut again
    assert here.post("/api/auth/reach", json={"place": "computer"}).json()["place"] == "computer"
    assert _as(LAN_PHONE).get("/api/health").status_code == 403
    assert settings.public_url == "http://localhost:8123"


def test_only_the_owner_at_this_computer_can_change_it(make_tenant):
    a = make_tenant("Acme")
    here = _as("127.0.0.1", a)
    here.post("/api/auth/reach", json={"place": "network"})
    # from the network (now let in): sees where it runs, cannot change it either way
    phone = _as(LAN_PHONE, a)
    assert phone.get("/api/auth/address").json()["can_change"] is False
    assert phone.post("/api/auth/reach", json={"place": "computer"}).status_code == 403
    # through a proxy on this computer that names someone else
    proxied = _as("127.0.0.1", a, **{"X-Forwarded-For": LAN_PHONE})
    assert proxied.post("/api/auth/reach", json={"place": "computer"}).status_code == 403
    # cross-site, from this computer
    evil = _as("127.0.0.1", a, Origin="http://evil.example")
    assert evil.post("/api/auth/reach", json={"place": "computer"}).status_code == 403
    assert reach.place() == "network"


def test_a_member_cannot_change_it(make_tenant):
    from backend import db  # noqa: PLC0415

    a = make_tenant("Acme")
    with db.admin_conn() as conn:
        user = auth.add_member(conn, a.tenant_id, name="Bo", email="bo@acme.test")
    c = TestClient(app, client=("127.0.0.1", 5555))
    c.cookies.set(auth.COOKIE, auth.create_session(user["id"], a.tenant_id))
    assert c.get("/api/auth/address").json()["can_change"] is False
    assert c.post("/api/auth/reach", json={"place": "network"}).status_code == 403
    assert reach.place() == "computer"


def test_signed_out_cannot_change_it(db_ready):
    assert _as("127.0.0.1").post("/api/auth/reach", json={"place": "network"}).status_code == 401


def test_name_only_start_stays_this_computers_on_the_network(make_tenant):
    a = make_tenant("Acme")
    _as("127.0.0.1", a).post("/api/auth/reach", json={"place": "network"})
    phone = _as(LAN_PHONE)
    assert phone.get("/api/auth/mode").json()["local_owner"] is False
    assert phone.post("/api/auth/signup", json={"name": "Eve"}).status_code == 422
    assert phone.post("/api/auth/dev-login", json={"email": a.email}).status_code == 404
    assert _as("127.0.0.1").post("/api/auth/signup", json={"name": "Ada"}).status_code == 200


def test_where_the_server_cannot_switch_it_offers_nothing(make_tenant, monkeypatch):
    a = make_tenant("Acme")
    # make dev: loopback only, how it was started decides; nobody is gated here
    monkeypatch.setattr(settings, "bind_host", "127.0.0.1")
    here = _as("127.0.0.1", a)
    assert here.get("/api/auth/address").json()["can_change"] is False
    assert here.post("/api/auth/reach", json={"place": "network"}).status_code == 409
    monkeypatch.setattr(settings, "public_url", "http://studio.local:5173")
    assert reach.place() == "network"
    # a server: never gated, never switched, its address said
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(settings, "bind_host", "0.0.0.0")
    monkeypatch.setattr(settings, "public_url", "https://work.example.org")
    assert reach.facts(may_change=True) == {
        "place": "server", "open_at": "https://work.example.org", "can_change": False}  # fmt: skip
    assert _as(FAR).get("/api/health").status_code == 200


def test_an_explicit_public_url_wins(make_tenant, monkeypatch):
    monkeypatch.setattr(reach, "_EXPLICIT", {"public_url"})
    monkeypatch.setattr(settings, "public_url", "http://desk.example:9000")
    a = make_tenant("Acme")
    _as("127.0.0.1", a).post("/api/auth/reach", json={"place": "network"})
    assert settings.public_url == "http://desk.example:9000"


def test_own_install_mode_is_name_only_without_dev_shortcuts():
    s = Settings(_env_file=None, app_env="local")
    assert s.local_owner_allowed and not s.is_dev
    assert Settings(_env_file=None, app_env="local", local_owner=False).local_owner_allowed is False
    assert Settings(_env_file=None, app_env="prod", local_owner=True).local_owner_allowed is False


def test_this_computers_ipv6_address_is_looked_up_once_a_minute(monkeypatch):
    """``on_this_network`` runs for every IPv6 caller on This network; the
    lookup of this computer's own address (a socket) is kept for a minute."""
    import ipaddress

    made = []
    real = reach.socket.socket

    def counting(*a, **k):
        made.append(a)
        return real(*a, **k)

    monkeypatch.setattr(reach, "_v6", None, raising=False)
    monkeypatch.setattr(reach.socket, "socket", counting)
    for _ in range(50):
        reach.on_this_network("2001:db8:1::5")
    assert len(made) == 1
    monkeypatch.setattr(reach, "_v6", (reach.time.monotonic() - 61, ipaddress.ip_address("2001:db8::1")))
    reach.on_this_network("2001:db8:1::5")
    assert len(made) == 2
