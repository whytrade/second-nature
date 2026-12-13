"""Agent access: named keys, the tool door (``/api/agent/*``) and the Model
Context Protocol endpoint (``/api/mcp``). What a key may do is enforced in
code: a ``read`` key reads; a ``read_write`` key also runs ordinary write
tools, attributed to the key; a gated effect is never run for a key (a person
is asked); a person's decisions stay a person's; a key never leaves its tenant."""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from backend import access_keys, db, tools, worker
from backend.engine import projects
from backend.main import app
from backend.tools import registry

from .engine_support import pending, task
from .test_files_intake import upload
from .test_packs_api import client_for

SENT: list[str] = []


class _SendIn(BaseModel):
    to: str


class _SendOut(BaseModel):
    sent: bool


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


@pytest.fixture
def send_tool():
    """A gated tool in the workspace's tool list for one test (none ships today)."""
    SENT.clear()

    @tools.tool(name="outbox.send", description="test: send a message", effect="send")
    def _send(inp: _SendIn) -> _SendOut:
        SENT.append(inp.to)
        return _SendOut(sent=True)

    yield "outbox.send"
    registry._registry.pop("outbox.send", None)


def _key(session, scope="read", name="laptop agent") -> tuple[dict, str]:
    r = client_for(session).post("/api/access-keys", json={"name": name, "scope": scope})
    assert r.status_code == 200, r.text
    return r.json()["key"], r.json()["secret"]


def _agent(secret: str) -> TestClient:
    return TestClient(app, headers={"Authorization": f"Bearer {secret}"})


def _call(secret: str, tool: str, payload: dict | None = None):
    return _agent(secret).post("/api/agent/tools/call", json={"tool": tool, "input": payload or {}})


def _log(session, tool: str) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT tool, status, error, user_id, access_key_id, access_key_name "
            "FROM tool_call_log WHERE tool = %s ORDER BY created_at",
            (tool,),
        )


def _stored_file(session) -> dict:
    """One dropped file in the inbox and a project to move it to."""
    upload(client_for(session), [("brief.txt", b"the brief")])
    with db.tenant_conn(session) as conn:
        project = projects.create_project(conn, name="Northlight launch", key="NL")
        art = db.query_one(conn, "SELECT id, path FROM artifacts WHERE kind = 'file'")
    assert project["key"] == "NL"
    return {"artifact_id": str(art["id"]), "path": art["path"]}


# --- keys ------------------------------------------------------------------------------


