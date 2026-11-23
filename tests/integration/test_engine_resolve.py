"""Resolve: one transaction per decision, effects per proposal kind."""

from __future__ import annotations

import pytest

from backend import db, tools

from .engine_support import client_for, make_prior, task


def _project(client, name="Studio Reel", goal="Cut a showreel") -> tuple[str, dict]:
    r = client.post("/api/projects", json={"name": name, "goal": goal})
    assert r.status_code == 201, r.text
    return r.json()["project"]["id"], r.json()["proposal"]


def _accept_plan(client, proposal, **extra):
    r = client.post(
        f"/api/proposals/{proposal['id']}/resolve", json={"decision": "accept", **extra}
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_plan_accept_with_edits_spawns_tasks(client, two_tenants):
    a, _ = two_tenants
    pid, plan = _project(client)
    edited = {
        "milestones": [
            {"name": "Only milestone", "tasks": [
                {"title": "Renamed research", "kind": "research",
                 "spec": {"instructions": "look"}},
                {"title": "A chore", "kind": "chore", "spec": {"instructions": "tidy"}},
            ]}
        ]
    }  # fmt: skip
    out = _accept_plan(client, plan, final_payload=edited)
    p = out["proposal"]
    assert p["status"] == "accepted" and p["final_payload"] == edited and p["decided_at"]
    ts = out["effects"]["tasks"]
    assert [t["title"] for t in ts] == ["Renamed research", "A chore"]
    assert all(t["status"] == "queued" and t["stage"] == "run" for t in ts)
    assert all(t["gate_policy"]["plan"] is False and t["gate_policy"]["review"] is True for t in ts)
    assert ts[0]["ref"].endswith("-1") and ts[1]["ref"].endswith("-2")
    row = task(a, ts[0]["id"])
    assert row["source"] == "plan" and str(row["origin_proposal_id"]) == plan["id"]

    detail = client.get(f"/api/projects/{pid}").json()
    assert [m["name"] for m in detail["milestones"]] == ["Only milestone"]
    assert detail["milestones"][0]["progress"] == {"done": 0, "total": 2}
    assert detail["to_decide"] == []
    # audited: apply_plan went through the tool layer, linked to the proposal
    with db.tenant_conn(a) as conn:
        log = db.query_one(
            conn, "SELECT * FROM tool_call_log WHERE tool = 'tasks.apply_plan' AND status = 'ok'"
        )
        cp = db.query_one(
            conn, "SELECT * FROM checkpoints WHERE kind = 'accepted' AND project_id = %s", (pid,)
        )
    assert str(log["proposal_id"]) == plan["id"]
    assert cp["summary"].startswith("Accepted") and cp["data"]["proposal_id"] == plan["id"]


def test_plan_reject_and_double_resolve(client):
    pid, plan = _project(client)
    r = client.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "reject"})
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "rejected"
    assert client.get(f"/api/projects/{pid}").json()["milestones"] == []
    again = client.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "accept"})
    assert again.status_code == 409
    bad = client.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "maybe"})
    assert bad.status_code == 422


