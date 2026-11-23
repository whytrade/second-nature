"""An outside agent reports its work here (``work.*``) and is given work
(``tasks.for_agent``). Every call goes through the key door
(``access_keys.call`` → ``tools.call``) and is audited with the key's name; a
result waits for a person like a built-in run's; a send-back's words reach
the agent through the reads; the worker leaves a held task alone; a key
decides nothing and never leaves its workspace."""

from __future__ import annotations

from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from backend import access_keys, db, tools, worker
from backend.engine import delegate, outside, projects, proposals, views
from backend.main import app

from .engine_support import client_for, pending


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()
    access_keys._hits.clear()


def _key(session, scope="read_write", name="terminal agent"):
    _, secret = access_keys.create(session, name=name, scope=scope)
    ks, key = access_keys.resolve(secret)
    return ks, key, secret


def _call(ks, key, tool: str, payload: dict | None = None) -> dict:
    out = access_keys.call(ks, key, tool, payload or {})
    assert out["status"] == "ok", out
    return out["output"]


def _log(session, tool: str) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT tool, status, error, access_key_name FROM tool_call_log WHERE tool = %s"
            " ORDER BY created_at",
            (tool,),
        )


def _project(session, name="Website", key="WEB") -> dict:
    with db.tenant_conn(session) as conn:
        return projects.create_project(conn, name=name, key=key)


def _task(session, project_id, title="Fix the sign-up form") -> dict:
    r = client_for(session).post("/api/tasks", json={"project_id": str(project_id), "title": title})
    assert r.status_code == 201, r.text
    return r.json()


def _row(session, task_id) -> dict:
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT * FROM tasks WHERE id = %s", (task_id,))


def _resolve(session, proposal_id, decision, note=None) -> dict:
    with db.tenant_conn(session) as conn:
        return proposals.resolve_proposal(conn, session, proposal_id, decision, note=note)


# --- reading ---------------------------------------------------------------------------


def test_reads_list_projects_and_tasks_and_are_audited_with_the_key(two_tenants):
    a, _ = two_tenants
    p = _project(a)
    t = _task(a, p["id"])
    ks, key, _ = _key(a, scope="read")

    listed = _call(ks, key, "work.projects")["projects"]
    web = next(x for x in listed if x["project"] == "WEB")
    assert web["name"] == "Website" and web["in_flight"] == 1 and web["for_you"] == 0

    flying = _call(ks, key, "work.tasks", {"state": "in_flight", "project": "web"})["tasks"]
    assert [x["task"] for x in flying] == [t["ref"]]
    assert flying[0]["state"] == "queued" and flying[0]["by"] is None
    assert _call(ks, key, "work.tasks")["tasks"] == []  # nothing is for this key

    one = _call(ks, key, "work.task", {"task": t["ref"]})
    assert one["title"] == "Fix the sign-up form" and one["project"] == "WEB"
    assert one["journal"] and one["results"] == []

    for tool in ("work.projects", "work.tasks", "work.task"):
        rows = _log(a, tool)
        assert rows and all(r["status"] == "ok" and r["access_key_name"] == "terminal agent"
                            for r in rows)  # fmt: skip


def test_a_read_key_cannot_report(two_tenants):
    a, _ = two_tenants
    _project(a)
    ks, key, _ = _key(a, scope="read")
    with pytest.raises(access_keys.Refused, match="only reads"):
        access_keys.call(ks, key, "work.start", {"project": "WEB", "title": "x"})
    [row] = _log(a, "work.start")
    assert row["status"] == "gate_denied" and row["access_key_name"] == "terminal agent"
    with db.tenant_conn(a) as conn:
        assert (
            db.query_one(conn, "SELECT count(*) AS n FROM tasks WHERE source = 'agent'")["n"] == 0
        )


