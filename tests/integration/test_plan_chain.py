"""The steps of one plan are one piece of work, done in order (``engine.chain``),
end to end on real Postgres with the fake model:

* a step starts only once the steps before it are done, and is given what
  they returned (fenced) and every file the plan rests on;
* only the last step's result asks for review, and it carries the steps
  before it; a question, a blocker, a gated effect or a written rule mid-plan
  still stops and asks, and the steps after it wait;
* a step that brings back nothing usable stops the plan with one line saying
  what is missing; dismissing it drops the steps after it too;
* a final result sent back re-runs from the step its words name, else the last;
* a plan made from a request typed on Home chains the same way;
* single tasks (and a plan of one step) are as before;
* learning counts the plan's outcome once.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from backend import db, engine, llm, tools, worker
from backend.engine import views
from backend.engine.projects import create_project
from backend.engine.proposals import resolve_proposal
from backend.packs.artifacts import store_file
from backend.priors import skills
from backend.research_ai import fake as research_fake
from backend.runner_ai import fake as runner_fake

from .engine_support import client_for, pending

NOTES = b"Client A: final version shipped.\nClient B: go-live set for 3 Dec.\n"
GUIDE = b"Plain words. One short paragraph per client.\n"
CLIENTS = b"client,contact\nClient A,ops\nClient B,finance\n"


@pytest.fixture
def seen(monkeypatch):
    """Every user message the runner and research apps are given, in order."""
    out: list[str] = []

    def spy(real):
        def handle(req):
            out.append(req.last_user)
            return real(req)

        return handle

    monkeypatch.setitem(llm._fake_handlers, "runner_ai", spy(runner_fake.handle))
    monkeypatch.setitem(llm._fake_handlers, "research_ai", spy(research_fake.handle))
    return out


@pytest.fixture
def a(make_tenant):
    return make_tenant("Acme")


def _dropped(session, proj, name: str, body: bytes) -> str:
    with db.tenant_conn(session) as conn:
        row = store_file(
            conn, name=name, origin="dropped", src=io.BytesIO(body), relative_path=name,
            project_id=proj["id"], meta={"source": "intake", "relative_path": name},
        )  # fmt: skip
    return str(row["id"])


def _step(title: str, kind: str = "build", sources=(), **spec) -> dict:
    return {"title": title, "kind": kind, "description": "",
            "spec": {"instructions": f"{title}.", **({"sources": list(sources)} if sources else {}),
                     **spec}}  # fmt: skip


def _plan(session, proj, steps: list[dict], material: list[str] = ()) -> dict:
    """A plan proposal as the planner leaves it (steps in order; the files it
    was planned from on its source), accepted by a person."""
    with db.tenant_conn(session) as conn:
        p = engine.create_proposal(
            conn, kind="plan", title=f"Plan: {proj['name']}", project_id=proj["id"],
            payload={"milestones": [{"name": "Next", "tasks": steps}]}, source_app="planner_ai",
            source={"label": "Planner", "material": {
                "context": [f"E{i} file" for i, _ in enumerate(material, 1)],
                "files": {f"E{i}": {"file": "f", "artifacts": [m]} for i, m in enumerate(material, 1)}}},
            signature="plan",
        )  # fmt: skip
        resolve_proposal(conn, session, p["id"], "accept")
    return p


def _steps(session, plan) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT * FROM tasks WHERE origin_proposal_id = %s ORDER BY seq",
                        (plan["id"],))  # fmt: skip


def _status(session, plan) -> list[str]:
    return [t["status"] for t in _steps(session, plan)]


def _runs(session, task_id) -> int:
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT count(*) AS n FROM runs WHERE task_id = %s",
                            (task_id,))["n"]  # fmt: skip


def _open(session, plan) -> list[dict]:
    """The plan's items waiting on a person."""
    ids = {t["id"] for t in _steps(session, plan)}
    return [p for p in pending(session) if p["task_id"] in ids]


def _resolve(session, proposal_id, decision="accept", **kw):
    with db.tenant_conn(session) as conn:
        return resolve_proposal(conn, session, proposal_id, decision, **kw)


def _project(session, name="Weekly client updates"):
    with db.tenant_conn(session) as conn:
        return create_project(conn, name=name, goal="Weekly client updates, written from my notes")


