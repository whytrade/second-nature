"""The link that brings another computer in, with no step on the computer that made it:
opened there, it gets the app tied (or the browser signed in), as the maker (``me``) or as
a new member who gives a name (``someone``, the owner's to make). Single use, short-lived
for one's own device, hashed at rest, guesses counted, cancellable before use; after use
the maker is told once and can Remove it, which ends the tie and signs out what it let in.
Never seen or touched from another workspace."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from backend import app_links, auth, db, desktop_app
from backend.config import settings
from backend.main import app
from backend.session import Role, Session

PC = "192.168.1.30"  # the other computer, on the same network
MAC = "192.168.1.31"
LAPTOP = "192.168.1.10"  # where the maker is signed in
HOST = "192.168.1.20:5173"  # how both reach the server
WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
MAC_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
PHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"


@pytest.fixture(autouse=True)
def _builds(monkeypatch, tmp_path):
    """Builds in a DATA_DIR of their own (never the repository); no failed tries carried over."""
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    app_links.link_tries.clear()
    desktop_app.tie_tries.clear()
    for kind, name in (("windows", "second-self_0.1.0_x64-setup.exe"), ("mac", "second-self_0.1.0_aarch64.dmg")):
        folder = Path(settings.data_dir) / "apps" / kind
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"the same signed bytes for everyone")
    yield


def screen(who: Session, address: str = LAPTOP) -> TestClient:
    """A screen the maker is signed in on."""
    c = TestClient(app, client=(address, 5000), base_url=f"http://{HOST}")
    c.cookies.set(auth.COOKIE, auth.create_session(who.user_id, who.tenant_id))
    return c


def browser(address: str = PC, ua: str = WIN_UA) -> TestClient:
    """A browser on the other computer, signed in to nothing."""
    return TestClient(app, client=(address, 5001), base_url=f"http://{HOST}",
                      headers={"User-Agent": ua})  # fmt: skip


def fresh_app(address: str = PC) -> TestClient:
    """The desktop app's first open there."""
    return TestClient(app, client=(address, 5002), base_url=f"http://{HOST}")


def make(c: TestClient, for_whom: str = "me") -> dict:
    r = c.post("/api/app/links", json={"for_whom": for_whom})
    assert r.status_code == 200, r.text
    return r.json()


def peek(c: TestClient, code: str):
    return c.post("/api/app/get/peek", json={"code": code})


def take(c: TestClient, code: str, got: str = "windows", name: str = ""):
    return c.post("/api/app/get/take", json={"code": code, "got": got, "name": name})


def fetch(c: TestClient):
    return c.get("/api/app/get/download")


def joined(c: TestClient) -> list[dict]:
    return c.get("/api/auth/asks").json()["joined"]


def rows() -> list[dict]:
    with db.admin_conn() as conn:
        return db.query(conn, "SELECT * FROM app_links ORDER BY created_at, id")


def ties() -> list[dict]:
    with db.admin_conn() as conn:
        return db.query(conn, "SELECT * FROM app_ties ORDER BY created_at, id")


def shift(column: str, by: timedelta) -> None:
    """Time passing for every link (without waiting)."""
    assert column in ("expires_at", "used_at")
    with db.admin_conn() as conn:
        db.execute(conn, f"UPDATE app_links SET {column} = {column} - %s", (by,))


def blob_of(r) -> str:
    m = re.search(r"\[([a-z2-7]+)\]", unquote(r.headers["content-disposition"]))
    assert m, r.headers["content-disposition"]
    return m.group(1)


def secret_of(r) -> str:
    return desktop_app.read_blob(blob_of(r))[0]


def taken(who: Session, got: str = "windows", address: str = PC, ua: str = WIN_UA):
    """A link made by ``who`` and used for ``got`` on the other computer: ``(screen, link, browser)``."""
    me = screen(who)
    link = make(me)
    other = browser(address, ua)
    r = take(other, link["code"], got)
    assert r.status_code == 200, r.text
    return me, link, other


def member(tenant: Session, name: str = "Teammate") -> Session:
    with db.admin_conn() as conn:
        u = auth.add_member(conn, tenant.tenant_id, name=name, email=f"{name.lower()}@acme.test")
    return Session(tenant_id=tenant.tenant_id, user_id=u["id"], role=Role.MEMBER, name=name)


# --- your own other device: no step on the first computer ------------------------------------


