"""The first project: the system ships no workflows of its own. Going through
the start screen creates nothing; where the person chooses to start (a place to
start on Home, or a project of their own) becomes a project through the
planner, as an ordinary plan proposal."""

from __future__ import annotations

from backend import db, packs, worker
from backend.planner_ai import agent as planner

from .test_packs_api import confirm_field


def _needs_you(client) -> list[dict]:
    return [i["proposal"] for i in client.get("/api/home").json()["needs_you"] if i["type"] == "proposal"]


def _setup(client, said: str = "We cut short films for brands") -> None:
    client.post("/api/onboarding/identity", json={"what_you_do": said})
    client.post("/api/onboarding/key", json={"skip": True})


def test_skipping_leaves_home_empty(client, two_tenants):
    a, _ = two_tenants
    _setup(client)
    ob = client.post("/api/onboarding/reveal", json={}).json()
    assert ob["step"] == "done" and "intention" not in ob["answers"]
    home = client.get("/api/home").json()
    assert home["needs_you"] == [] and home["in_flight"] == []
    with db.tenant_conn(a) as conn:  # no intention, no work: nothing was made up
        assert db.query(conn, "SELECT 1 FROM proposals") == []
        assert db.query(conn, "SELECT 1 FROM tasks") == []
        assert db.query(conn, "SELECT 1 FROM projects WHERE NOT is_inbox") == []
    # the body is optional too (older clients post nothing)
    assert client.post("/api/onboarding/reveal").status_code == 200
    assert _needs_you(client) == []


def test_files_and_an_installed_pack_still_offer_nothing(client, two_tenants):
    """No pre-shipped workflows: dropped videos + the media tools = an empty Home."""
    from .test_files_intake import SAMPLE, upload

    a, _ = two_tenants
    batch = upload(client, [("shoot/a.mp4", SAMPLE.read_bytes())]).json()["batch"]
    client.post("/api/onboarding/drop", json={"batches": [batch]})
    client.post("/api/onboarding/key", json={"skip": True})
    with db.tenant_conn(a) as conn:
        packs.install(conn, a, "media")
    client.post("/api/onboarding/reveal", json={})
    assert _needs_you(client) == []
    assert worker.tick() == 0


def test_a_place_to_start_becomes_a_project_and_a_plan_to_accept(client, two_tenants):
    from .test_onboarding import drop

    a, b = two_tenants
    drop(client)
    client.post("/api/onboarding/reveal", json={})
    want = client.get("/api/onboarding/brought").json()["wants"][0]
    r = client.post("/api/onboarding/start", json={"pick": want["id"]})
    assert r.status_code == 200, r.text

    [plan] = _needs_you(client)
    assert plan["kind"] == "plan" and plan["verb"] == "Accept" and plan["source_app"] == "planner_ai"
    assert plan["id"] == r.json()["proposal_id"]
    assert plan["project"]["name"] == want["title"] and plan["title"] == f"Plan: {want['title']}"
    with db.tenant_conn(a) as conn:
        project = db.query_one(conn, "SELECT id, goal FROM projects WHERE NOT is_inbox")
        assert project["goal"] == want["title"]
        assert db.query(conn, "SELECT 1 FROM tasks") == []  # a proposal: nothing runs yet
    assert worker.tick() == 0

    # asked once: entering again, or starting the same place again, starts nothing more
    client.post("/api/onboarding/reveal", json={})
    assert client.post("/api/onboarding/start", json={"pick": want["id"]}).status_code == 422
    assert [p["id"] for p in _needs_you(client)] == [plan["id"]]

    r = client.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "accept"})
    assert r.status_code == 200 and r.json()["effects"]["tasks"]
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT 1 FROM tool_call_log WHERE tool = 'tasks.apply_plan'")
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT 1 FROM proposals") == []
        assert db.query(conn, "SELECT 1 FROM projects WHERE NOT is_inbox") == []


def test_a_goal_that_needs_a_missing_tool_says_what_is_missing(client, two_tenants):
    _setup(client)
    client.post("/api/onboarding/reveal", json={})
    r = client.post("/api/projects", json={
        "name": "Quotes", "goal": "Send the weekly quote emails to clients and add follow-ups to my calendar"})
    assert r.status_code == 201, r.text
    [plan] = _needs_you(client)
    missing = plan["payload"]["missing"]
    assert [m["need"] for m in missing] == [
        "a tool that can send email", "a tool that can read and write a calendar"]  # fmt: skip
    assert missing[0]["why"] == 'The goal mentions "emails".'
    assert plan["body"].endswith(
        "Missing: a tool that can send email; a tool that can read and write a calendar."
    )
    # nothing in the plan pretends to send or schedule: no task calls a tool this
    # workspace does not have
    for m in plan["payload"]["milestones"]:
        for t in m["tasks"]:
            assert "tool" not in t["spec"] or t["spec"]["tool"] in planner_tools(client)


def planner_tools(client) -> set[str]:
    return {t["name"] for t in client.get("/api/tools").json().get("tools", [])}