def _client_plan(a):
    """Sort → draft → check, each resting on one file; the client list only on
    the plan's material."""
    proj = _project(a)
    notes = _dropped(a, proj, "week-06.md", NOTES)
    guide = _dropped(a, proj, "how-we-write-updates.md", GUIDE)
    clients = _dropped(a, proj, "clients.csv", CLIENTS)
    plan = _plan(a, proj, [
        _step("Sort the notes by client", "research", [notes]),
        _step("Draft the update per client", "build", [guide]),
        _step("Check the drafts against the notes", "build", [notes]),
    ], material=[clients])  # fmt: skip
    return proj, plan


# --- order, what is passed forward, the one review ----------------------------------------


def test_steps_run_in_order_each_given_what_came_before_and_every_file(a, seen):
    _, plan = _client_plan(a)
    t1, t2, t3 = _steps(a, plan)
    assert _status(a, plan) == ["queued", "queued", "queued"]

    # one at a time: the second waits until the first is done
    assert worker.tick(max_runs=1) == 1
    assert _status(a, plan) == ["done", "queued", "queued"]
    assert _runs(a, t2["id"]) == _runs(a, t3["id"]) == 0
    assert _open(a, plan) == []  # an earlier step's result asks nobody
    first = seen[-1]
    # every file the plan rests on, the client list from the plan's material too
    for name in ("week-06.md", "how-we-write-updates.md", "clients.csv"):
        assert f"source=file:{name}>>>" in first
    assert "EARLIER STEPS" not in first

    assert worker.tick(max_runs=1) == 1
    assert _status(a, plan) == ["done", "done", "queued"]
    second = seen[-1]
    assert "EARLIER STEPS (1)" in second
    assert "source=step:Sort the notes by client>>>" in second
    assert "Client A: final version shipped." in second.split("EARLIER STEPS", 1)[1]
    for name in ("week-06.md", "how-we-write-updates.md", "clients.csv"):
        assert f"source=file:{name}>>>" in second

    assert worker.tick() == 1
    third = seen[-1]
    assert "EARLIER STEPS (2)" in third
    assert "source=step:Draft the update per client>>>" in third
    assert "what is missing" not in third  # the last step is not asked to stop the plan

    # the person reviews the outcome once: only the last step's result waits
    assert _status(a, plan) == ["done", "done", "waiting"]
    [review] = _open(a, plan)
    assert review["task_id"] == t3["id"] and review["signature"] == "gate:review:build"
    with db.tenant_conn(a) as conn:
        view = views.proposal(conn, review["id"])
    assert [s["title"] for s in view["steps"]] == ["Sort the notes by client",
                                                   "Draft the update per client"]  # fmt: skip
    assert view["steps"][0]["result"].startswith("Client A: final version shipped.")
    assert view["steps"][1]["result"].startswith("# Draft the update per client")  # the work, no narration


def test_home_shows_one_item_for_the_plan(a, two_tenants):
    _, plan = _client_plan(a)
    worker.tick()
    c = client_for(a)
    home = c.get("/api/home").json()
    reviews = [n["proposal"] for n in home["needs_you"] if n["type"] == "proposal"]
    assert len(reviews) == 1 and len(reviews[0]["steps"]) == 2
    # an earlier step keeps what it returned, readable from its own task too
    t1 = _steps(a, plan)[0]
    journal = c.get(f"/api/tasks/{t1['id']}").json()["journal"]
    kept = [j["data"]["result"] for j in journal if "result" in j["data"]]
    assert kept and kept[-1]["text"].startswith("Client A: final version shipped.")


# --- what still stops a plan -----------------------------------------------------------------


class _SendIn(BaseModel):
    to: str = "someone"


class _SendOut(BaseModel):
    sent: bool


def _send_tool():
    try:
        tools.get("_chain_send")
    except tools.ToolNotFound:

        @tools.tool(name="_chain_send", description="test: pretend to send", effect="send")
        def _send(inp: _SendIn) -> _SendOut:
            return _SendOut(sent=True)


def test_a_question_mid_plan_asks_and_the_rest_waits(a, seen):
    proj = _project(a)
    plan = _plan(a, proj, [
        _step("Sort the notes"),
        {**_step("Pick a length"), "spec": {"instructions": "Pick a length: short or long?"}},
        _step("Write the update"),
    ])  # fmt: skip
    worker.tick()
    t1, t2, t3 = _steps(a, plan)
    [q] = _open(a, plan)
    assert q["kind"] == "question" and q["task_id"] == t2["id"]
    assert _status(a, plan) == ["done", "waiting", "queued"] and _runs(a, t3["id"]) == 0
    _resolve(a, q["id"], "answer", answer="A")
    worker.tick()
    [review] = _open(a, plan)
    assert review["task_id"] == t3["id"] and review["signature"].startswith("gate:review:")