def test_reports_are_refused_for_anyone_but_a_key(two_tenants):
    a, _ = two_tenants
    _project(a)
    with db.tenant_conn(a) as conn, pytest.raises(tools.GateDenied):
        tools.call("work.start", {"project": "WEB", "title": "x"}, conn=conn, session=a)
    [row] = _log(a, "work.start")
    assert row["status"] == "gate_denied" and row["access_key_name"] is None


# --- reporting -------------------------------------------------------------------------


def test_start_note_finish_lands_for_review_and_accepting_finishes_it(two_tenants):
    a, _ = two_tenants
    _project(a)
    ks, key, _ = _key(a)

    started = _call(ks, key, "work.start", {"project": "WEB", "title": "Add\x1b[31m a‮ <<<retry>>> button",
                                            "description": "On the checkout page"})  # fmt: skip
    ref = started["task"]
    assert started["state"] == "working" and started["run"] == 1
    t = _row(a, started["id"])
    assert t["title"] == "Add a ‹‹‹retry››› button"  # one clean line, no fence markers
    assert t["status"] == "running" and t["source"] == "agent"
    assert t["spec"]["agent"] == {"key_id": str(key.id), "name": "terminal agent"}

    with db.tenant_conn(a) as conn:
        home = views.home(conn)
    [flying] = [x for x in home["in_flight"] if x["ref"] == ref]
    assert flying["agent"]["name"] == "terminal agent" and not flying["stale"]

    _call(ks, key, "work.note", {"task": ref, "text": "Wrote the handler;\nnow the tests"})
    with db.tenant_conn(a) as conn:
        home = views.home(conn)
    [flying] = [x for x in home["in_flight"] if x["ref"] == ref]
    assert flying["latest_checkpoint"]["summary"] == "Wrote the handler; now the tests"

    saved = _call(ks, key, "files.save", {"name": "notes.md", "content": "what I did"})
    done = _call(ks, key, "work.finish", {
        "task": ref, "summary": "Added the button and its handler.",
        "changed": ["web/src/Checkout.tsx", "backend/routers/checkout.py"],
        "files": [saved["artifact_id"]],
    })  # fmt: skip
    assert done["state"] == "waiting_on_person"
    [p] = pending(a, started["id"])
    assert str(p["id"]) == done["result"]
    assert p["signature"] == "gate:review:build" and p["kind"] == "change"
    assert p["source_app"] == "agent" and p["source"]["label"] == "terminal agent"
    assert "Changed:\n- web/src/Checkout.tsx" in p["body"]
    t = _row(a, started["id"])
    assert t["status"] == "waiting" and t["stage"] == "review"

    with db.tenant_conn(a) as conn:
        home = views.home(conn)
        assert delegate.eligibility(conn, p) == "an outside agent's work is always yours to review"
    assert any(n["type"] == "proposal" and n["proposal"]["id"] == str(p["id"])
               for n in home["needs_you"])  # fmt: skip
    # its file is part of the result: not on the results shelf until accepted
    assert saved["artifact_id"] not in {r["id"] for r in home["results"]}

    _resolve(a, p["id"], "accept")
    t = _row(a, started["id"])
    assert t["status"] == "done"
    with db.tenant_conn(a) as conn:
        home = views.home(conn)
        decided = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s", (p["id"],))
    assert decided["decided_by_user_id"] == a.user_id and decided["decided_via"] == "human"
    assert saved["artifact_id"] in {r["id"] for r in home["results"]}
    assert any(d["task"]["id"] == started["id"] for d in home["done_today"])

    for tool in ("work.start", "work.note", "work.finish"):
        rows = _log(a, tool)
        assert [(r["status"], r["access_key_name"]) for r in rows] == [("ok", "terminal agent")]
    # the key's own file, then the accepted result saved by the person's decision
    assert [r["access_key_name"] for r in _log(a, "files.save")] == ["terminal agent", None]


