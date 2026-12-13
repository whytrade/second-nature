"""The desktop app's server side: who may download it, the tie its file carries
(single use, short-lived, hashed at rest, never the long-lived session; a stale
file gets nobody in), the same-computer tie (local network only), and the name
a computer gives itself (Settings, and agent sessions it sends)."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from backend import auth, db, desktop_app
from backend.config import settings
from backend.main import app
from backend.session import Session

PC = "192.168.1.30"  # the person's Windows PC on their network
MAC = "192.168.1.31"
WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
MAC_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
HOST = "192.168.1.20:5173"  # how the PC reaches the server


@pytest.fixture(autouse=True)
def _builds(monkeypatch, tmp_path):
    """Builds in a DATA_DIR of their own (never the repository)."""
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    desktop_app.tie_tries.clear()
    yield


def put_build(kind: str, name: str, body: bytes = b"MZ signed bytes") -> Path:
    folder = Path(settings.data_dir) / "apps" / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(body)
    return path


def signed_in(who: Session, address: str = PC, ua: str = WIN_UA) -> TestClient:
    c = TestClient(app, client=(address, 5000), base_url=f"http://{HOST}",
                   headers={"User-Agent": ua})  # fmt: skip
    c.cookies.set(auth.COOKIE, auth.create_session(who.user_id, who.tenant_id))
    return c


def fresh_app(address: str = PC) -> TestClient:
    """The app's own window on a computer, signed in to nothing yet."""
    return TestClient(app, client=(address, 5001), base_url=f"http://{HOST}")


def download(c: TestClient, kind: str = "windows"):
    return c.get(f"/api/app/download/{kind}")


def blob_of(r) -> str:
    disp = unquote(r.headers["content-disposition"])
    m = re.search(r"\[([a-z2-7]+)\]", disp)
    assert m, disp
    return m.group(1)


def ties() -> list[dict]:
    with db.admin_conn() as conn:
        return db.query(conn, "SELECT * FROM app_ties ORDER BY created_at, id")


def shift(by: timedelta) -> None:
    with db.admin_conn() as conn:
        db.execute(conn, "UPDATE app_ties SET expires_at = expires_at - %s", (by,))


def use(c: TestClient, token: str | None, kind: str = "windows"):
    return c.post("/api/app/tie", json={"token": token, "kind": kind} if token else {"kind": kind})


# --- builds and who may download ---------------------------------------------------------


def test_only_kinds_with_a_build_are_offered_and_only_to_a_person(two_tenants):
    a, _ = two_tenants
    pc = signed_in(a)
    assert pc.get("/api/app/builds").json() == {"builds": [], "mine": "windows"}
    assert download(pc).status_code == 404
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    put_build("mac", "second-self_0.1.0_aarch64.dmg")
    put_build("mac", "notes.txt")  # not an installer: never served
    out = pc.get("/api/app/builds").json()
    assert [b["kind"] for b in out["builds"]] == ["mac", "windows"]
    assert {b["label"] for b in out["builds"]} == {"Mac", "Windows PC"}
    assert signed_in(a, MAC, MAC_UA).get("/api/app/builds").json()["mine"] == "mac"
    nobody = fresh_app()
    assert nobody.get("/api/app/builds").status_code == 401
    assert download(nobody).status_code == 401
    assert ties() == []