def test_planner_code_names_dropped_tools_and_keeps_an_honest_empty_plan(two_tenants):
    a, _ = two_tenants
    project = {"id": "00000000-0000-0000-0000-000000000000", "name": "P", "goal": "g"}
    with db.tenant_conn(a) as conn:
        tools = planner.available_tools(conn)
        data = {
            "milestones": [
                {"name": "Send", "tasks": [
                    {"title": "Email the clients", "kind": "ops",
                     "spec": {"tool": "mail.send", "args": {"to": "x"}}},
                ]},
            ],
            "missing": [{"need": "A tool that can send email.", "why": "the quote emails"},
                        {"need": "a tool that can send email"}, "", {"why": "no need"}],
        }  # fmt: skip
        plan, _ = planner.normalize_plan(conn, project, data, tools)
    # the invented tool's task is dropped and named; the model's own list is cleaned
    assert plan["milestones"] == []
    assert plan["missing"] == [
        {"need": "A tool that can send email", "why": "the quote emails"},
        {"need": "Email the clients", "why": "No linked tool can do this step"},
    ]
    assert planner._summary(plan) == (
        "Nothing here can be done with the tools linked so far. Missing: A tool that can send "
        "email; Email the clients."
    )


def test_guesses_come_only_from_the_persons_own_material(client, two_tenants, monkeypatch):
    from pathlib import Path

    from backend import onboarding

    fix = Path(__file__).resolve().parents[1] / "fixtures" / "history"
    client.post("/api/onboarding/key", json={"skip": True})
    ob = client.get("/api/onboarding").json()
    assert ob["read"]["wants"] == [] and ob["read"]["evidence"] == []  # nothing of theirs: nothing

    monkeypatch.setattr(onboarding, "history_home", lambda: fix / "home")
    monkeypatch.setattr(onboarding, "this_machine", lambda: "studio")
    ob = client.post("/api/onboarding/history", json={"sessions": True}).json()
    assert ob["step"] == "start"  # earlier requests alone are enough to read
    read = ob["read"]
    h1 = next(e for e in read["evidence"] if e["id"] == "H1")
    assert h1["detail"] == "3 requests about “booking form”"
    assert read["files"] == [
        {"file": "Agent sessions from studio", "fact": "3 requests about “booking form”"}]  # fmt: skip
    want = read["wants"][0]
    assert want["title"] == "Take over the 3 requests about “booking form”" and want["cites"] == ["H1"]
    # what it rests on is text the person wrote: found verbatim in their material
    theirs = (fix / "home" / ".agent-a" / "projects" / "site" / "one.jsonl").read_text()
    assert h1["peek"]["lines"][0] == "Fix the booking form validation on the site"
    assert h1["peek"]["lines"][0] in theirs


def test_task_questions_come_one_at_a_time_and_a_confirmed_answer_is_not_asked(client, two_tenants):
    """``spec.ask`` (engine/asks.py): short questions before the work starts."""
    from backend.engine import asks
    from backend.priors import store

    a, _ = two_tenants
    ask = [
        {"title": "Where do the finished videos go?", "settles": "delivery.platform",
         "options": [{"label": "A video site", "value": "A video site"},
                     {"label": "Social feeds", "value": "Social feeds"}]},
        {"title": "What do you hand over?",
         "options": [{"label": "A web-ready mp4", "value": "A web-ready mp4"},
                     {"label": "A master file", "value": "A master file"}]},
    ]  # fmt: skip
    r = client.post(
        "/api/tasks",
        json={"title": "Outline the launch", "kind": "build",
              "spec": {"instructions": "Outline the launch", "ask": ask}},
    )  # fmt: skip
    assert r.status_code in (200, 201), r.text
    tid = r.json()["id"]

    def pending():
        with db.tenant_conn(a) as conn:
            return db.query(
                conn,
                "SELECT * FROM proposals WHERE task_id = %s AND kind = 'question'"
                " AND status = 'pending'", (tid,),
            )  # fmt: skip

    worker.tick()
    [q1] = pending()  # one at a time
    assert q1["title"] == "Where do the finished videos go?"
    assert q1["payload"] == {"settles": "delivery.platform"}
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT 1 FROM llm_calls WHERE app = 'runner_ai'") == []
    client.post(f"/api/proposals/{q1['id']}/resolve", json={"decision": "answer", "answer": "B"})
    worker.tick()
    [q2] = pending()
    assert q2["title"] == "What do you hand over?"
    client.post(f"/api/proposals/{q2['id']}/resolve", json={"decision": "answer", "answer": "A"})
    worker.tick()
    assert pending() == []
    with db.tenant_conn(a) as conn:
        spec = db.query_one(conn, "SELECT spec FROM tasks WHERE id = %s", (tid,))["spec"]
        assert [x["label"] for x in spec["answers"]] == ["Social feeds", "A web-ready mp4"]
        probe = {"spec": {"ask": ask}}
        assert asks.next_question(conn, probe)["title"] == "Where do the finished videos go?"
        row, _ = store.upsert_derived(
            conn, facet="delivery", field="platform", value="Social feeds", mode="soft",
            support=1, total=1, source="onboarding",
        )  # fmt: skip
        assert asks.next_question(conn, probe)["leaning"] == "B"  # a guess only leans
        confirm_field(conn, a, row["id"])
        assert asks.next_question(conn, probe)["title"] == "What do you hand over?"