def _scope(client, pid, title, **kw):
    r = client.post(
        "/api/proposals", json={"kind": "scope", "title": title, "project_id": pid, **kw}
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_scope_destinations(client):
    pid, plan = _project(client)
    _accept_plan(client, plan)
    other, _ = _project(client, name="Other Thing", goal="x")
    detail = client.get(f"/api/projects/{pid}").json()
    first_ms = detail["milestones"][0]

    s = _scope(client, pid, "Add a bumper")
    values = [d["value"] for d in s["destinations"]]
    assert values[:3] == ["this_milestone", "later", "not_doing"]
    assert f"project:{other}" in values and s["verb"] == "Accept"
    assert first_ms["name"] in s["destinations"][0]["label"]

    def accept(prop, dest):
        r = client.post(
            f"/api/proposals/{prop['id']}/resolve",
            json={"decision": "accept", "destination": dest},
        )
        assert r.status_code == 200, r.text
        return r.json()

    out = accept(s, "this_milestone")
    t = out["effects"]["tasks"][0]
    assert t["milestone_id"] == first_ms["id"] and t["title"] == "Add a bumper"
    assert out["proposal"]["destination"] == "this_milestone"

    out = accept(_scope(client, pid, "Localise"), "later")
    t = out["effects"]["tasks"][0]
    assert t["milestone_id"] is None and t["deferred"] is True and t["status"] == "queued"

    out = accept(_scope(client, pid, "Commentary cut"), "not_doing")
    assert out["proposal"]["status"] == "rejected" and "tasks" not in out["effects"]

    out = accept(_scope(client, pid, "Hero loop"), f"project:{other}")
    assert out["effects"]["tasks"][0]["project"]["id"] == other

    # route first, then accept without a destination
    s5 = _scope(client, pid, "Routed")
    r = client.post(f"/api/proposals/{s5['id']}/route", json={"destination": "later"})
    assert r.status_code == 200 and r.json()["destination"] == "later"
    out = accept(s5, None)
    assert out["effects"]["tasks"][0]["deferred"] is True
    assert (
        client.post(f"/api/proposals/{s5['id']}/route", json={"destination": "later"}).status_code
        == 409
    )
    bad = _scope(client, pid, "Bad route")
    assert (
        client.post(
            f"/api/proposals/{bad['id']}/route", json={"destination": "nowhere"}
        ).status_code
        == 422
    )


def test_insight_risk_and_human_raised(client, two_tenants):
    a, _ = two_tenants
    pid, _ = _project(client)
    r = client.post(
        "/api/proposals",
        json={"kind": "insight", "title": "Clients want docs", "body": "Two of three said so.",
              "project_id": pid, "payload": {"quote": "Show the documentary work first."}},
    )  # fmt: skip
    ins = r.json()
    out = client.post(f"/api/proposals/{ins['id']}/resolve", json={"decision": "accept"}).json()
    art = out["effects"]["artifact_id"]
    with db.tenant_conn(a) as conn:
        row = db.query_one(conn, "SELECT * FROM artifacts WHERE id = %s", (art,))
    assert row["kind"] == "finding" and str(row["project_id"]) == pid
    assert "documentary" in row["content"]
    detail = client.get(f"/api/projects/{pid}").json()
    assert [i["id"] for i in detail["insights"]] == [ins["id"]]

    risk = client.post(
        "/api/proposals", json={"kind": "risk", "title": "Licence gap", "project_id": pid}
    ).json()
    out = client.post(f"/api/proposals/{risk['id']}/resolve", json={"decision": "accept"}).json()
    assert out["proposal"]["status"] == "accepted" and out["effects"] == {}
    assert client.get(f"/api/projects/{pid}").json()["risks"][0]["status"] == "accepted"

    # humans may not raise plan/fact/change proposals
    assert client.post("/api/proposals", json={"kind": "plan", "title": "x"}).status_code == 422


def _inbox_task(client, **kw) -> dict:
    r = client.post("/api/tasks", json={"title": "Do a thing", "kind": "build", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_blocker_accept_requeues_and_reject_cancels(client, two_tenants):
    a, _ = two_tenants
    t = _inbox_task(client, spec={"deferred": True})
    b = client.post(
        "/api/proposals",
        json={"kind": "blocker", "title": "Waiting for footage", "task_id": t["id"],
              "waiting_on": "Theo"},
    ).json()  # fmt: skip
    assert b["task"]["id"] == t["id"] and b["waiting_on"] == "Theo"
    assert task(a, t["id"])["status"] == "waiting"
    out = client.post(
        f"/api/proposals/{b['id']}/resolve", json={"decision": "accept", "note": "arrived"}
    ).json()
    assert out["effects"]["tasks"][0]["status"] == "queued"
    assert task(a, t["id"])["spec"]["answers"][0]["note"] == "arrived"

    t2 = _inbox_task(client, spec={"deferred": True})
    b2 = client.post(
        "/api/proposals", json={"kind": "blocker", "title": "Nope", "task_id": t2["id"]}
    ).json()
    client.post(f"/api/proposals/{b2['id']}/resolve", json={"decision": "reject"})
    assert task(a, t2["id"])["status"] == "cancelled"


def test_question_answer_votes_and_options(client, two_tenants):
    a, _ = two_tenants
    t = _inbox_task(client, spec={"deferred": True})
    q = client.post(
        "/api/proposals",
        json={"kind": "question", "title": "Burn captions in?", "task_id": t["id"],
              "options": [{"label": "Burn in"}, {"label": "Sidecar"}], "leaning": "A"},
    ).json()  # fmt: skip
    assert q["verb"] == "Answer" and [o["key"] for o in q["options"]] == ["A", "B"]
    v = client.post(f"/api/proposals/{q['id']}/vote", json={"option": "A"}).json()
    v = client.post(f"/api/proposals/{q['id']}/vote", json={"option": "B"}).json()
    assert len(v["votes"]) == 1 and v["votes"][0]["option"] == "B" and v["votes"][0]["name"]
    assert client.post(f"/api/proposals/{q['id']}/vote", json={"option": "Z"}).status_code == 422
    o = client.post(
        f"/api/proposals/{q['id']}/options", json={"label": "Both", "detail": "two files"}
    ).json()
    assert o["options"][-1]["key"] == "C" and o["options"][-1]["added_by"]

    out = client.post(
        f"/api/proposals/{q['id']}/resolve", json={"decision": "answer", "answer": "C"}
    ).json()
    assert out["proposal"]["status"] == "answered" and out["proposal"]["answer"] == "C"
    row = task(a, t["id"])
    assert row["status"] == "queued"
    assert row["spec"]["answers"][-1] == {
        "proposal_id": q["id"], "question": "Burn captions in?", "answer": "C",
        "label": "Both", "dismissed": False,
    }  # fmt: skip
    with db.tenant_conn(a) as conn:
        cp = db.query_one(
            conn, "SELECT summary FROM checkpoints WHERE task_id = %s AND kind = 'accepted'",
            (t["id"],),
        )  # fmt: skip
    assert cp["summary"] == "Answered: Burn captions in? → Both"


def test_question_without_answer_uses_leaning_or_fails(client):
    q = client.post(
        "/api/proposals",
        json={"kind": "question", "title": "Which?", "options": [{"label": "x"}, {"label": "y"}]},
    ).json()
    assert (
        client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "answer"}).status_code
        == 422
    )
    q2 = client.post(
        "/api/proposals",
        json={"kind": "question", "title": "Which?", "options": [{"label": "x"}, {"label": "y"}],
              "leaning": "B"},
    ).json()  # fmt: skip
    out = client.post(f"/api/proposals/{q2['id']}/resolve", json={"decision": "accept"}).json()
    assert out["proposal"]["answer"] == "B"


def _fact(a, *, value=720):
    from backend import engine  # noqa: PLC0415

    fid = make_prior(a, facet="media", field="transcode.height", value=value, confirmed=False,
                     label="Transcode height")  # fmt: skip
    with db.tenant_conn(a) as conn:
        p = engine.create_proposal(
            conn, kind="fact", title="Learned: transcode at 720p — Confirm?",
            payload={"field_id": fid, "facet": "media", "field": "transcode.height",
                     "label": "Transcode height", "value": value, "support": 5, "total": 5,
                     "scope_kind": "org", "scope_ref": ""},
            source_app="priors_ai",
        )  # fmt: skip
    return fid, str(p["id"])


def _need_priors_tools():
    tools.load_all()
    try:
        tools.get("priors.confirm")
        tools.get("priors.forget")
    except tools.ToolNotFound:
        pytest.skip("priors.confirm/forget not registered yet")


def test_fact_accept_confirms_and_reject_forgets(client, two_tenants):
    _need_priors_tools()
    a, _ = two_tenants
    fid, pid = _fact(a)
    out = client.post(
        f"/api/proposals/{pid}/resolve",
        json={"decision": "accept", "final_payload": {"value": 1080}},
    )
    assert out.status_code == 200, out.text
    with db.tenant_conn(a) as conn:
        row = db.query_one(conn, "SELECT * FROM facet_fields WHERE id = %s", (fid,))
        log = db.query_one(
            conn, "SELECT * FROM tool_call_log WHERE tool = 'priors.confirm' AND status = 'ok'"
        )
    assert row["confirmed_value"] == 1080 and row["trust"] in ("confirmed", "contested")
    assert str(log["proposal_id"]) == pid

    with db.tenant_conn(a) as conn:
        db.execute(conn, "DELETE FROM facet_fields")
    fid2, pid2 = _fact(a)
    assert (
        client.post(f"/api/proposals/{pid2}/resolve", json={"decision": "reject"}).status_code
        == 200
    )
    with db.tenant_conn(a) as conn:
        row = db.query_one(conn, "SELECT * FROM facet_fields WHERE id = %s", (fid2,))
    assert row is None or row["forgotten_at"] is not None


def test_proposals_are_tenant_isolated(client, two_tenants):
    _, b = two_tenants
    _, plan = _project(client)
    cb = client_for(b)
    assert cb.get(f"/api/proposals/{plan['id']}").status_code == 404
    assert (
        cb.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "accept"}).status_code
        == 404
    )
    assert cb.get("/api/proposals").json()["proposals"] == []
    assert client.get(f"/api/proposals/{plan['id']}").status_code == 200
    assert cb.get("/api/home").json()["counts"]["needs_you"] == 0
