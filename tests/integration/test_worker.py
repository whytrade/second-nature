"""Worker: claim → gates → execute → checkpoints → review gate / question /
blocked / failed. Uses the ``_test`` echo tool (no ffmpeg, no network)."""

from __future__ import annotations

from pydantic import BaseModel

from backend import db, engine, tools, worker
from backend.engine import gates

from .engine_support import checkpoints, kinds, pending, task


class _SendIn(BaseModel):
    to: str = "someone"


class _SendOut(BaseModel):
    sent: bool


def _register_send_tool():
    try:
        tools.get("_eng_send")
    except tools.ToolNotFound:

        @tools.tool(name="_eng_send", description="test: pretend to send", effect="send")
        def _send(inp: _SendIn) -> _SendOut:
            return _SendOut(sent=True)


def _create(client, **kw) -> dict:
    body = {"title": "Echo it", "kind": "ops", **kw}
    r = client.post("/api/tasks", json=body)
    assert r.status_code == 201, r.text
    return r.json()


ECHO = {"tool": "_test", "args": {"echo": "hi", "checkpoint": True}}


def test_tool_task_end_to_end_with_review(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, spec=ECHO)
    assert t["status"] == "queued" and t["stage"] == "run" and t["ref"] == "INBOX-1"
    assert worker.tick() == 1
    assert worker.tick() == 0  # nothing left

    ks = kinds(a, t["id"])
    assert ks[ks.index("started") :] == ["started", "tool", "review_requested"]
    row = task(a, t["id"])
    assert row["status"] == "waiting" and row["stage"] == "review"
    [p] = pending(a, t["id"])
    assert p["kind"] == "change" and p["signature"] == "gate:review:ops"
    assert p["payload"]["output"] == {"behavior_observed": "ok", "echo": "hi"}

    home = client.get("/api/home").json()
    assert all(x["id"] != t["id"] for x in home["in_flight"])  # it waits on you, via its proposal
    item = next(n for n in home["needs_you"] if n["type"] == "proposal")
    assert item["proposal"]["verb"] == "Review" and item["proposal"]["task"]["ref"] == "INBOX-1"

    detail = client.get(f"/api/tasks/{t['id']}").json()
    assert detail["runs"][0]["status"] == "succeeded" and detail["runs"][0]["attempt"] == 1
    assert [c["kind"] for c in detail["journal"]][-1] == "review_requested"
    assert detail["task"]["latest_checkpoint"]["kind"] == "review_requested"

    out = client.post(f"/api/proposals/{p['id']}/resolve", json={"decision": "accept"}).json()
    assert out["effects"]["tasks"][0]["status"] == "done"
    home = client.get("/api/home").json()
    [d] = home["done_today"]
    assert d["task"]["id"] == t["id"] and d["auto"] is False
    assert d["summary"].startswith("Accepted") and home["counts"]["needs_you"] == 0


def test_review_policy_off_finishes_automatically(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, spec=ECHO, gate_policy={"review": False})
    worker.tick()
    row = task(a, t["id"])
    assert row["status"] == "done" and row["stage"] == "done" and row["done_at"]
    assert kinds(a, t["id"])[-1] == "finished" and pending(a, t["id"]) == []
    [d] = client.get("/api/home").json()["done_today"]
    assert d["auto"] is False and d["summary"] == "Echo it — behavior_observed ok, echo hi"


def test_failure_raises_blocker_and_retry_requeues(client, two_tenants):
    a, _ = two_tenants
    spec = {"tool": "_test", "args": {"behavior": "raise", "raise_message": "disk full"}}
    t = _create(client, spec=spec)
    worker.tick()
    row = task(a, t["id"])
    assert row["status"] == "waiting" and row["waiting_on"] == "Acme Owner"
    assert "failed" in kinds(a, t["id"])
    [b] = pending(a, t["id"])
    assert b["kind"] == "blocker" and b["waiting_on"] == "Acme Owner"
    # plain words on the card; the error itself stays in the payload and the run
    assert b["title"].endswith(": a step stopped with an error") and "Error" not in b["title"]
    assert "disk full" in b["payload"]["error"]
    with db.tenant_conn(a) as conn:
        run = db.query_one(conn, "SELECT * FROM runs WHERE task_id = %s", (t["id"],))
    assert run["status"] == "failed" and "disk full" in run["error"]

    home = client.get("/api/home").json()
    assert home["needs_you"][0]["proposal"]["kind"] == "blocker"

    r = client.post(f"/api/tasks/{t['id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert pending(a, t["id"]) == []  # the old blocker is superseded
    assert client.post(f"/api/tasks/{t['id']}/retry").status_code == 409
    worker.tick()  # fails again → attempt 2, new blocker
    detail = client.get(f"/api/tasks/{t['id']}").json()
    assert [r["attempt"] for r in detail["runs"]] == [1, 2]
    assert len(pending(a, t["id"])) == 1

    # accepting the blocker is the other retry path
    [b2] = pending(a, t["id"])
    client.post(f"/api/proposals/{b2['id']}/resolve", json={"decision": "accept"})
    assert task(a, t["id"])["status"] == "queued"


def test_question_round_trip(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, kind="build", title="Pick codec",
                spec={"instructions": "Pick a codec: h264 or vp9?"})  # fmt: skip
    worker.tick()
    row = task(a, t["id"])
    assert row["status"] == "waiting"
    [q] = pending(a, t["id"])
    assert q["kind"] == "question" and [o["label"] for o in q["options"]] == ["h264", "vp9"]
    assert "question" in kinds(a, t["id"])
    home = client.get("/api/home").json()
    assert home["needs_you"][0]["proposal"]["verb"] == "Answer"

    client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "answer", "answer": "B"})
    row = task(a, t["id"])
    assert row["status"] == "queued" and row["spec"]["answers"][0]["label"] == "vp9"
    worker.tick()
    [review] = pending(a, t["id"])
    assert review["kind"] == "change" and "vp9" in review["body"]
    row = task(a, t["id"])
    assert row["tokens_in"] > 0 and row["tokens_out"] > 0
    detail = client.get(f"/api/tasks/{t['id']}").json()
    assert all(r["tokens"] > 0 for r in detail["runs"]) and detail["task"]["tokens"] > 0
    assert "spend" in kinds(a, t["id"])
    assert [r["status"] for r in detail["runs"]] == ["blocked", "succeeded"]