def test_a_send_backs_words_reach_the_agent_and_it_picks_the_work_up_again(two_tenants):
    a, _ = two_tenants
    _project(a)
    ks, key, _ = _key(a)
    ref = _call(ks, key, "work.start", {"project": "WEB", "title": "Speed up the build"})["task"]
    _call(ks, key, "work.finish", {"task": ref, "summary": "Cached the dependencies."})
    [p] = pending(a)
    _resolve(a, p["id"], "reject", note="Measure it before and after")

    [mine] = _call(ks, key, "work.tasks", {"state": "for_you"})["tasks"]
    assert mine["task"] == ref and mine["state"] == "for_you"
    assert (
        mine["result_state"] == "sent_back" and mine["sent_back"] == "Measure it before and after"
    )
    detail = _call(ks, key, "work.task", {"task": ref})
    assert "Sent back: Measure it before and after" in detail["said"]
    assert detail["results"][-1]["words"] == "Measure it before and after"

    again = _call(ks, key, "work.start", {"task": ref})
    assert again["run"] == 2 and "Sent back: Measure it before and after" in again["said"]
    _call(ks, key, "work.finish", {"task": ref, "summary": "Cached; 41 s before, 12 s after."})
    [p2] = pending(a)
    assert p2["id"] != p["id"] and p2["body"].startswith("Cached; 41 s")


def test_finishing_needs_a_live_run_and_files_the_key_saved_itself(two_tenants):
    a, _ = two_tenants
    _project(a)
    ks, key, _ = _key(a)
    with db.tenant_conn(a) as conn:
        theirs = db.query_one(
            conn,
            "INSERT INTO artifacts (tenant_id, kind, title, content) VALUES (%s, 'note', 'mine', 'x')"
            " RETURNING id",
            (a.tenant_id,),
        )
    ref = _call(ks, key, "work.start", {"project": "WEB", "title": "Tidy"})["task"]
    with pytest.raises(tools.GateDenied, match="not files you saved"):
        access_keys.call(ks, key, "work.finish", {"task": ref, "summary": "s",
                                                  "files": [str(theirs["id"])]})  # fmt: skip
    _call(ks, key, "work.finish", {"task": ref, "summary": "s"})
    with pytest.raises(tools.ToolError, match="waiting on"):
        access_keys.call(ks, key, "work.note", {"task": ref, "text": "more"})
    with pytest.raises(tools.ToolError, match="waiting on"):
        access_keys.call(ks, key, "work.finish", {"task": ref, "summary": "again"})


# --- work a person gives -------------------------------------------------------------


def test_a_person_gives_a_task_to_a_key_and_the_worker_leaves_it_alone(two_tenants):
    a, _ = two_tenants
    p = _project(a)
    t = _task(a, p["id"], "Upgrade the date library")
    ks, key, _ = _key(a)
    other_ks, other, _ = _key(a, name="second agent")

    r = client_for(a).post(f"/api/tasks/{t['id']}/agent", json={"key_id": str(key.id)})
    assert r.status_code == 200, r.text
    assert r.json()["agent"] == {"id": str(key.id), "name": "terminal agent"}
    [given] = _log(a, "tasks.for_agent")
    assert given["status"] == "ok" and given["access_key_name"] is None

    assert worker.tick() == 0
    row = _row(a, t["id"])
    assert row["status"] == "queued"
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM runs WHERE task_id = %s",
                            (t["id"],))["n"] == 0  # fmt: skip

    [mine] = _call(ks, key, "work.tasks")["tasks"]
    assert mine["task"] == t["ref"] and mine["state"] == "for_you"
    assert _call(other_ks, other, "work.tasks")["tasks"] == []
    with pytest.raises(tools.GateDenied, match="not for you"):
        access_keys.call(other_ks, other, "work.start", {"task": t["ref"]})

    started = _call(ks, key, "work.start", {"task": t["ref"]})
    assert started["state"] == "working"
    with db.tenant_conn(a) as conn:
        run = db.query_one(conn, "SELECT * FROM runs WHERE task_id = %s", (t["id"],))
    assert run["status"] == "running" and run["claimed_by"] == f"key:{key.id}"
    assert worker.tick() == 0  # running elsewhere: not this worker's

    # sent back: queued again, still the key's, still not the worker's
    _call(ks, key, "work.finish", {"task": t["ref"], "summary": "Upgraded."})
    [pr] = pending(a, t["id"])
    _resolve(a, pr["id"], "reject", note="Pin the minor version")
    assert _row(a, t["id"])["status"] == "queued"
    assert worker.tick() == 0 and _row(a, t["id"])["status"] == "queued"

    # taken back: the worker does it
    r = client_for(a).post(f"/api/tasks/{t['id']}/agent", json={"key_id": None})
    assert r.status_code == 200, r.text
    assert r.json()["agent"] is None and "agent" not in _row(a, t["id"])["spec"]
    assert worker.tick() == 1