def test_your_link_brings_your_pc_in_with_nothing_done_where_you_are(two_tenants):
    a, b = two_tenants
    me = screen(a)
    link = make(me)
    # short enough to read out: the address, /get, and eight characters after '#'
    assert re.fullmatch(r"/get#[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}", link["path"])
    assert link["link"].endswith(link["path"]) and link["for_whom"] == "me"
    [row] = rows()  # hashed at rest
    assert row["code_hash"] == auth.token_hash(link["code"].replace("-", ""))
    assert link["code"].replace("-", "") not in str(row) and row["user_id"] == a.user_id

    pc = browser()
    info = peek(pc, link["code"].lower()).json()  # as typed by hand
    assert info == {"workspace": "Acme", "for_whom": "me", "taken": None, "mine": "windows",
                    "builds": info["builds"]}  # fmt: skip
    assert {x["kind"] for x in info["builds"]} == {"windows", "mac"}
    assert fetch(pc).status_code == 403  # nothing before it is used

    r = take(pc, link["code"])  # Download, and nothing else anywhere
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "path=/api/app/get" in cookie and "samesite=strict" in cookie
    r = fetch(pc)
    assert r.status_code == 200 and r.content == b"the same signed bytes for everyone"
    secret, origin = desktop_app.read_blob(blob_of(r))  # the tie rides in the name, as before
    assert origin == f"http://{HOST}"
    [tie] = ties()
    assert tie["user_id"] == a.user_id and tie["kind"] == "windows" and str(tie["address"]) == PC
    assert not pc.cookies.get(auth.COOKIE)  # the browser itself never signed in
    assert pc.get("/api/app/get/state").json() == {"state": "downloaded", "got": "windows"}

    first = fresh_app().post("/api/app/tie", json={"token": secret, "kind": "windows"})
    assert first.status_code == 200 and first.json()["user"]["id"] == str(a.user_id)

    # said to the maker once, as a fact (no gate): who and what
    [said] = joined(me)
    assert said == {"id": link["id"], "for_whom": "me", "name": None, "got": "windows",
                    "label": "Windows PC", "app": True}  # fmt: skip
    assert joined(screen(b)) == []  # never in another workspace
    assert me.post(f"/api/app/links/{link['id']}/told").json() == {"ok": True}
    assert joined(me) == []

    # single use: a second computer is told plainly, and the first gets no second app
    used = peek(browser("192.168.1.40"), link["code"])
    assert used.status_code == 410 and used.json()["detail"] == "This link was already used"
    assert take(browser("192.168.1.40"), link["code"]).status_code == 410
    assert fetch(pc).status_code == 403  # in by it already
    assert me.get(f"/api/app/links/{link['id']}").json()["live"] is False


def test_a_mac_comes_in_by_the_address_that_used_it(two_tenants):
    a, _ = two_tenants
    _, link, mac = taken(a, "mac", MAC, MAC_UA)
    r = fetch(mac)
    assert r.status_code == 200 and "[" not in r.headers["content-disposition"]  # a disk image keeps no name
    assert fresh_app("192.168.1.99").post("/api/app/tie", json={"kind": "mac"}).status_code == 400
    mac_app = fresh_app(MAC)
    assert mac_app.post("/api/app/tie", json={"kind": "mac"}).status_code == 200
    assert mac_app.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)


def test_a_phone_continues_signed_in_as_you(two_tenants):
    a, _ = two_tenants
    me = screen(a)
    link = make(me)
    phone = browser("192.168.1.46", PHONE_UA)
    assert peek(phone, link["code"]).json()["mine"] == ""
    r = take(phone, link["code"], "phone")
    assert r.status_code == 200 and r.json()["user"]["id"] == str(a.user_id)
    assert phone.get("/api/auth/me").json()["user"]["id"] == str(a.user_id)
    assert [j["label"] for j in joined(me)] == ["phone"]
    assert take(browser("192.168.1.47", PHONE_UA), link["code"], "phone").status_code == 410


# --- someone else: a new member, by name ------------------------------------------------------


def test_a_link_for_someone_brings_in_a_new_member_by_their_name(two_tenants):
    a, _ = two_tenants
    owner = screen(a)
    link = make(owner, "someone")
    assert link["for_whom"] == "someone"
    pc = browser()
    assert peek(pc, link["code"]).json()["for_whom"] == "someone"
    assert take(pc, link["code"], name="  ").status_code == 422  # the name, first
    assert rows()[0]["used_at"] is None
    r = take(pc, link["code"], name="Ines Duarte")
    assert r.status_code == 200
    with db.tenant_conn(a) as conn:
        new = db.query_one(conn, "SELECT id, name, role FROM users WHERE name = 'Ines Duarte'")
        assert db.query_one(conn, "SELECT 1 AS x FROM people WHERE user_id = %s", (new["id"],))
    assert new["role"] == "member"  # never an owner
    secret = secret_of(fetch(pc))
    app_ = fresh_app()
    assert app_.post("/api/app/tie", json={"token": secret, "kind": "windows"}).status_code == 200
    me = app_.get("/api/auth/me").json()
    assert me["user"]["id"] == str(new["id"]) and me["user"]["role"] == "member"
    [said] = joined(owner)
    assert said["name"] == "Ines Duarte" and said["for_whom"] == "someone"
    assert take(browser("192.168.1.48"), link["code"], name="Eve").status_code == 410