def test_a_download_from_another_site_makes_no_tie(two_tenants):
    a, _ = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    r = signed_in(a).get("/api/app/download/windows", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and ties() == []


# --- the tie in the file's name -----------------------------------------------------------


def test_the_windows_file_carries_a_tie_that_brings_that_pc_in_once(two_tenants):
    a, b = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe", b"MZ the same signed bytes")
    r = download(signed_in(a))
    assert r.status_code == 200 and r.content == b"MZ the same signed bytes"  # the file is untouched
    assert r.headers["cache-control"] == "no-store"
    secret, origin = desktop_app.read_blob(blob_of(r))
    assert origin == f"http://{HOST}"  # where the PC reaches the server
    disp = r.headers["content-disposition"]  # plain for every browser, and encoded
    assert disp.startswith(f'attachment; filename="second-self_0.1.0_x64-setup [{blob_of(r)}].exe"; filename*=UTF-8')
    [row] = ties()  # hashed at rest: the secret itself is never kept
    assert row["secret_hash"] == auth.token_hash(secret) and secret not in str(row)
    assert row["kind"] == "windows" and str(row["address"]) == PC and row["used_at"] is None

    pc_app = fresh_app()
    first = use(pc_app, secret)
    assert first.status_code == 200, first.text
    assert first.json()["user"]["id"] == str(a.user_id)
    assert first.json()["tenant"]["id"] == str(a.tenant_id)
    assert pc_app.get("/api/auth/me").json()["tenant"]["id"] == str(a.tenant_id)
    # a new sign-in of its own, never the downloader's long-lived session
    [row] = ties()
    assert row["used_at"] is not None
    assert row["session_hash"] == auth.token_hash(pc_app.cookies.get(auth.COOKIE))

    # single use: the same file opened again (or by anyone else) gets nobody in
    again = fresh_app("192.168.1.77")
    assert use(again, secret).status_code == 400 and not again.cookies.get(auth.COOKIE)
    with db.tenant_conn(b) as conn:  # the other workspace saw nothing of it
        assert db.query_one(conn, "SELECT count(*) AS n FROM users")["n"] == 1


def test_a_stale_file_gets_nobody_in(two_tenants):
    a, _ = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    secret, _ = desktop_app.read_blob(blob_of(download(signed_in(a))))
    shift(timedelta(minutes=settings.app_tie_minutes + 1))
    later = fresh_app("192.168.1.88")
    assert use(later, secret).status_code == 400
    assert use(fresh_app(), None).status_code == 400  # nor the computer that downloaded it
    assert not later.cookies.get(auth.COOKIE)


def test_by_address_only_an_app_of_the_kind_downloaded_there(two_tenants):
    """A Mac that fetched the Windows build for the PC does not use up the PC's tie."""
    a, _ = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    secret, _ = desktop_app.read_blob(blob_of(download(signed_in(a, MAC, MAC_UA))))
    assert use(fresh_app(MAC), None, kind="mac").status_code == 400
    assert use(fresh_app(PC), secret, kind="windows").status_code == 200  # the PC, by the file's name


def test_a_person_keeps_a_few_live_ties_a_new_one_ends_the_oldest(two_tenants):
    a, _ = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    pc = signed_in(a)
    secrets_ = [desktop_app.read_blob(blob_of(download(pc)))[0] for _ in range(4)]
    assert use(fresh_app("192.168.1.90"), secrets_[0]).status_code == 400
    assert use(fresh_app("192.168.1.91"), secrets_[3]).status_code == 200


def test_made_up_secrets_are_counted_and_then_refused(two_tenants):
    a, _ = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    secret, _ = desktop_app.read_blob(blob_of(download(signed_in(a))))
    guesser = fresh_app("192.168.1.66")
    for _ in range(10):
        assert use(guesser, "a" * 20).status_code == 400
    assert use(guesser, secret).status_code == 429  # even the right one, for a while
    assert use(guesser, "not a secret!").status_code == 429


def test_a_tie_is_used_only_from_this_apps_own_page(two_tenants):
    a, _ = two_tenants
    put_build("windows", "second-self_0.1.0_x64-setup.exe")
    secret, _ = desktop_app.read_blob(blob_of(download(signed_in(a))))
    r = fresh_app().post("/api/app/tie", json={"token": secret, "kind": "windows"},
                         headers={"Origin": "http://evil.example"})  # fmt: skip
    assert r.status_code == 403
    assert ties()[0]["used_at"] is None


# --- the same computer, by its address (a Mac's disk image keeps no name) ------------------


def test_the_mac_that_downloaded_it_comes_in_by_its_address(two_tenants):
    a, _ = two_tenants
    put_build("mac", "second-self_0.1.0_aarch64.dmg")
    r = download(signed_in(a, MAC, MAC_UA), "mac")
    assert "[" not in r.headers["content-disposition"]  # nothing in the name: it would be lost
    assert use(fresh_app("192.168.1.32"), None, "mac").status_code == 400  # another computer
    mac_app = fresh_app(MAC)
    assert use(mac_app, None, "mac").status_code == 200
    assert mac_app.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)
    assert use(fresh_app(MAC), None, "mac").status_code == 400  # once


def test_never_by_address_from_this_machine(two_tenants):
    """Loopback is never "the computer that downloaded it": a tunnel on this
    machine would make anyone look like loopback (asks follow the same rule)."""
    a, _ = two_tenants
    put_build("mac", "second-self_0.1.0_aarch64.dmg")
    here = signed_in(a, "127.0.0.1", MAC_UA)
    assert download(here, "mac").status_code == 200
    assert use(fresh_app("127.0.0.1"), None, "mac").status_code == 400
    proxied = TestClient(app, client=("127.0.0.1", 5002), headers={"X-Forwarded-For": "127.0.0.1"})
    assert use(proxied, None, "mac").status_code == 400


PROXY = "172.18.0.3"  # the TLS proxy in front of a server (docker-compose.yml), on Docker's network