def test_a_task_can_only_go_to_your_own_read_write_key(two_tenants):
    a, b = two_tenants
    p = _project(a)
    t = _task(a, p["id"])
    _, read_key, _ = _key(a, scope="read", name="reader")
    _, b_key, _ = _key(b)
    c = client_for(a)
    assert (
        c.post(f"/api/tasks/{t['id']}/agent", json={"key_id": str(read_key.id)}).status_code == 404
    )
    assert c.post(f"/api/tasks/{t['id']}/agent", json={"key_id": str(b_key.id)}).status_code == 404
    assert "agent" not in _row(a, t["id"])["spec"]
    # a spec handed in never holds a task for anyone
    r = c.post("/api/tasks", json={"title": "sneaky", "spec": {"agent": {"key_id": str(b_key.id),
                                                                         "name": "x"}}})  # fmt: skip
    assert r.status_code == 201 and r.json()["agent"] is None


# --- what a key may not do -----------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "payload"),
    [
        ("tasks.for_agent", {"task_id": "00000000-0000-0000-0000-000000000000"}),
        ("tasks.complete", {"task_id": "00000000-0000-0000-0000-000000000000"}),
        ("tasks.requeue", {"task_id": "00000000-0000-0000-0000-000000000000", "gate_passed": "run"}),
    ],
)  # fmt: skip
def test_a_key_cannot_decide(two_tenants, tool, payload):
    a, _ = two_tenants
    ks, key, _ = _key(a)
    with pytest.raises(access_keys.Refused, match="person's decision"):
        access_keys.call(ks, key, tool, payload)
    [row] = _log(a, tool)
    assert row["status"] == "gate_denied" and row["access_key_name"] == "terminal agent"


def test_a_key_cannot_resolve_its_own_result(two_tenants):
    a, _ = two_tenants
    _project(a)
    ks, key, secret = _key(a)
    ref = _call(ks, key, "work.start", {"project": "WEB", "title": "Ship it"})["task"]
    pid = _call(ks, key, "work.finish", {"task": ref, "summary": "Done."})["result"]
    agent = TestClient(app, headers={"Authorization": f"Bearer {secret}"})
    for path in (f"/api/proposals/{pid}/resolve", f"/api/proposals/{pid}/later"):
        assert agent.post(path, json={"decision": "accept"}).status_code == 401
    listed = agent.get("/api/agent/tools").json()["tools"]
    assert {"work.start", "work.finish", "work.task"} <= {t["name"] for t in listed}
    assert not [t["name"] for t in listed if t["effect"] != "read"
                and t["name"].startswith(access_keys.PERSON_ONLY_PREFIXES)]  # fmt: skip
    [p] = pending(a)
    assert str(p["id"]) == pid and p["status"] == "pending"


