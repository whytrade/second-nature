"""Who you are and which workspace: your own name and colour, the workspace's.

Through the audited ``identity.*`` tools (a ``tool_call_log`` row each), from
``PUT /settings/me`` (anyone, always their own) and ``PUT /settings/workspace``
(owner only). A tenant never reads or changes another's; a member never changes
the workspace's; a run or a key never changes either."""

from __future__ import annotations

import pytest

from backend import auth, db, tools
from backend.session import Role, Session

from .engine_support import client_for


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


def _log(session, tool: str) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT status, input, user_id FROM tool_call_log WHERE tool = %s ORDER BY created_at",
            (tool,),
        )


def _member(owner: Session, name: str = "Mo Member") -> Session:
    with db.admin_conn() as conn:
        u = auth.add_member(conn, owner.tenant_id, name=name, email="mo@acme.test")
    return Session(tenant_id=owner.tenant_id, user_id=u["id"], role=Role.MEMBER, name=name)


def test_you_change_your_own_name_and_colour(two_tenants):
    a, b = two_tenants
    me = client_for(a)
    r = me.put("/api/settings/me", json={"color": "coral"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["color"] == "coral" and r.json()["tenant"]["color"] is None
    r = me.put("/api/settings/me", json={"name": "  Ada   Lovelace "})
    assert r.json()["user"]["name"] == "Ada Lovelace" and r.json()["user"]["color"] == "coral"
    assert me.get("/api/auth/me").json()["user"] == r.json()["user"]
    # your row on the team follows your name, and carries your colour
    people = me.get("/api/people").json()["people"]
    mine = [p for p in people if p["user_id"] == str(a.user_id)]
    assert [(p["name"], p["color"]) for p in mine] == [("Ada Lovelace", "coral")]
    assert [row["status"] for row in _log(a, "identity.set_own")] == ["ok", "ok"]
    assert _log(a, "identity.set_own")[0]["user_id"] == a.user_id
    # the other workspace is untouched, and sees nothing of it
    theirs = client_for(b).get("/api/auth/me").json()
    assert theirs["user"]["color"] is None and theirs["user"]["name"] == "Globex Owner"
    assert _log(b, "identity.set_own") == []


def test_a_colour_is_one_of_the_swatches_and_a_name_is_never_empty(two_tenants):
    a, _ = two_tenants
    me = client_for(a)
    assert me.put("/api/settings/me", json={"color": "pink"}).status_code == 422
    assert me.put("/api/settings/me", json={"name": "   "}).status_code == 422
    assert me.put("/api/settings/workspace", json={"color": "#ff0000"}).status_code == 422
    assert {row["status"] for row in _log(a, "identity.set_own")} == {"validation_error"}
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT color, name FROM users WHERE id = %s", (a.user_id,)) == {
            "color": None, "name": "Acme Owner"}  # fmt: skip
    # the column refuses anything else too, whoever writes it
    with pytest.raises(Exception, match="color_check"), db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE users SET color = 'pink' WHERE id = %s", (a.user_id,))


def test_the_owner_changes_the_workspace(two_tenants):
    a, b = two_tenants
    r = client_for(a).put("/api/settings/workspace", json={"name": "Acme Studio", "color": "teal"})
    assert r.status_code == 200, r.text
    assert r.json()["tenant"]["name"] == "Acme Studio" and r.json()["tenant"]["color"] == "teal"
    [row] = _log(a, "identity.set_workspace")
    assert row["status"] == "ok" and row["input"] == {"name": "Acme Studio", "color": "teal"}
    with db.admin_conn() as conn:
        other = db.query_one(conn, "SELECT name, color FROM tenants WHERE id = %s", (b.tenant_id,))
    assert other == {"name": "Globex", "color": None}


def test_a_member_changes_their_own_but_never_the_workspace(two_tenants):
    a, _ = two_tenants
    mo = _member(a)
    c = client_for(mo)
    r = c.put("/api/settings/workspace", json={"name": "Mine now", "color": "amber"})
    assert r.status_code == 403
    # the tool itself refuses too, whatever door it is called from
    with pytest.raises(tools.GateDenied), db.tenant_conn(mo) as conn:
        tools.call("identity.set_workspace", {"name": "Mine now"}, conn=conn, session=mo)
    assert [row["status"] for row in _log(a, "identity.set_workspace")] == ["gate_denied"]
    with db.tenant_conn(a) as conn:
        t = db.query_one(conn, "SELECT name, color FROM tenants WHERE id = %s", (a.tenant_id,))
    assert t == {"name": "Acme", "color": None}
    # their own: yes, and only theirs
    r = c.put("/api/settings/me", json={"color": "green", "name": "Mo"})
    assert r.status_code == 200 and r.json()["user"]["color"] == "green"
    assert r.json()["user"]["role"] == "member"
    with db.tenant_conn(a) as conn:
        owner = db.query_one(conn, "SELECT name, color FROM users WHERE id = %s", (a.user_id,))
    assert owner == {"name": "Acme Owner", "color": None}


def test_one_tenant_cannot_read_or_change_anothers(two_tenants):
    a, b = two_tenants
    client_for(b).put("/api/settings/me", json={"color": "violet"})
    client_for(b).put("/api/settings/workspace", json={"color": "violet"})
    with db.tenant_conn(a) as conn:
        # RLS: B's person and workspace are not there to read…
        assert db.query_one(conn, "SELECT color FROM users WHERE id = %s", (b.user_id,)) is None
        assert db.query_one(conn, "SELECT color FROM tenants WHERE id = %s", (b.tenant_id,)) is None
        assert all(p["color"] is None for p in db.query(conn, "SELECT u.color FROM users u"))
        # …nor to change
        db.execute(conn, "UPDATE users SET color = 'amber' WHERE id = %s", (b.user_id,))
        db.execute(conn, "UPDATE tenants SET name = 'Gotcha' WHERE id = %s", (b.tenant_id,))
    # a session claiming B's person inside A's tenant changes nobody (tenant comes from the session)
    stray = Session(tenant_id=a.tenant_id, user_id=b.user_id, role=Role.OWNER)
    with pytest.raises(tools.GateDenied), db.tenant_conn(stray) as conn:
        tools.call("identity.set_own", {"color": "amber"}, conn=conn, session=stray)
    with db.admin_conn() as conn:
        assert (
            db.query_one(conn, "SELECT color FROM users WHERE id = %s", (b.user_id,))["color"]
            == "violet"
        )
        assert db.query_one(conn, "SELECT name, color FROM tenants WHERE id = %s", (b.tenant_id,)) == {
            "name": "Globex", "color": "violet"}  # fmt: skip
    assert client_for(a).get("/api/auth/me").json()["tenant"]["color"] is None


def test_background_work_never_changes_who_anyone_is(two_tenants):
    a, _ = two_tenants
    system = Session.system(a.tenant_id)  # the worker, the compiler
    for name in ("identity.set_workspace", "identity.set_own"):
        with pytest.raises(tools.GateDenied), db.tenant_conn(system) as conn:
            tools.call(name, {"name": "Renamed behind"}, conn=conn, session=system)
        assert [row["status"] for row in _log(a, name)] == ["gate_denied"]
    with db.tenant_conn(a) as conn:
        assert (
            db.query_one(conn, "SELECT name FROM tenants WHERE id = %s", (a.tenant_id,))["name"]
            == "Acme"
        )
