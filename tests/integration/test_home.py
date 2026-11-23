"""Home read model: shape, ordering, stale surfacing, speed, tenant isolation."""

from __future__ import annotations

import time
from datetime import date, timedelta

import pytest

from backend import db, engine, tools, worker
from backend.config import settings

from .engine_support import client_for

TASKROW_KEYS = {
    "id", "ref", "kind", "title", "status", "stage", "project", "milestone_id",
    "latest_checkpoint", "created_at", "done_at", "tokens", "cost_micros", "waiting_on",
    "stale", "gate_policy",
}  # fmt: skip
PROPOSAL_KEYS = {
    "id", "kind", "verb", "title", "body", "category", "status", "project", "milestone", "task",
    "payload", "final_payload", "edited", "options", "leaning", "votes", "answer",
    "destination", "destinations", "waiting_on", "source_app", "source", "priors_used",
    "created_at", "decided_at", "decided_via", "reviewer_note", "reopened_at", "snoozed_until",
}  # fmt: skip


def test_home_shape_and_ordering(client):
    client.post("/api/projects", json={"name": "Reel", "goal": "Cut a reel"})
    client.post("/api/proposals", json={"kind": "risk", "title": "Late footage"})
    client.post("/api/proposals", json={"kind": "blocker", "title": "No drive space"})
    q = client.post(
        "/api/proposals",
        json={"kind": "question", "title": "A or B?", "options": [{"label": "A"}, {"label": "B"}]},
    )
    assert q.status_code == 201
    t = client.post(
        "/api/tasks", json={"title": "Queued one", "kind": "chore", "spec": {"instructions": "x"}}
    ).json()
    assert set(t) >= TASKROW_KEYS

    home = client.get("/api/home").json()
    assert set(home) == {"needs_you", "in_flight", "done_today", "decided_today", "later",
                         "results", "stats", "counts", "lens", "lenses", "apps"}  # fmt: skip
    assert home["apps"] == {}  # no desktop build on this server
    assert home["lens"] == "list" and home["lenses"] == ["list"]  # no days, no places
    kinds = [n["proposal"]["kind"] for n in home["needs_you"]]
    assert kinds[:2] == ["blocker", "question"] and set(kinds[2:]) == {"plan", "risk"}
    for n in home["needs_you"]:
        assert set(n["proposal"]) == PROPOSAL_KEYS
    assert [x["id"] for x in home["in_flight"]] == [t["id"]]
    assert set(home["in_flight"][0]) >= TASKROW_KEYS
    assert home["counts"] == {"needs_you": 4, "in_flight": 1, "done_today": 0, "later": 0}


def test_what_a_person_asked_for_comes_back_after_what_holds_work_up(client, two_tenants):
    a, other = two_tenants
    client.post("/api/proposals", json={"kind": "blocker", "title": "No drive space"})
    with db.tenant_conn(a) as conn:  # a result nobody asked for, waiting since before
        inbox = engine.default_inbox_project(conn)
        engine.insert_task(conn, project_id=inbox["id"], title="Tidy the notes", kind="build",
                           stage="run", spec={"instructions": "Tidy the notes"})  # fmt: skip
    worker.tick()
    # who asked is the signed-in person, never what the caller's spec says
    asked = client.post("/api/tasks", json={
        "title": "Email the client about the cut", "kind": "build",
        "spec": {"instructions": "Email the client about the cut", "asked_by": str(other.user_id)}}).json()  # fmt: skip
    worker.tick()

    needs = client.get("/api/home").json()["needs_you"]
    # a blocker holds work up, so it comes first (engine/order.py); then the result asked for
    assert needs[0]["proposal"]["kind"] == "blocker"
    first = needs[1]["proposal"]
    assert first["task"]["id"] == asked["id"] and first["verb"] == "Review"
    form = first["payload"]["form"]
    assert first["title"] == form["subject"] == "The cut"  # named by what it is
    assert form["body"].endswith("Thanks,\nAcme Owner")  # written as who asked, never as another
    assert [n["proposal"]["kind"] for n in needs[2:]] == ["change"]
    # once it is no longer new it waits with the rest, by age
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE proposals SET created_at = now() - interval '25 hours' WHERE id = %s",
                   (first["id"],))  # fmt: skip
    needs = client.get("/api/home").json()["needs_you"]
    assert needs[0]["proposal"]["kind"] == "blocker" and needs[1]["proposal"]["id"] == first["id"]