def test_research_task_raises_insight_review(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, kind="research", title="Delivery specs",
                spec={"instructions": "Summarise delivery specs for social video."})  # fmt: skip
    worker.tick()
    [p] = pending(a, t["id"])
    assert p["kind"] == "insight" and p["signature"] == "gate:review:research"
    out = client.post(f"/api/proposals/{p['id']}/resolve", json={"decision": "accept"}).json()
    assert out["effects"]["artifact_id"]
    assert task(a, t["id"])["status"] == "done"


def test_review_reject_sends_back_with_feedback(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, spec=ECHO)
    worker.tick()
    [p] = pending(a, t["id"])
    client.post(f"/api/proposals/{p['id']}/resolve", json={"decision": "reject", "note": "louder"})
    row = task(a, t["id"])
    assert row["status"] == "queued" and row["spec"]["answers"][-1]["feedback"] == "louder"


def test_deferred_and_cancelled_are_not_picked_up(client):
    _create(client, spec={**ECHO, "deferred": True})
    t = _create(client, spec=ECHO)
    assert client.post(f"/api/tasks/{t['id']}/cancel").json()["status"] == "cancelled"
    assert worker.tick() == 0


def test_send_effect_tool_always_needs_run_gate(client, two_tenants):
    _register_send_tool()
    a, _ = two_tenants
    t = _create(client, spec={"tool": "_eng_send", "args": {"to": "client"}},
                gate_policy={"run": False, "review": False})  # fmt: skip
    worker.tick()
    [g] = pending(a, t["id"])
    assert g["kind"] == "change" and g["signature"] == "gate:run:ops"
    assert task(a, t["id"])["stage"] == "run" and "started" not in kinds(a, t["id"])
    view = client.get(f"/api/proposals/{g['id']}").json()
    assert view["verb"] == "Accept"
    client.post(
        f"/api/proposals/{g['id']}/resolve",
        json={"decision": "accept", "final_payload": {"tool": "_eng_send", "args": {"to": "Ana"}}},
    )
    row = task(a, t["id"])
    assert row["spec"]["gates_passed"] == ["run"] and row["spec"]["args"] == {"to": "Ana"}
    worker.tick()
    assert task(a, t["id"])["status"] == "done"


def test_missing_tool_blocks_waiting_on_owner(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, spec={"tool": "media.nonexistent", "args": {}})
    worker.tick()
    ks = kinds(a, t["id"])
    assert "blocked" in ks
    with db.tenant_conn(a) as conn:
        cp = db.query_one(
            conn, "SELECT * FROM checkpoints WHERE task_id = %s AND kind = 'blocked'", (t["id"],)
        )
    assert cp["summary"].startswith("Waiting on Acme Owner")
    [b] = pending(a, t["id"])
    assert b["kind"] == "blocker" and b["category"] == "setup"


