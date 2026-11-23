"""A model failure never aborts project creation or channel intake, and spend
survives a failed run (review findings 12 + 13)."""

from __future__ import annotations

import pytest

from backend import db, llm, planner_ai, tools, worker  # noqa: F401 — registers fakes first
from backend.llm import LLMError

from .engine_support import pending, task


@pytest.fixture
def planner_down(monkeypatch):
    def down(req):
        raise LLMError("connection refused by the endpoint")

    monkeypatch.setitem(llm._fake_handlers, "planner_ai", down)
    return monkeypatch


def test_project_created_with_blocker_when_planner_fails(client, two_tenants, planner_down):
    a, _ = two_tenants
    r = client.post("/api/projects", json={"name": "Spring Launch", "goal": "ship it"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["project"]["name"] == "Spring Launch"
    prop = body["proposal"]
    assert prop["kind"] == "blocker"
    assert prop["title"].startswith("Planner could not reach the model: connection refused")
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM projects WHERE NOT is_inbox")["n"] == 1
        row = db.query_one(conn, "SELECT waiting_on FROM proposals WHERE id = %s", (prop["id"],))
    assert row["waiting_on"]
    # Model back: accepting the blocker asks the planner again.
    planner_down.undo()
    out = client.post(f"/api/proposals/{prop['id']}/resolve", json={"decision": "accept"})
    assert out.status_code == 200, out.text
    plans = [p for p in pending(a) if p["kind"] == "plan"]
    assert len(plans) == 1


def test_channel_project_request_survives_planner_failure(client, two_tenants, planner_down):
    a, _ = two_tenants
    r = client.post("/api/channels/web/inbound", json={"text": "project: Spring launch — ship"})
    assert r.status_code == 200, r.text
    assert r.json()["proposal"]["kind"] == "blocker"
    with db.tenant_conn(a) as conn:
        msg = db.query_one(conn, "SELECT text, proposal_id FROM channel_messages")
        names = [x["name"] for x in db.query(conn, "SELECT name FROM projects")]
    assert msg["text"].startswith("project: Spring launch") and msg["proposal_id"]
    assert "Spring launch" in names


def test_programming_errors_still_surface(client, two_tenants, monkeypatch):
    def bug(req):
        raise ZeroDivisionError("a bug, not the model")

    monkeypatch.setitem(llm._fake_handlers, "planner_ai", bug)
    with pytest.raises(ZeroDivisionError):
        client.post("/api/projects", json={"name": "X", "goal": "y"})
    with db.tenant_conn(two_tenants[0]) as conn:  # nothing half-created
        assert db.query_one(conn, "SELECT count(*) AS n FROM projects WHERE NOT is_inbox")["n"] == 0


def test_spend_survives_a_failed_run(make_tenant, monkeypatch):
    s = make_tenant("Acme")
    tools.load_all()
    with db.tenant_conn(s) as conn:
        tid = tools.call(
            "tasks.create", {"title": "Write", "kind": "chore", "spec": {"instructions": "x"}},
            conn=conn, session=s,
        ).task_id  # fmt: skip
    from backend import runner_ai

    def spend_then_fail(conn, session, t, run, ctx=None):
        p = llm.get_llm("runner_ai", conn)
        llm.record_usage(conn, "runner_ai", p.complete("sys", "hello there"), run_id=run["id"])
        raise RuntimeError("tool exploded after the model answered")

    monkeypatch.setattr(runner_ai, "run", spend_then_fail)
    worker.tick(1)
    with db.tenant_conn(s) as conn:
        calls = db.query(conn, "SELECT tokens_in, run_id FROM llm_calls")
        run = db.query_one(conn, "SELECT id, status, tokens_in FROM runs WHERE task_id = %s", (tid,))
    assert len(calls) == 1 and calls[0]["run_id"] == run["id"]
    assert run["status"] == "failed" and run["tokens_in"] == calls[0]["tokens_in"] > 0
    assert task(s, tid)["tokens_in"] == run["tokens_in"]