def test_stale_task_surfaces_in_needs_you(client, two_tenants):
    a, _ = two_tenants
    t = client.post(
        "/api/tasks", json={"title": "Silent", "kind": "build", "spec": {"instructions": "x"}}
    ).json()
    with db.tenant_conn(a) as conn:
        db.execute(
            conn,
            "UPDATE tasks SET status = 'running', created_at = now() - interval '2 hours',"
            " last_checkpoint_at = now() - make_interval(mins => %s) WHERE id = %s",
            (settings.stale_minutes + 25, t["id"]),
        )
    home = client.get("/api/home").json()
    [s] = [n for n in home["needs_you"] if n["type"] == "stale"]
    assert s["task"]["id"] == t["id"] and s["task"]["stale"] is True
    assert s["minutes_silent"] >= settings.stale_minutes + 25
    assert home["in_flight"] == []
    # a fresh checkpoint clears it (retry on a non-stale running task is refused)
    with db.tenant_conn(a) as conn:
        engine.add_checkpoint(conn, kind="note", summary="still going", task_id=t["id"])
    home = client.get("/api/home").json()
    assert not [n for n in home["needs_you"] if n["type"] == "stale"]
    assert home["in_flight"][0]["latest_checkpoint"]["summary"] == "still going"


def test_home_fast_with_many_tasks(client, two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        for i in range(120):
            t = engine.create_task(conn, project_id=inbox["id"], title=f"T{i}", kind="chore",
                                   spec={"deferred": i % 3 == 0})  # fmt: skip
            engine.add_checkpoint(conn, kind="note", summary=f"n{i}", task_id=t["id"])
            if i % 10 == 0:
                engine.create_proposal(conn, kind="risk", title=f"R{i}", task_id=t["id"],
                                       project_id=inbox["id"])  # fmt: skip
    client.get("/api/home")
    t0 = time.monotonic()
    home = client.get("/api/home").json()
    elapsed = time.monotonic() - t0
    assert home["counts"]["needs_you"] == 12
    assert (
        home["counts"]["in_flight"] == 120 - 40 - 12 + 4
    )  # deferred excluded; 4 risky ones deferred
    assert elapsed < 1.5, f"home took {elapsed:.2f}s"


def test_isolation_of_home_and_lists(client, two_tenants):
    _, b = two_tenants
    client.post("/api/projects", json={"name": "Mine", "goal": "x"})
    client.post("/api/tasks", json={"title": "Mine too", "kind": "chore"})
    cb = client_for(b)
    hb = cb.get("/api/home").json()
    assert hb["counts"] == {"needs_you": 0, "in_flight": 0, "done_today": 0, "later": 0}
    assert cb.get("/api/journal").json()["checkpoints"] == []
    assert [p["name"] for p in cb.get("/api/projects").json()["projects"]] == ["Inbox"]


def test_journal_people_and_dev_tick(client):
    t = client.post(
        "/api/tasks",
        json={"title": "Echo", "kind": "ops", "spec": {"tool": "_test", "args": {}},
              "gate_policy": {"review": False}},
    ).json()  # fmt: skip
    assert client.post("/api/dev/tick").json() == {"ran": 1}
    j = client.get(f"/api/journal?task_id={t['id']}&limit=10").json()["checkpoints"]
    assert j[0]["kind"] == "finished" and j[0]["task_ref"] == t["ref"]
    assert {"id", "kind", "summary", "data", "created_at"} <= set(j[0])
    people = client.get("/api/people").json()["people"]
    assert people and people[0]["kind"] == "human" and "name" in people[0]


def test_dev_tick_hidden_outside_dev(client, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    assert client.post("/api/dev/tick").status_code == 404
    monkeypatch.setattr(settings, "app_env", "test")
    assert worker.tick() == 0


def test_retry_abandons_a_stale_run(client, two_tenants):
    a, _ = two_tenants
    t = client.post(
        "/api/tasks", json={"title": "Hung", "kind": "build", "spec": {"instructions": "x"}}
    ).json()
    with db.tenant_conn(a) as conn:
        db.execute(
            conn,
            "INSERT INTO runs (tenant_id, task_id, status, started_at) VALUES (%s, %s,"
            " 'running', now() - interval '1 hour')",
            (conn.tenant_id, t["id"]),
        )
        db.execute(conn, "UPDATE tasks SET status = 'running' WHERE id = %s", (t["id"],))
    assert client.post(f"/api/tasks/{t['id']}/retry").status_code == 409  # not stale yet
    with db.tenant_conn(a) as conn:
        db.execute(
            conn,
            "UPDATE tasks SET last_checkpoint_at = now() - interval '1 hour' WHERE id = %s",
            (t["id"],),
        )
    r = client.post(f"/api/tasks/{t['id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    detail = client.get(f"/api/tasks/{t['id']}").json()
    # cancelled (not failed): if the silent worker ever finishes, its outcome is dropped
    assert detail["runs"][0]["status"] == "cancelled" and "abandoned" in detail["runs"][0]["error"]


def _log(session, tool):
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT * FROM tool_call_log WHERE tool = %s ORDER BY created_at",
                        (tool,))  # fmt: skip


def test_urgent_and_a_day_place_work_first(client, two_tenants):
    a, _ = two_tenants
    pid = client.post("/api/projects", json={"name": "Reel", "goal": "Cut a reel"}).json()
    pid = pid["project"]["id"]
    mk = lambda title: client.post("/api/tasks", json={  # noqa: E731
        "project_id": pid, "title": title, "kind": "chore", "deferred": False,
        "spec": {"instructions": title}}).json()  # fmt: skip
    old, ahead, late, urgent = mk("Old"), mk("Ahead"), mk("Late"), mk("Urgent")
    today = date.today()
    client.patch(f"/api/tasks/{ahead['id']}", json={"day": (today + timedelta(days=3)).isoformat()})
    client.patch(f"/api/tasks/{late['id']}", json={"day": (today - timedelta(days=2)).isoformat()})
    r = client.post(f"/api/tasks/{urgent['id']}/urgent", json={"urgent": True})
    assert r.status_code == 200 and r.json()["urgent"] is True

    # the person's urgency is an audited write, and only that one
    [row] = _log(a, "tasks.set_urgent")
    assert row["status"] == "ok" and row["input"] == {"task_id": urgent["id"], "urgent": True}
    assert row["user_id"] == a.user_id

    want = [urgent["id"], late["id"], ahead["id"], old["id"]]
    flight = client.get("/api/home").json()["in_flight"]
    assert [t["id"] for t in flight if t["id"] in want] == want
    detail = client.get(f"/api/projects/{pid}").json()
    assert [t["id"] for t in detail["in_flight"]] == want
    assert detail["in_flight"][0]["urgent"] is True and detail["in_flight"][1]["day"]

    # a blocker on the urgent task is placed by the task's urgency; others by the rule
    with db.tenant_conn(a) as conn:
        engine.create_proposal(conn, kind="blocker", title="No drive", project_id=pid)
        engine.create_proposal(conn, kind="risk", title="Late footage", project_id=pid,
                               task_id=urgent["id"])  # fmt: skip
    needs = client.get("/api/home").json()["needs_you"]
    assert [n["proposal"]["title"] for n in needs if n["type"] == "proposal"][:2] == [
        "Late footage", "No drive"]  # fmt: skip
    assert needs[0]["proposal"]["task"]["urgent"] is True
    project_needs = [p["title"] for p in client.get(f"/api/projects/{pid}").json()["needs_you"]]
    assert project_needs[:2] == ["Late footage", "No drive"]

    # taken back; a refused call is logged too
    client.post(f"/api/tasks/{urgent['id']}/urgent", json={"urgent": False})
    flight = client.get("/api/home").json()["in_flight"]
    assert [t["id"] for t in flight if t["id"] in want][0] == late["id"]
    with db.tenant_conn(a) as conn:
        with pytest.raises(tools.ToolValidationError):
            tools.call("tasks.set_urgent", {"task_id": urgent["id"]}, conn=conn, session=a)
    assert [x["status"] for x in _log(a, "tasks.set_urgent")][:2] == ["ok", "ok"]
    assert len(_log(a, "tasks.set_urgent")) == 3


def test_a_model_cannot_name_urgency():
    from backend.access_keys import PERSON_ONLY_PREFIXES
    from backend.planner_ai.agent import _INTERNAL_PREFIXES

    assert "tasks.set_urgent".startswith(_INTERNAL_PREFIXES)
    assert "tasks.set_urgent".startswith(PERSON_ONLY_PREFIXES)