def test_only_the_owner_makes_a_link_for_someone(two_tenants):
    a, _ = two_tenants
    mate = screen(member(a))
    assert mate.post("/api/app/links", json={"for_whom": "someone"}).status_code == 403
    mine = make(mate)  # their own other device is theirs to bring
    r = take(browser("192.168.1.49", PHONE_UA), mine["code"], "phone")
    assert r.json()["user"]["role"] == "member"


def test_a_link_for_someone_lasts_days_yours_minutes(two_tenants):
    a, _ = two_tenants
    owner = screen(a)
    yours, theirs = make(owner), make(owner, "someone")
    shift("expires_at", timedelta(minutes=app_links.LINK_MINUTES + 1))
    assert peek(browser(), yours["code"]).status_code == 400
    assert peek(browser(), theirs["code"]).status_code == 200  # opened hours later
    shift("expires_at", timedelta(days=settings.invite_ttl_days))
    assert take(browser(), theirs["code"], name="Late").status_code == 400


# --- before and after use: cancel, Remove ---------------------------------------------------


def test_a_link_can_be_cancelled_before_use(two_tenants):
    a, _ = two_tenants
    me = screen(a)
    link = make(me)
    assert me.post(f"/api/app/links/{link['id']}/cancel").status_code == 200
    assert peek(browser(), link["code"]).status_code == 400
    assert take(browser(), link["code"]).status_code == 400
    used = taken(a)[1]
    assert me.post(f"/api/app/links/{used['id']}/cancel").status_code == 409  # too late: Remove


def test_remove_ends_the_tie_and_signs_that_computer_out(two_tenants):
    a, _ = two_tenants
    me, link, pc = taken(a)
    secret = secret_of(fetch(pc))
    pc_app = fresh_app()
    assert pc_app.post("/api/app/tie", json={"token": secret, "kind": "windows"}).status_code == 200
    assert me.post(f"/api/app/links/{link['id']}/remove").status_code == 200
    assert pc_app.get("/api/auth/me").status_code == 401
    assert fetch(pc).status_code == 403 and joined(me) == []
    assert screen(a).get("/api/auth/me").status_code == 200  # the maker's own sign-ins stand


def test_remove_before_the_app_opens_leaves_it_nothing(two_tenants):
    a, _ = two_tenants
    me, link, pc = taken(a)
    secret = secret_of(fetch(pc))
    me.post(f"/api/app/links/{link['id']}/remove")
    assert fresh_app().post("/api/app/tie", json={"token": secret, "kind": "windows"}).status_code == 400


def test_remove_signs_a_phone_out(two_tenants):
    a, _ = two_tenants
    me = screen(a)
    link = make(me)
    phone = browser("192.168.1.46", PHONE_UA)
    take(phone, link["code"], "phone")
    me.post(f"/api/app/links/{link['id']}/remove")
    assert phone.get("/api/auth/me").status_code == 401


def test_remove_signs_a_person_out_everywhere(two_tenants):
    a, _ = two_tenants
    owner = screen(a)
    link = make(owner, "someone")
    phone = browser("192.168.1.46", PHONE_UA)
    who = take(phone, link["code"], "phone", name="Bo").json()["user"]
    their = Session(tenant_id=a.tenant_id, user_id=who["id"], role=Role.MEMBER)
    elsewhere = screen(their, "192.168.1.60")  # signed in on a second device too
    own = make(elsewhere)  # and a link of their own, not yet used
    assert owner.post(f"/api/app/links/{link['id']}/remove").status_code == 200
    assert phone.get("/api/auth/me").status_code == 401
    assert elsewhere.get("/api/auth/me").status_code == 401
    assert take(browser("192.168.1.61"), own["code"]).status_code == 400  # nothing gets them back


def test_the_owner_signs_a_member_out_later(two_tenants):
    a, _ = two_tenants
    mate = member(a)
    theirs = screen(mate, "192.168.1.60")
    assert theirs.post(f"/api/people/members/{a.user_id}/sign-out").status_code == 403
    assert screen(a).post(f"/api/people/members/{mate.user_id}/sign-out").status_code == 200
    assert theirs.get("/api/auth/me").status_code == 401
    assert screen(a).post(f"/api/people/members/{a.user_id}/sign-out").status_code == 404  # never the owner