def test_system_created_task_passes_plan_gate(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        t = engine.create_task(conn, project_id=inbox["id"], title="Agent idea", kind="chore",
                               spec=ECHO)  # fmt: skip
    worker.tick()
    [p] = pending(a, t["id"])
    assert p["kind"] == "plan" and p["signature"] == "gate:plan:chore"
    assert p["payload"]["task"]["title"] == "Agent idea"
    from backend.engine import proposals  # noqa: PLC0415

    with db.tenant_conn(a) as conn:
        proposals.resolve_proposal(conn, a, p["id"], "accept")
    row = task(a, t["id"])
    assert row["status"] == "queued" and row["stage"] == "run"
    worker.tick()
    assert task(a, t["id"])["stage"] == "review"


def test_needs_human_is_truthy_gate(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        t = engine.create_task(conn, project_id=inbox["id"], title="x", kind="ops")
        assert gates.needs_human(conn, t, "plan")
        assert not gates.needs_human(conn, t, "run")
        assert gates.needs_human(conn, t, "review")
        assert not gates.needs_human(conn, t, "approve")


def test_approve_gate_after_review(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, spec=ECHO, gate_policy={"approve": True})
    worker.tick()
    [review] = pending(a, t["id"])
    out = client.post(f"/api/proposals/{review['id']}/resolve", json={"decision": "accept"})
    assert out.json()["effects"]["tasks"][0]["status"] == "waiting"
    [approve] = pending(a, t["id"])
    assert approve["signature"] == "gate:approve:ops" and task(a, t["id"])["stage"] == "approve"
    client.post(f"/api/proposals/{approve['id']}/resolve", json={"decision": "accept"})
    assert task(a, t["id"])["status"] == "done"


def test_crash_before_run_parks_task_behind_blocker(client, two_tenants, monkeypatch):
    a, _ = two_tenants
    t = _create(client, spec=ECHO)

    def boom(*args, **kwargs):
        raise RuntimeError("gate lookup exploded")

    monkeypatch.setattr(gates, "needs_human", boom)
    assert worker.tick() == 1
    assert worker.tick() == 0  # not retried every tick
    row = task(a, t["id"])
    assert row["status"] == "waiting"
    [b] = pending(a, t["id"])
    assert b["kind"] == "blocker" and b["title"] == "Echo it: could not start"  # plain words
    assert "gate lookup exploded" in b["payload"]["error"]


# --- steps a planner (a model) wrote: never a dead end ------------------------------------


def _planned(session, proj, title, spec, description=""):
    with db.tenant_conn(session) as conn:
        return engine.insert_task(conn, project_id=proj["id"], title=title, kind="chore",
                                  description=description, spec=spec, stage="run", source="plan")  # fmt: skip


def _project(session, name):
    from backend.engine.projects import create_project  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        return create_project(conn, name=name)


def test_a_planned_step_naming_its_project_by_name_runs_with_its_id(two_tenants):
    a, b = two_tenants
    proj = _project(a, "Draft weekly update for Client B")
    _project(b, "Client B")  # another workspace's project is never found
    t = _planned(a, proj, "Read Client B's weekly notes",
                 {"tool": "notes.list", "args": {"project_id": "Client B", "limit": 4}})  # fmt: skip
    worker.tick()
    [p] = pending(a, t["id"])
    assert p["kind"] == "change" and "Error" not in p["title"]
    with db.tenant_conn(a) as conn:
        log = db.query_one(conn, "SELECT input, status FROM tool_call_log WHERE tool = 'notes.list'")
    assert log["status"] == "ok" and log["input"]["project_id"] == str(proj["id"])
    assert any(c["summary"].startswith("Read Client B: Draft weekly update for Client B")
               for c in checkpoints(a, t["id"]))  # fmt: skip


def test_a_planned_step_with_a_gap_to_fill_is_written_from_the_files_instead(two_tenants):
    a, _ = two_tenants
    proj = _project(a, "Clients")
    t = _planned(a, proj, "Compose the weekly update draft",
                 {"tool": "notes.create", "args": {"title": "Client B update",
                                                   "body": "[Draft content to be inserted here based on notes]"}},
                 description="Write the update from this week's notes")  # fmt: skip
    worker.tick()
    [p] = pending(a, t["id"])
    assert p["kind"] == "change" and "[Draft content" not in p["body"] and p["body"]
    row = task(a, t["id"])
    assert "tool" not in row["spec"] and row["spec"]["was_tool"] == "notes.create"
    assert "Compose the weekly update draft" in row["spec"]["instructions"]
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT 1 FROM tool_call_log WHERE tool = 'notes.create'") == []
    assert any(c["summary"].startswith("Done from your files instead") for c in checkpoints(a, t["id"]))
    # sent back, it runs again with the person's words: no "Start … again?" first
    with db.tenant_conn(a) as conn:
        from backend.engine.proposals import resolve_proposal  # noqa: PLC0415

        resolve_proposal(conn, a, p["id"], "reject", note="Shorter")
    assert task(a, t["id"])["stage"] == "run"


def test_a_planned_step_given_what_it_cannot_use_is_done_from_the_files(two_tenants):
    a, _ = two_tenants
    proj = _project(a, "Clients")
    t = _planned(a, proj, "Save the update", {"tool": "notes.create", "args": {"title": ""}})
    worker.tick()
    [p] = pending(a, t["id"])
    assert p["kind"] == "change"  # a result to review, not an error card
    assert task(a, t["id"])["spec"]["was_tool"] == "notes.create"


def test_a_step_a_person_wrote_with_bad_args_says_so_in_plain_words(client, two_tenants):
    a, _ = two_tenants
    t = _create(client, spec={"tool": "notes.create", "args": {"title": ""}})
    worker.tick()
    [b] = pending(a, t["id"])
    assert b["kind"] == "blocker" and b["title"] == "Echo it: a step was given something it cannot use"
    assert "ToolValidationError" not in b["title"] + b["body"]