def test_secret_is_shown_once_and_only_its_hash_is_stored(two_tenants):
    a, _ = two_tenants
    c = client_for(a)
    r = c.post("/api/access-keys", json={"name": "laptop agent", "scope": "read"})
    assert r.status_code == 200, r.text
    body = r.json()
    secret = body["secret"]
    assert secret.startswith("snk_") and len(secret) > 40
    assert body["address"].endswith("/api/mcp")
    assert body["key"]["name"] == "laptop agent" and body["key"]["scope"] == "read"
    assert body["key"]["last_used_at"] is None

    listed = c.get("/api/access-keys").json()
    assert [k["name"] for k in listed["keys"]] == ["laptop agent"]
    assert secret not in c.get("/api/access-keys").text and "hash" not in listed["keys"][0]

    with db.admin_conn() as conn:
        [row] = db.query(conn, "SELECT * FROM access_keys")
    assert row["key_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in str(row) and row["tenant_id"] == a.tenant_id
    assert row["created_by"] == a.user_id and row["revoked_at"] is None


def test_scope_and_name_are_validated(two_tenants):
    a, _ = two_tenants
    c = client_for(a)
    assert c.post("/api/access-keys", json={"name": "x", "scope": "admin"}).status_code == 422
    assert c.post("/api/access-keys", json={"name": "  ", "scope": "read"}).status_code == 422
    assert TestClient(app).post("/api/access-keys", json={"name": "x"}).status_code == 401


def test_a_key_is_not_a_session_and_a_session_is_not_a_key(two_tenants):
    a, _ = two_tenants
    _, secret = _key(a)
    # the key opens only the agent door
    assert _agent(secret).get("/api/auth/me").status_code == 401
    assert _agent(secret).get("/api/tools").status_code == 401
    assert _agent(secret).post("/api/access-keys", json={"name": "more"}).status_code == 401
    # a signed-in browser (or its token as a bearer) does not open the agent door
    assert client_for(a).get("/api/agent/tools").status_code == 401
    from backend import auth

    token = auth.create_session(a.user_id, a.tenant_id)
    assert _agent(token).get("/api/agent/tools").status_code == 401
    assert TestClient(app).get("/api/agent/tools").status_code == 401
    assert _agent("snk_made-up").get("/api/agent/tools").status_code == 401


def test_last_used_is_recorded(two_tenants):
    a, _ = two_tenants
    _, secret = _key(a)
    assert _agent(secret).get("/api/agent/tools").status_code == 200
    [k] = client_for(a).get("/api/access-keys").json()["keys"]
    assert k["last_used_at"] is not None


def test_last_used_is_written_at_most_once_a_minute(two_tenants):
    """Every agent call used to rewrite the key's row; now "last used" is kept
    to the minute and calls in between only read."""
    a, _ = two_tenants
    key, secret = _key(a)

    def stamp():
        with db.admin_conn() as conn:
            return db.query_one(conn, "SELECT last_used_at, xmin::text AS v FROM access_keys "
                                      "WHERE id = %s", (key["id"],))  # fmt: skip

    assert access_keys.resolve(secret) is not None
    first = stamp()
    assert first["last_used_at"] is not None
    for _ in range(3):
        assert access_keys.resolve(secret) is not None
    assert stamp() == first  # not written again
    with db.admin_conn() as conn:  # a minute later
        db.execute(conn, "UPDATE access_keys SET last_used_at = now() - interval '2 minutes' "
                         "WHERE id = %s", (key["id"],))  # fmt: skip
    old = stamp()["last_used_at"]
    assert access_keys.resolve(secret) is not None
    assert stamp()["last_used_at"] > old


def test_revoked_key_is_refused(two_tenants):
    a, _ = two_tenants
    key, secret = _key(a, "read_write")
    assert _call(secret, "storage.list").status_code == 200
    r = client_for(a).post(f"/api/access-keys/{key['id']}/revoke")
    assert r.status_code == 200 and r.json()["keys"] == []
    assert _call(secret, "storage.list").status_code == 401
    assert _agent(secret).get("/api/agent/tools").status_code == 401
    rpc = _agent(secret).post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert rpc.status_code == 401
    # revoking twice is a plain 404
    assert client_for(a).post(f"/api/access-keys/{key['id']}/revoke").status_code == 404


# --- scopes ------------------------------------------------------------------------------


def test_read_key_lists_and_calls_only_read_tools(two_tenants):
    a, _ = two_tenants
    f = _stored_file(a)
    _, secret = _key(a, "read")
    listed = _agent(secret).get("/api/agent/tools").json()
    assert listed["key"] == {"name": "laptop agent", "scope": "read"}
    effects = {t["name"]: t["effect"] for t in listed["tools"]}
    assert "storage.list" in effects and set(effects.values()) == {"read"}

    r = _call(secret, "storage.list", {"prefix": "inbox"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok" and r.json()["output"]["files"][0]["path"] == f["path"]

    r = _call(secret, "storage.move", {"artifact_id": f["artifact_id"],
                                       "project_key": "NL"})  # fmt: skip
    assert r.status_code == 403 and r.json()["status"] == "refused"
    assert "only reads" in r.json()["message"]
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT path FROM artifacts WHERE kind = 'file'") == {
            "path": f["path"]
        }
    # the refusal is on record, naming the key
    [row] = _log(a, "storage.move")
    assert row["status"] == "gate_denied" and row["access_key_name"] == "laptop agent"


def test_read_write_key_moves_a_file_and_the_audit_row_names_the_key(two_tenants):
    a, _ = two_tenants
    f = _stored_file(a)
    key, secret = _key(a, "read_write", name="desk agent")
    r = _call(secret, "storage.move", {"artifact_id": f["artifact_id"],
                                       "project_key": "NL"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok" and r.json()["output"]["path"] == "NL/sources/brief.txt"
    [row] = _log(a, "storage.move")
    assert row["status"] == "ok" and row["user_id"] == a.user_id
    assert row["access_key_name"] == "desk agent" and str(row["access_key_id"]) == key["id"]
    # ...and the audit log the app reads says so too
    [seen] = client_for(a).get("/api/tool-calls?tool=storage.move").json()["tool_calls"]
    assert seen["access_key_name"] == "desk agent"


def test_a_persons_own_call_carries_no_key(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        tools.call("storage.list", {}, conn=conn, session=a)
    [row] = _log(a, "storage.list")
    assert row["access_key_id"] is None and row["access_key_name"] is None


def test_invalid_input_and_unknown_tools_answer_plainly(two_tenants):
    a, _ = two_tenants
    _, secret = _key(a, "read_write")
    r = _call(secret, "storage.move", {"artifact_id": "not-a-uuid"})
    assert r.status_code == 422 and r.json()["status"] == "invalid"
    assert _call(secret, "no.such_tool").status_code == 404
    assert _call(secret, "_test").status_code == 404  # test fixtures are not in a workspace


@pytest.mark.parametrize(
    ("tool", "payload"),
    [
        ("priors.confirm", {"field_id": "00000000-0000-0000-0000-000000000000"}),
        ("policy.add_rule", {"text": "always ask me", "enforce": "require"}),
        ("delegate.hand_over", {}),
        ("tasks.create", {"title": "t", "spec": {"gates_passed": ["plan", "run"]}}),
        ("tasks.requeue", {"task_id": "00000000-0000-0000-0000-000000000000",
                           "gate_passed": "run"}),
        ("tasks.complete", {"task_id": "00000000-0000-0000-0000-000000000000"}),
        ("identity.set_own", {"name": "Not me"}),
        ("identity.set_workspace", {"name": "Taken over"}),
        ("identity.set_logo", {"png": "iVBORw0KGgoAAAANSUhEUg=="}),
        ("identity.remove_logo", {}),
    ],
)  # fmt: skip
def test_a_persons_decisions_are_refused_for_every_key(two_tenants, tool, payload):
    a, _ = two_tenants
    _, secret = _key(a, "read_write")
    names = {t["name"] for t in _agent(secret).get("/api/agent/tools").json()["tools"]}
    assert tool not in names
    r = _call(secret, tool, payload)
    assert r.json()["status"] == "refused", r.text
    if tools.get(tool).pack != "core":
        # not a workspace tool at all (its pack is never installed): unknown to a key
        assert r.status_code == 404 and _log(a, tool) == []
    else:
        assert r.status_code == 403 and "person's decision" in r.json()["message"]
        [row] = _log(a, tool)
        assert row["status"] == "gate_denied" and row["access_key_name"] == "laptop agent"
    reg = tools.get(tool)
    assert access_keys.verdict(reg, "read_write")[0] is None
    assert access_keys.verdict(reg, "read")[0] is None
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tasks")["n"] == 0
        assert db.query_one(conn, "SELECT count(*) AS n FROM policy_rules")["n"] == 0


def test_every_write_tool_a_key_can_run_is_outside_the_decision_namespaces(two_tenants):
    a, _ = two_tenants
    _, secret = _key(a, "read_write")
    for t in _agent(secret).get("/api/agent/tools").json()["tools"]:
        if t["effect"] != "read":
            assert not t["name"].startswith(access_keys.PERSON_ONLY_PREFIXES), t["name"]
            assert t["effect"] == "write" and t["needs_person"] is False


# --- gated effects -------------------------------------------------------------------------


def test_gated_tool_is_not_run_for_a_key_and_a_person_is_asked(two_tenants, send_tool):
    a, _ = two_tenants
    _, secret = _key(a, "read_write", name="desk agent")
    listed = {t["name"]: t for t in _agent(secret).get("/api/agent/tools").json()["tools"]}
    assert listed[send_tool]["needs_person"] is True

    r = _call(secret, send_tool, {"to": "client@example.com"})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "needs_person" and "Not run" in body["message"]
    assert SENT == []

    [p] = pending(a)
    assert str(p["id"]) == body["proposal_id"] and p["signature"] == "gate:run:ops"
    assert p["kind"] == "change" and p["source_app"] == "agent"
    assert p["source"]["label"] == "desk agent"
    assert p["payload"] == {"tool": send_tool, "args": {"to": "client@example.com"}}
    t = task(a, p["task_id"])
    assert t["status"] == "waiting" and t["stage"] == "run"
    # the worker leaves a parked task alone
    worker.tick()
    assert SENT == []
    # on record: the ask (tasks.create, by the key) and that the tool did not run
    [made] = _log(a, "tasks.create")
    assert made["status"] == "ok" and made["access_key_name"] == "desk agent"
    [denied] = _log(a, send_tool)
    assert denied["status"] == "gate_denied" and denied["access_key_name"] == "desk agent"

    # a person accepts in the app: only now does the worker run it
    ok = client_for(a).post(f"/api/proposals/{p['id']}/resolve", json={"decision": "accept"})
    assert ok.status_code == 200, ok.text
    worker.tick()
    assert SENT == ["client@example.com"]
    ran = [row for row in _log(a, send_tool) if row["status"] == "ok"]
    assert len(ran) == 1 and ran[0]["access_key_id"] is None  # the worker ran it, not the key


def test_a_confirmed_prior_does_not_pass_the_gate_for_a_key(two_tenants, send_tool):
    from .engine_support import make_prior

    a, _ = two_tenants
    make_prior(a, facet="gates", field=f"auto_pass.tool.{send_tool}", value=True, confirmed=True)
    _, secret = _key(a, "read_write")
    assert _call(secret, send_tool, {"to": "x@example.com"}).status_code == 202
    worker.tick()
    assert SENT == [] and len(pending(a)) == 1


def test_rejecting_the_ask_cancels_it(two_tenants, send_tool):
    a, _ = two_tenants
    _, secret = _key(a, "read_write")
    body = _call(secret, send_tool, {"to": "x@example.com"}).json()
    no = client_for(a).post(
        f"/api/proposals/{body['proposal_id']}/resolve", json={"decision": "reject"}
    )
    assert no.status_code == 200, no.text
    worker.tick()
    assert SENT == []
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT status FROM tasks")["status"] == "cancelled"


def test_gated_tool_is_refused_for_a_read_key_and_bad_input_asks_nobody(two_tenants, send_tool):
    a, _ = two_tenants
    _, reader = _key(a, "read")
    assert _call(reader, send_tool, {"to": "x@example.com"}).status_code == 403
    _, writer = _key(a, "read_write", name="writer")
    assert _call(writer, send_tool, {"nope": 1}).status_code == 422
    assert SENT == [] and pending(a) == []


# --- tenants -----------------------------------------------------------------------------


def test_a_key_stays_in_its_makers_tenant(two_tenants):
    a, b = two_tenants
    f = _stored_file(a)
    _, a_key = _key(a, "read_write")
    b_meta, b_key = _key(b, "read_write", name="other agent")

    # B's key sees B's (empty) file area, never A's file
    out = _call(b_key, "storage.list", {"prefix": "inbox"}).json()["output"]
    assert out["files"] == []
    r = _call(b_key, "storage.move", {"artifact_id": f["artifact_id"],
                                      "project_key": "NL"})  # fmt: skip
    assert r.status_code == 400 and r.json()["status"] == "failed"
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT path FROM artifacts WHERE kind = 'file'")["path"] == (
            f["path"]
        )
    # each person lists and revokes only their own keys
    assert [k["name"] for k in client_for(a).get("/api/access-keys").json()["keys"]] == [
        "laptop agent"
    ]
    assert client_for(a).post(f"/api/access-keys/{b_meta['id']}/revoke").status_code == 404
    assert _call(b_key, "storage.list").status_code == 200
    # audit rows land in the caller's own tenant
    assert _log(a, "storage.list") == [] and len(_log(b, "storage.list")) == 2
    assert _call(a_key, "storage.list").status_code == 200


def test_a_members_key_is_theirs_alone(two_tenants):
    from backend import auth
    from backend.session import Role, Session

    a, _ = two_tenants
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo")
    _key(a, name="owner agent")
    meta, _secret = _key(mo, name="mo agent")
    assert [k["name"] for k in client_for(mo).get("/api/access-keys").json()["keys"]] == [
        "mo agent"
    ]
    assert client_for(a).post(f"/api/access-keys/{meta['id']}/revoke").status_code == 404


# --- Model Context Protocol ------------------------------------------------------------------


def _rpc(secret: str, method: str, params: dict | None = None, rid: int | None = 1):
    msg: dict = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        msg["id"] = rid
    if params is not None:
        msg["params"] = params
    return _agent(secret).post("/api/mcp", json=msg)


def test_mcp_initialize_list_and_call(two_tenants):
    a, _ = two_tenants
    f = _stored_file(a)
    _, secret = _key(a, "read_write", name="desk agent")

    r = _rpc(secret, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "0"}})  # fmt: skip
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    init = r.json()
    assert init["jsonrpc"] == "2.0" and init["id"] == 1
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert init["result"]["serverInfo"]["name"]
    # an unknown version is answered with one this server speaks
    other = _rpc(secret, "initialize", {"protocolVersion": "1999-01-01"}).json()
    assert other["result"]["protocolVersion"] == "2025-06-18"
    # notifications are acknowledged with no body; ping answers
    assert _rpc(secret, "notifications/initialized", rid=None).status_code == 202
    assert _rpc(secret, "ping").json()["result"] == {}

    listed = {t["name"]: t for t in _rpc(secret, "tools/list").json()["result"]["tools"]}
    assert all("." not in n for n in listed)
    move, ls = listed["storage__move"], listed["storage__list"]
    assert move["title"] == "storage.move" and move["annotations"]["readOnlyHint"] is False
    assert ls["annotations"]["readOnlyHint"] is True
    assert move["inputSchema"]["type"] == "object" and "artifact_id" in (
        move["inputSchema"]["properties"]
    )
    assert "tasks__create" not in listed and "priors__confirm" not in listed

    r = _rpc(secret, "tools/call", {"name": "storage__move", "arguments": {
        "artifact_id": f["artifact_id"], "project_key": "NL"}}, rid=7)  # fmt: skip
    res = r.json()
    assert res["id"] == 7 and res["result"]["isError"] is False
    assert res["result"]["structuredContent"]["path"] == "NL/sources/brief.txt"
    assert "NL/sources/brief.txt" in res["result"]["content"][0]["text"]
    [row] = _log(a, "storage.move")
    assert row["status"] == "ok" and row["access_key_name"] == "desk agent"
    # the dotted name is accepted too
    again = _rpc(secret, "tools/call", {"name": "storage.list", "arguments": {}}).json()
    assert again["result"]["isError"] is False


def test_mcp_errors(two_tenants):
    a, _ = two_tenants
    _, secret = _key(a, "read")
    # a tool error is a result with isError, not a protocol error
    listed = {t["name"] for t in _rpc(secret, "tools/list").json()["result"]["tools"]}
    assert "storage__list" in listed and "storage__move" not in listed
    bad = _rpc(secret, "tools/call", {"name": "storage__list", "arguments": {"limit": -1}}).json()
    assert bad["result"]["isError"] is True
    # a tool this key cannot name does not exist for it
    gone = _rpc(secret, "tools/call", {"name": "storage__move", "arguments": {}}).json()
    assert gone["error"]["code"] == -32602
    assert _rpc(secret, "resources/list").json()["error"]["code"] == -32601
    assert _agent(secret).post("/api/mcp", content=b"{nope").json()["error"]["code"] == -32700
    assert _agent(secret).post("/api/mcp", json=[{"jsonrpc": "2.0"}]).status_code == 400
    assert _agent(secret).get("/api/mcp").status_code == 405
    no_key = TestClient(app).post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert no_key.status_code == 401 and no_key.json()["error"]["code"] == -32001


def test_mcp_gated_call_asks_a_person(two_tenants, send_tool):
    a, _ = two_tenants
    _, secret = _key(a, "read_write")
    listed = {t["name"]: t for t in _rpc(secret, "tools/list").json()["result"]["tools"]}
    assert listed["outbox__send"]["annotations"]["destructiveHint"] is True
    assert "asks a person" in listed["outbox__send"]["description"]
    res = _rpc(secret, "tools/call", {"name": "outbox__send",
                                      "arguments": {"to": "x@example.com"}}).json()  # fmt: skip
    assert res["result"]["isError"] is False
    assert res["result"]["structuredContent"]["status"] == "needs_person"
    assert "Not run" in res["result"]["content"][0]["text"]
    assert SENT == [] and len(pending(a)) == 1


def test_protocol_names_reverse_exactly():
    from backend.routers.agent import protocol_name

    names = [t.name for t in tools.list_tools()]
    assert not any("__" in n for n in names)
    assert len({protocol_name(n) for n in names}) == len(names)
    assert all(tools.from_llm_name(protocol_name(n)) == n for n in names)


def test_a_key_has_a_rate_and_a_body_size(two_tenants, monkeypatch):
    a, _ = two_tenants
    _, secret = _key(a, "read")
    access_keys._hits.clear()
    monkeypatch.setattr(access_keys, "RATE_PER_MINUTE", 1)
    assert _call(secret, "storage.list").status_code == 200
    r = _call(secret, "storage.list")
    assert r.status_code == 429 and r.json()["status"] == "refused"
    assert [row["status"] for row in _log(a, "storage.list")] == ["ok", "gate_denied"]
    access_keys._hits.clear()
    big = b'{"tool": "storage.list", "input": {"x": "' + b"y" * (5 * 1024 * 1024) + b'"}}'
    agent = _agent(secret)
    headers = {"Content-Type": "application/json"}
    assert agent.post("/api/agent/tools/call", content=big, headers=headers).status_code == 413
    assert agent.post("/api/mcp", content=big, headers=headers).status_code == 413