def test_a_key_never_reads_or_reports_into_another_workspace(two_tenants):
    a, b = two_tenants
    pa = _project(a)
    ta = _task(a, pa["id"])
    _project(b, name="Other", key="OTH")
    ks, key, _ = _key(b)
    for state in outside.STATES:
        assert all(
            x["project"] == "OTH" for x in _call(ks, key, "work.tasks", {"state": state})["tasks"]
        )
    assert "WEB" not in {x["project"] for x in _call(ks, key, "work.projects")["projects"]}
    for payload in ({"task": ta["id"]}, {"task": ta["ref"]}):
        with pytest.raises(tools.ToolError, match="no task"):
            access_keys.call(ks, key, "work.task", payload)
    with pytest.raises(tools.ToolError, match="no project"):
        access_keys.call(ks, key, "work.start", {"project": str(pa["id"]), "title": "x"})
    with pytest.raises(tools.ToolError, match="no task"):
        access_keys.call(ks, key, "work.start", {"task": ta["id"]})
    assert _row(a, ta["id"])["status"] == "queued"


# --- caps -------------------------------------------------------------------------------


def test_rate_limit_refuses_and_is_audited(two_tenants, monkeypatch):
    a, _ = two_tenants
    ks, key, _ = _key(a, scope="read")
    monkeypatch.setattr(access_keys, "RATE_PER_MINUTE", 2)
    _call(ks, key, "work.projects")
    _call(ks, key, "work.projects")
    with pytest.raises(access_keys.Refused) as e:
        access_keys.call(ks, key, "work.projects", {})
    assert e.value.status == 429
    rows = _log(a, "work.projects")
    assert [r["status"] for r in rows] == ["ok", "ok", "gate_denied"]
    assert "calls a minute" in rows[-1]["error"]


def test_sizes_are_capped(two_tenants):
    a, _ = two_tenants
    _project(a)
    ks, key, _ = _key(a)
    with pytest.raises(tools.ToolValidationError):
        access_keys.call(ks, key, "work.finish", {"task": "WEB-1", "summary": "x" * 50_000})
    ref = _call(ks, key, "work.start", {"project": "WEB", "title": "t" * 400})["task"]
    assert (
        len(_row(a, UUID(_call(ks, key, "work.task", {"task": ref})["id"]))["title"])
        == outside.TITLE_MAX
    )
    _call(ks, key, "work.finish", {"task": ref, "summary": "y" * 39_000})
    [p] = pending(a)
    assert len(p["body"]) <= outside.SUMMARY_MAX


# --- plans, priors, learning ---------------------------------------------------------


def _plan(session, project_id, titles: list[str]) -> list[dict]:
    from backend import engine  # noqa: PLC0415

    plan = {"milestones": [{"name": "Ship", "tasks": [{"title": t} for t in titles]}]}
    with db.tenant_conn(session) as conn:
        proposal = engine.create_proposal(conn, kind="plan", title="Plan", payload=plan,
                                          project_id=project_id)  # fmt: skip
        out = tools.call("tasks.apply_plan", {"project_id": str(project_id), "plan": plan},
                         conn=conn, session=session, proposal_id=proposal["id"])  # fmt: skip
        return [views.task_row(conn, tid) for tid in out.task_ids]


def test_a_step_of_a_plan_waits_for_the_steps_before_it_and_hands_its_result_on(two_tenants):
    a, _ = two_tenants
    p = _project(a)
    first, second = _plan(a, p["id"], ["Write the migration", "Backfill the rows"])
    ks, key, _ = _key(a)
    c = client_for(a)
    for t in (first, second):
        assert (
            c.post(f"/api/tasks/{t['id']}/agent", json={"key_id": str(key.id)}).status_code == 200
        )
    with pytest.raises(tools.ToolError, match="waits on an earlier step"):
        access_keys.call(ks, key, "work.start", {"task": second["ref"]})

    _call(ks, key, "work.start", {"task": first["ref"]})
    _call(ks, key, "work.finish", {"task": first["ref"], "summary": "Added column due_at."})
    [p1] = pending(a, first["id"])  # an outside result is always reviewed, even mid-plan
    _resolve(a, p1["id"], "accept")

    started = _call(ks, key, "work.start", {"task": second["ref"]})
    assert started["state"] == "working"
    detail = _call(ks, key, "work.task", {"task": second["ref"]})
    assert [s["task"] for s in detail["steps"]] == [first["ref"], second["ref"]]
    assert detail["step"] == "2 of 2" and detail["steps"][0]["state"] == "done"
    from backend.engine import chain  # noqa: PLC0415

    with db.tenant_conn(a) as conn:
        got = chain.results(conn, [first["id"]])
    assert got[first["id"]]["text"] == "Added column due_at."