def test_a_gated_effect_and_a_blocker_mid_plan_still_ask(a):
    _send_tool()
    proj = _project(a)
    plan = _plan(a, proj, [
        _step("Sort the notes"),
        {"title": "Send the notes", "kind": "ops", "spec": {"tool": "_chain_send", "args": {}}},
        {"title": "Archive the notes", "kind": "ops", "spec": {"tool": "nothing.here", "args": {}}},
        _step("Write the update"),
    ])  # fmt: skip
    worker.tick()
    t1, t2, t3, t4 = _steps(a, plan)
    [gate] = _open(a, plan)  # send is never done without a person
    assert gate["task_id"] == t2["id"] and gate["signature"] == "gate:run:ops"
    assert _runs(a, t3["id"]) == _runs(a, t4["id"]) == 0
    _resolve(a, gate["id"])
    worker.tick()
    [blocker] = _open(a, plan)  # a missing tool stops the plan there
    assert blocker["kind"] == "blocker" and blocker["task_id"] == t3["id"]
    assert _status(a, plan) == ["done", "done", "waiting", "queued"] and _runs(a, t4["id"]) == 0


def test_a_written_rule_still_asks_for_an_earlier_steps_result(a, two_tenants):
    c = client_for(a)
    r = c.post("/api/policy/rules", json={"text": "Research gets a second look",
                                          "applies_to": ["research"], "enforce": "require"})  # fmt: skip
    assert r.status_code < 300, r.text
    _, plan = _client_plan(a)
    worker.tick()
    t1, t2, t3 = _steps(a, plan)
    [review] = _open(a, plan)
    assert review["task_id"] == t1["id"] and review["signature"] == "gate:review:research"
    assert _runs(a, t2["id"]) == 0
    _resolve(a, review["id"])
    [approve] = _open(a, plan)  # the rule asks at approval too, as for any task
    assert approve["task_id"] == t1["id"] and approve["signature"] == "gate:approve:research"
    assert _runs(a, t2["id"]) == 0
    _resolve(a, approve["id"])
    worker.tick()
    [last] = _open(a, plan)
    assert last["task_id"] == t3["id"] and last["signature"] == "gate:review:build"


@pytest.mark.parametrize(
    ("answer", "line"),
    [({"title": "Sorted", "text": "", "missing": "The week-06 notes"}, "The week-06 notes"),
     ({"title": "Sorted", "text": ""}, "nothing came back")],
)  # fmt: skip
def test_a_step_with_nothing_usable_stops_the_plan_with_one_line(a, monkeypatch, answer, line):
    monkeypatch.setitem(llm._fake_handlers, "runner_ai", lambda req: dict(answer))
    proj = _project(a)
    plan = _plan(a, proj, [_step("Sort the notes"), _step("Draft the update"), _step("Check it")])
    worker.tick()
    t1, t2, t3 = _steps(a, plan)
    [blocker] = _open(a, plan)
    assert blocker["kind"] == "blocker" and blocker["task_id"] == t1["id"]
    assert blocker["title"] == f"Sort the notes: {line}"
    assert _runs(a, t2["id"]) == _runs(a, t3["id"]) == 0
    # dropping it drops the steps that were waiting on it
    _resolve(a, blocker["id"], "reject")
    assert _status(a, plan) == ["cancelled", "cancelled", "cancelled"]
    assert _open(a, plan) == []


# --- sent back --------------------------------------------------------------------------------


def test_a_send_back_reruns_from_the_step_its_words_name(a, seen):
    _, plan = _client_plan(a)
    worker.tick()
    t1, t2, t3 = _steps(a, plan)
    [review] = _open(a, plan)
    _resolve(a, review["id"], "reject", note="Sort Client B's points under Client B, not A")
    assert _status(a, plan) == ["queued", "queued", "queued"]
    before = len(seen)
    worker.tick()
    again = seen[before:]
    assert len(again) == 3  # in order, each once more
    assert "ANSWERS:\nFeedback on the last attempt: Sort Client B's points" in again[0]
    assert "\nANSWERS:\n" not in again[1]  # the words went to the step they are about
    assert "source=step:Sort the notes by client>>>" in again[2]
    [review2] = _open(a, plan)
    assert review2["task_id"] == t3["id"] and review2["id"] != review["id"]