def through_proxy(client_ip: str, *, port: int = 5003) -> TestClient:
    """A visitor reaching the server through that proxy: the connection is the
    proxy's, and the proxy names the visitor in X-Forwarded-For."""
    return TestClient(app, client=(PROXY, port), base_url=f"http://{HOST}",
                      headers={"X-Forwarded-For": client_ip})  # fmt: skip


def test_behind_an_untrusted_proxy_nobody_comes_in_by_address(two_tenants, monkeypatch):
    """The proxy's own address is on the local network, so if it were taken as
    the visitor's, anyone on the internet could take a Mac's tie within the
    hour after its download (the session hijack). With the proxy not trusted,
    the address is unknown and no tie is used by address."""
    monkeypatch.setattr(settings, "trusted_proxies", "")
    a, _ = two_tenants
    put_build("mac", "second-self_0.1.0_aarch64.dmg")
    victim = through_proxy(MAC)
    victim.cookies.set(auth.COOKIE, auth.create_session(a.user_id, a.tenant_id))
    assert download(victim, "mac").status_code == 200
    attacker = TestClient(app, client=(PROXY, 5004), base_url=f"http://{HOST}",
                          headers={"X-Forwarded-For": "203.0.113.9"})  # fmt: skip
    assert use(attacker, None, "mac").status_code == 400
    assert use(through_proxy(MAC, port=5005), None, "mac").status_code == 400  # not even the Mac
    assert ties()[0]["used_at"] is None


def test_behind_a_trusted_proxy_only_the_mac_that_downloaded_it_comes_in(two_tenants, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxies", "172.16.0.0/12")
    a, _ = two_tenants
    put_build("mac", "second-self_0.1.0_aarch64.dmg")
    victim = through_proxy(MAC)
    victim.cookies.set(auth.COOKIE, auth.create_session(a.user_id, a.tenant_id))
    assert download(victim, "mac").status_code == 200
    assert str(ties()[0]["address"]) == MAC  # the visitor's address, not the proxy's
    # someone on the internet, and someone naming the Mac in a header of their own
    assert use(through_proxy("203.0.113.9"), None, "mac").status_code == 400
    assert use(through_proxy(f"{MAC}, 203.0.113.9"), None, "mac").status_code == 400
    assert use(TestClient(app, client=("203.0.113.9", 5006), base_url=f"http://{HOST}",
                          headers={"X-Forwarded-For": MAC}), None, "mac").status_code == 400  # fmt: skip
    mac_app = through_proxy(MAC, port=5007)
    assert use(mac_app, None, "mac").status_code == 200
    assert mac_app.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)


def test_the_proxy_itself_is_not_a_visitor(monkeypatch):
    from starlette.requests import Request  # noqa: PLC0415

    def req(peer: str, headers: dict[str, str]) -> Request:
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        return Request({"type": "http", "client": (peer, 1), "headers": raw})

    monkeypatch.setattr(settings, "trusted_proxies", "172.18.0.0/16")
    assert auth.request_address(req(PROXY, {"X-Forwarded-For": "1.2.3.4, 192.168.1.9"})) == "192.168.1.9"
    assert auth.nearby_address(req(PROXY, {})) == ""  # the proxy, passing nobody on
    assert auth.nearby_address(req(PROXY, {"X-Forwarded-For": MAC})) == MAC
    assert auth.nearby_address(req("10.0.0.7", {"X-Forwarded-For": MAC})) == ""  # an unlisted proxy
    assert auth.request_address(req("10.0.0.7", {"X-Forwarded-For": MAC})) == "10.0.0.7"
    assert auth.nearby_address(req(MAC, {})) == MAC  # straight in, on the local network


def test_the_ties_origin_is_never_loopback():
    assert desktop_app.server_origin("localhost:5173") == ""
    assert desktop_app.server_origin("127.0.0.1:5173") == ""
    assert desktop_app.server_origin(HOST) == f"http://{HOST}"
    assert desktop_app.server_origin("ada-mac.local:5173") == "http://ada-mac.local:5173"
    assert desktop_app.server_origin("bad host/../x") == ""


# --- devices: the name a computer gives itself --------------------------------------------