# --- one computer per link -------------------------------------------------------------------


def test_only_the_browser_and_computer_that_used_it_get_the_app(two_tenants):
    a, _ = two_tenants
    _, _, pc = taken(a)
    assert fetch(browser("192.168.1.41")).status_code == 403  # no use of its own
    stolen = browser("192.168.1.42")
    stolen.cookies.set("sn_get", pc.cookies.get("sn_get"))
    assert fetch(stolen).status_code == 403  # its secret, from another computer
    assert ties() == []
    r = fetch(pc)  # the kind it was used for, and only that
    assert r.status_code == 200 and ".exe" in r.headers["content-disposition"]


def test_a_second_download_replaces_the_first_never_two(two_tenants):
    a, _ = two_tenants
    _, _, pc = taken(a)
    first = secret_of(fetch(pc))
    second = secret_of(fetch(pc))  # a broken download, again
    assert fresh_app("192.168.1.50").post("/api/app/tie", json={"token": first, "kind": "windows"}).status_code == 400
    assert fresh_app().post("/api/app/tie", json={"token": second, "kind": "windows"}).status_code == 200
    assert fetch(pc).status_code == 403  # in by it: no more


def test_the_download_lasts_minutes(two_tenants):
    a, _ = two_tenants
    _, _, pc = taken(a)
    shift("used_at", timedelta(minutes=app_links.DOWNLOAD_MINUTES + 1))
    assert fetch(pc).status_code == 403 and ties() == []


def test_the_code_opens_nothing_but_this(two_tenants):
    a, _ = two_tenants
    link = make(screen(a))
    pc = browser()
    assert pc.post("/api/auth/code", json={"code": link["code"]}).status_code == 400
    assert pc.get(f"/api/auth/join/{link['code']}").status_code in (400, 404)
    assert pc.post("/api/app/tie", json={"token": link["code"], "kind": "windows"}).status_code == 400
    assert not pc.cookies.get(auth.COOKIE)
    assert peek(browser(), link["code"]).status_code == 200  # and the link still works


def test_no_app_for_that_computer_uses_nothing(two_tenants):
    a, _ = two_tenants
    link = make(screen(a))
    assert take(browser(), link["code"], "linux").status_code == 404
    assert rows()[0]["used_at"] is None


# --- workspaces, guesses, other sites --------------------------------------------------------


def test_another_workspace_never_sees_or_touches_a_link(two_tenants):
    a, b = two_tenants
    me, link, _ = taken(a)
    theirs = screen(b)
    assert joined(theirs) == []
    assert theirs.get(f"/api/app/links/{link['id']}").json()["live"] is False
    assert theirs.post(f"/api/app/links/{link['id']}/cancel").status_code == 409
    assert theirs.post(f"/api/app/links/{link['id']}/remove").status_code == 404
    assert theirs.post(f"/api/people/members/{a.user_id}/sign-out").status_code == 404
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM app_links") == []
    with db.tenant_conn(a) as conn:
        assert len(db.query(conn, "SELECT id FROM app_links")) == 1
    assert len(joined(me)) == 1


def test_guesses_are_counted_and_then_refused(two_tenants):
    a, _ = two_tenants
    link = make(screen(a))
    guesser = browser("192.168.1.66")
    for _ in range(10):
        assert peek(guesser, "ABCD-EFGH").status_code == 400
    assert peek(guesser, link["code"]).status_code == 429  # even the right one, for a while
    assert take(guesser, link["code"]).status_code == 429
    assert peek(browser(), link["code"]).status_code == 200  # another computer is not held up


def test_another_site_cannot_use_a_link(two_tenants):
    a, _ = two_tenants
    link = make(screen(a))
    r = browser().post("/api/app/get/take", json={"code": link["code"], "got": "windows"},
                       headers={"Origin": "http://evil.example"})  # fmt: skip
    assert r.status_code == 403 and rows()[0]["used_at"] is None
    pc = browser()
    take(pc, link["code"])
    assert pc.get("/api/app/get/download", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert ties() == []


def test_only_a_person_makes_a_link_and_keeps_a_few(two_tenants):
    a, _ = two_tenants
    assert browser().post("/api/app/links").status_code == 401
    me = screen(a)
    links = [make(me) for _ in range(app_links.LINKS_LIVE + 1)]
    assert peek(browser(), links[0]["code"]).status_code == 400  # a new one ended the oldest
    assert all(me.get(f"/api/app/links/{x['id']}").json()["live"] for x in links[1:])