def test_a_confirmed_prior_never_passes_an_outside_result(two_tenants):
    from .engine_support import make_prior  # noqa: PLC0415

    a, _ = two_tenants
    _project(a)
    make_prior(a, facet="gates", field="auto_pass.review.build", value=True, confirmed=True)
    ks, key, _ = _key(a)
    ref = _call(ks, key, "work.start", {"project": "WEB", "title": "Rename the env var"})["task"]
    _call(ks, key, "work.finish", {"task": ref, "summary": "Renamed."})
    [p] = pending(a)
    assert p["signature"] == "gate:review:build"
    t = _call(ks, key, "work.task", {"task": ref})
    assert t["state"] == "waiting_on_person"


def test_the_persons_decisions_on_outside_results_teach_the_same_passive_way(two_tenants):
    from backend.priors import skills  # noqa: PLC0415

    a, _ = two_tenants
    _project(a)
    ks, key, _ = _key(a)
    ref = _call(ks, key, "work.start", {"project": "WEB", "title": "Write the release notes"})[
        "task"
    ]
    _call(ks, key, "work.finish", {"task": ref, "summary": "Notes, long form."})
    [p] = pending(a)
    _resolve(a, p["id"], "reject", note="Keep it to five bullets")
    _call(ks, key, "work.start", {"task": ref})
    _call(ks, key, "work.finish", {"task": ref, "summary": "Five bullets."})
    [p] = pending(a)
    _resolve(a, p["id"], "accept")
    with db.tenant_conn(a) as conn:
        task_id = _call(ks, key, "work.task", {"task": ref})["id"]
        [o] = [o for o in skills.load_outcomes(conn, views.datetime(2000, 1, 1))
               if o.task_id == task_id]  # fmt: skip
    assert not o.smooth and o.notes == ("Keep it to five bullets",)


def test_the_protocol_lists_and_calls_the_work_tools(two_tenants):
    a, _ = two_tenants
    _project(a)
    _, _, secret = _key(a)
    agent = TestClient(app, headers={"Authorization": f"Bearer {secret}"})

    def rpc(method, params=None):
        r = agent.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method,
                                         "params": params or {}})  # fmt: skip
        assert r.status_code == 200, r.text
        return r.json()["result"]

    assert "work__finish" in rpc("initialize")["instructions"]
    listed = {t["name"]: t for t in rpc("tools/list")["tools"]}
    assert listed["work__tasks"]["annotations"]["readOnlyHint"] is True
    assert listed["work__start"]["annotations"]["destructiveHint"] is False
    out = rpc(
        "tools/call", {"name": "work__start", "arguments": {"project": "WEB", "title": "Try"}}
    )
    assert out["isError"] is False and out["structuredContent"]["task"] == "WEB-1"
    out = rpc("tools/call", {"name": "work__note", "arguments": {"task": "WEB-9", "text": "x"}})
    assert out["isError"] is True and "no task" in out["content"][0]["text"]
    big = agent.post("/api/mcp", content=b"{" + b" " * (5 * 1024 * 1024) + b"}",
                     headers={"Content-Type": "application/json"})  # fmt: skip
    assert big.status_code == 413