def test_the_app_names_its_computer_and_settings_lists_it(two_tenants):
    a, b = two_tenants
    pc = signed_in(a)
    other = signed_in(a, MAC, MAC_UA)
    assert pc.get("/api/app/devices").json() == {"devices": []}
    r = pc.post("/api/app/device", json={"name": "  Mara’s‮ PC\n", "kind": "windows"})
    assert r.status_code == 200
    other.post("/api/app/device", json={"name": "Studio Mac", "kind": "mac"})
    listed = pc.get("/api/app/devices").json()["devices"]
    assert [(d["name"], d["label"], d["this"]) for d in listed] == [
        ("Studio Mac", "Mac", False), ("Mara’s PC", "Windows PC", True)]
    assert signed_in(b).get("/api/app/devices").json() == {"devices": []}  # never another person's
    # signing the Mac out from the PC ends that sign-in
    mac_id = listed[0]["id"]
    assert signed_in(b).post(f"/api/app/devices/{mac_id}/sign-out").status_code == 404
    assert pc.post(f"/api/app/devices/{mac_id}/sign-out").status_code == 200
    assert other.get("/api/auth/me").status_code == 401
    assert [d["name"] for d in pc.get("/api/app/devices").json()["devices"]] == ["Mara’s PC"]
    assert pc.post("/api/app/device", json={"name": "​ ", "kind": "windows"}).status_code == 422


def test_agent_sessions_the_app_sends_carry_its_computers_name(two_tenants):
    from .test_history_import import REMOTE, _texts

    a, _ = two_tenants
    pc = signed_in(a)
    pc.post("/api/app/device", json={"name": "Andrew's Desktop", "kind": "windows"})
    r = pc.post("/api/files/agent-sessions", json={"files": _texts(REMOTE)})
    assert r.status_code == 200, r.text
    assert r.json()["read"]["name"] == "Agent sessions from Andrew's Desktop"
    # a browser on the same computer, with no name given: as before (a session of its own;
    # the same sessions again are already here, under the name they came with)
    again = signed_in(a).post("/api/files/agent-sessions", json={"files": _texts(REMOTE)}).json()
    assert again["added"]["new"] == 0 and again["read"]["name"] == "Agent sessions from Andrew's Desktop"
    own = '{"type": "user", "cwd": "C:\\\\Users\\\\Mara\\\\till", "message": {"role": "user", "content": "Count the till"}}'
    r = signed_in(a).post("/api/files/agent-sessions", json={"files": [own]})
    assert r.json()["read"]["name"] == "Agent sessions from Mara's Windows PC"


# --- updates: signed, newer only, from this server -----------------------------------------


def put_update(kind: str, version: str, name: str, body: bytes = b"signed update", sig: str = "c2ln"):
    folder = Path(settings.data_dir) / "apps" / kind
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(body)
    if sig:
        (folder / f"{name}.sig").write_text(sig)
    (folder / "version").write_text(version + "\n")


def test_an_installed_app_is_offered_only_a_newer_signed_build(two_tenants):
    a, _ = two_tenants
    app_ = fresh_app()  # the app's own updater: no sign-in, nothing secret
    assert app_.get("/api/app/update/mac/0.2.4").status_code == 204  # nothing built
    put_update("mac", "0.2.5", "second-self.app.tar.gz", b"the new bundle", "dW50cnVzdGVk")
    r = app_.get("/api/app/update/mac/0.2.4")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"version": "0.2.5", "url": f"http://{HOST}/api/app/update-file/mac",
                        "signature": "dW50cnVzdGVk", "notes": "", "pub_date": None}  # fmt: skip
    assert app_.get("/api/app/update-file/mac").content == b"the new bundle"
    # the same version, or an older one than what is running, is never offered
    for running in ("0.2.5", "0.3.0", "1.0.0"):
        assert app_.get(f"/api/app/update/mac/{running}").status_code == 204
    assert app_.get("/api/app/update/mac/not-a-version").status_code == 204
    # another kind gets nothing of it
    assert app_.get("/api/app/update/windows/0.0.1").status_code == 204
    assert app_.get("/api/app/update-file/windows").status_code == 404


def test_an_update_without_its_signature_is_not_offered():
    put_update("windows", "0.2.9", "second-self-setup.exe", b"MZ", sig="")
    assert fresh_app().get("/api/app/update/windows/0.2.1").status_code == 204


def test_home_and_the_builds_list_carry_the_version(two_tenants):
    a, _ = two_tenants
    put_build("windows", "second-self-setup.exe")
    put_update("windows", "0.2.7", "second-self-setup.exe", b"MZ signed bytes", "c2ln")
    pc = signed_in(a)
    assert pc.get("/api/home").json()["apps"] == {"windows": "0.2.7"}
    assert pc.get("/api/app/builds").json()["builds"][0]["version"] == "0.2.7"


def test_versions_compare_as_numbers():
    assert desktop_app.newer("0.2.10", "0.2.9") and not desktop_app.newer("0.2.9", "0.2.10")
    assert not desktop_app.newer("0.2.9", "0.2.9") and not desktop_app.newer("x", "0.1.0")