def test_a_rerun_asks_again_before_a_gated_effect(a):
    _send_tool()
    proj = _project(a)
    plan = _plan(a, proj, [
        _step("Sort the notes"),
        {"title": "Send the notes", "kind": "ops", "spec": {"tool": "_chain_send", "args": {}}},
    ])  # fmt: skip
    worker.tick()
    t1, t2 = _steps(a, plan)
    [gate] = _open(a, plan)
    assert gate["task_id"] == t2["id"] and gate["signature"] == "gate:run:ops"
    _resolve(a, gate["id"])
    worker.tick()
    [review] = _open(a, plan)
    assert review["signature"] == "gate:review:ops"
    _resolve(a, review["id"], "reject", note="Sort them again, the first step")
    assert _status(a, plan) == ["queued", "queued"]
    worker.tick()
    # the send was approved for the run before: this run asks again
    [again] = _open(a, plan)
    assert again["task_id"] == t2["id"] and again["signature"] == "gate:run:ops"
    assert _runs(a, t1["id"]) == 2 and _runs(a, t2["id"]) == 1


def test_a_send_back_naming_no_step_reruns_the_last_with_the_earlier_results(a, seen):
    _, plan = _client_plan(a)
    worker.tick()
    t1, t2, t3 = _steps(a, plan)
    [review] = _open(a, plan)
    _resolve(a, review["id"], "reject", note="Shorter, please.")
    assert _status(a, plan) == ["done", "done", "queued"]
    before = len(seen)
    worker.tick()
    [last] = seen[before:]
    assert "Feedback on the last attempt: Shorter, please." in last
    assert "EARLIER STEPS (2)" in last
    assert _runs(a, t1["id"]) == _runs(a, t2["id"]) == 1


# --- plans made anywhere; single tasks as before ---------------------------------------------


def test_a_plan_from_a_request_typed_on_home_chains_too(a, two_tenants):
    c = client_for(a)
    r = c.post("/api/channels/web/inbound",
               json={"text": "project: Weekly notes — Write the weekly client updates from my notes"})  # fmt: skip
    assert r.status_code < 300, r.text
    plan = r.json()["proposal"]
    assert plan["kind"] == "plan"
    assert c.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "accept"}).status_code < 300
    steps = _steps(a, plan)
    assert len(steps) >= 2
    worker.tick()
    [review] = _open(a, plan)
    assert review["task_id"] == steps[-1]["id"]
    assert all(t["status"] == "done" for t in _steps(a, plan)[:-1])


def test_single_tasks_and_one_step_plans_are_as_before(a, seen):
    proj = _project(a)
    notes = _dropped(a, proj, "week-06.md", NOTES)
    clients = _dropped(a, proj, "clients.csv", CLIENTS)
    with db.tenant_conn(a) as conn:
        single = engine.insert_task(conn, project_id=proj["id"], title="Draft the update",
                                    kind="build", stage="run",
                                    spec={"instructions": "Draft the update.", "sources": [notes]})  # fmt: skip
    one = _plan(a, proj, [_step("Write the update", "build", [notes])], material=[clients])
    worker.tick()
    assert len(seen) == 2
    for msg in seen:
        assert "EARLIER STEPS" not in msg and "what is missing" not in msg
        assert "source=file:week-06.md>>>" in msg and "clients.csv" not in msg
    [r1] = pending(a, single["id"])
    [r2] = pending(a, _steps(a, one)[0]["id"])
    for r in (r1, r2):
        assert r["signature"] == "gate:review:build" and "missing" not in r["payload"]
    with db.tenant_conn(a) as conn:
        assert "steps" not in views.proposal(conn, r1["id"])
        assert "steps" not in views.proposal(conn, r2["id"])


# --- learning ---------------------------------------------------------------------------------


def test_the_plans_outcome_is_learned_once(a):
    proj, plan = _client_plan(a)
    worker.tick()
    [review] = _open(a, plan)
    _resolve(a, review["id"])  # accepted as handed in
    with db.tenant_conn(a) as conn:
        got = skills.load_outcomes(conn, datetime.now(UTC) - timedelta(days=1))
    [o] = got
    assert o.smooth and o.task_id == str(_steps(a, plan)[2]["id"])
    assert o.field == skills.job_field({"kind": "build", "title": proj["name"], "spec": {}})
    assert o.title == proj["name"]
    for title in ("Sort the notes by client", "Draft the update per client",
                  "Check the drafts against the notes"):  # fmt: skip
        assert title in o.asked
