"""Lenses: when / where / who on a task through the audited tools, the feeds
behind Schedule and Places, which lenses exist, and tenant isolation."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend import db, tools
from backend.planner_ai.agent import normalize_plan

from .engine_support import client_for, load_tools

MON = date(2026, 11, 23)


def _call(session, name, payload):
    load_tools()
    with db.tenant_conn(session) as conn:
        return tools.call(name, payload, conn=conn, session=session)


def _person(session, name):
    return _call(session, "people.add", {"name": name}).person_id


def _log(session, tool):
    with db.tenant_conn(session) as conn:
        return db.query(
            conn, "SELECT * FROM tool_call_log WHERE tool = %s ORDER BY created_at", (tool,)
        )


def _task(session, task_id):
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT * FROM tasks WHERE id = %s", (task_id,))


def test_when_where_who_are_set_through_the_audited_tools(two_tenants):
    a, _ = two_tenants
    pid = _person(a, "Callum Reyes")
    out = _call(a, "tasks.create", {
        "title": "Swap the hot water unit", "kind": "build", "day": "2026-11-26",
        "from_time": "08:00", "to_time": "12:00", "place": " 22 Harbour Street ",
        "who": "callum reyes",
    })  # fmt: skip
    row = _task(a, out.task_id)
    assert row["on_day"] == date(2026, 11, 26)
    assert (row["from_time"].hour, row["to_time"].hour) == (8, 12)
    assert row["place"] == "22 Harbour Street" and row["assignee_person_id"] == pid
    made = _log(a, "tasks.create")
    assert len(made) == 1 and made[0]["status"] == "ok"
    assert made[0]["input"]["place"].strip() == "22 Harbour Street"

    # move the day, keep the rest; then clear what was set
    _call(a, "tasks.update", {"task_id": str(out.task_id), "day": "2026-11-27"})
    row = _task(a, out.task_id)
    assert row["on_day"] == date(2026, 11, 27) and row["from_time"].hour == 8
    assert row["place"] == "22 Harbour Street" and row["assignee_person_id"] == pid
    _call(a, "tasks.update", {"task_id": str(out.task_id), "clear_day": True, "clear_who": True,
                              "place": "Unit 5, Dock Road"})  # fmt: skip
    row = _task(a, out.task_id)
    assert row["on_day"] is None and row["from_time"] is None and row["to_time"] is None
    assert row["assignee_person_id"] is None and row["place"] == "Unit 5, Dock Road"
    assert [r["status"] for r in _log(a, "tasks.update")] == ["ok", "ok"]

    # a title-only update leaves all of it alone
    _call(a, "tasks.update", {"task_id": str(out.task_id), "title": "Swap the unit"})
    assert _task(a, out.task_id)["place"] == "Unit 5, Dock Road"


def test_bad_when_and_unknown_people_are_refused_and_logged(two_tenants):
    a, _ = two_tenants
    with pytest.raises(tools.ToolValidationError):
        _call(a, "tasks.create", {"title": "No day", "from_time": "09:00"})
    with pytest.raises(tools.ToolValidationError):
        _call(a, "tasks.create", {"title": "Backwards", "day": "2026-11-26",
                                  "from_time": "12:00", "to_time": "09:00"})  # fmt: skip
    with pytest.raises(tools.ToolError):
        _call(a, "tasks.create", {"title": "Nobody", "who": "Someone Else"})
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tasks")["n"] == 0
    assert {r["status"] for r in _log(a, "tasks.create")} != {"ok"}

    out = _call(a, "tasks.create", {"title": "Plain"})
    with pytest.raises(tools.ToolError):
        _call(a, "tasks.update", {"task_id": str(out.task_id), "from_time": "09:00"})
    assert _task(a, out.task_id)["from_time"] is None


def test_api_carries_the_facts_and_a_milestone_lends_its_place(client, two_tenants):
    a, _ = two_tenants
    _person(a, "Dan Whitlock")
    proj = client.post("/api/projects", json={"name": "Jobs", "goal": "Booked jobs"}).json()
    pid = proj["project"]["id"]
    plan = client.get(f"/api/projects/{pid}").json()["to_decide"][0]
    payload = {"milestones": [{"name": "14 Mill Lane: refit", "place": "14 Mill Lane", "tasks": [
        {"title": "Strip out", "kind": "build", "day": "2026-11-23", "who": "Dan Whitlock"},
        {"title": "Write the quote", "kind": "build", "who": "Nobody Here"},
    ]}]}  # fmt: skip
    r = client.post(f"/api/proposals/{plan['id']}/resolve",
                    json={"decision": "accept", "final_payload": payload})  # fmt: skip
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/projects/{pid}").json()
    ms = detail["milestones"][0]
    assert ms["place"] == "14 Mill Lane"
    strip, quote = ms["tasks"]
    assert strip["day"] == "2026-11-23" and strip["place"] == "14 Mill Lane"
    assert strip["who"]["name"] == "Dan Whitlock" and strip["milestone_name"] == ms["name"]
    # a name nobody here has is left out, not invented
    assert quote["who"] is None and quote["day"] is None and quote["place"] == "14 Mill Lane"

    # the task endpoints go through the same audited tools
    t = client.post("/api/tasks", json={"title": "Call-out", "kind": "build",
                                        "day": "2026-11-24", "place": "31 Station Road"}).json()  # fmt: skip
    assert t["day"] == "2026-11-24" and t["place"] == "31 Station Road" and t["who"] is None
    t = client.patch(f"/api/tasks/{t['id']}", json={"from_time": "13:00", "to_time": "15:00",
                                                     "who": "Dan Whitlock"}).json()  # fmt: skip
    assert (t["from_time"], t["to_time"], t["who"]["name"]) == ("13:00", "15:00", "Dan Whitlock")
    assert client.patch(f"/api/tasks/{t['id']}", json={"who": "Ghost"}).status_code == 404
    t = client.patch(f"/api/tasks/{t['id']}", json={"clear_time": True}).json()
    assert t["day"] == "2026-11-24" and t["from_time"] is None and t["to_time"] is None
    assert len(_log(a, "tasks.update")) == 3

    out = _call(a, "milestones.update", {"milestone_id": ms["id"], "place": "14 Mill Lane, rear"})
    assert out.place == "14 Mill Lane, rear" and len(_log(a, "milestones.update")) == 1


def test_a_lens_is_absent_until_its_data_exists(client):
    pid = client.post("/api/projects", json={"name": "Edit", "goal": "Cut"}).json()["project"]["id"]
    t = client.post("/api/tasks", json={"project_id": pid, "title": "Rough cut"}).json()
    assert client.get(f"/api/projects/{pid}").json()["lenses"] == ["list"]
    home = client.get("/api/home").json()
    assert home["lenses"] == ["list"] and home["lens"] == "list"

    # remembered before its data exists: still the list, and not offered
    assert client.put("/api/lens", json={"lens": "schedule", "project_id": pid}).json() == {
        "lens": "list", "lenses": ["list"]}  # fmt: skip

    client.patch(f"/api/tasks/{t['id']}", json={"day": "2026-11-25"})
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["lenses"] == ["list", "schedule"] and detail["lens"] == "schedule"
    assert client.get("/api/home").json()["lenses"] == ["list", "schedule"]

    client.patch(f"/api/tasks/{t['id']}", json={"place": "Studio B"})
    assert client.get(f"/api/projects/{pid}").json()["lenses"] == ["list", "schedule", "places"]

    # another project has neither; a cancelled task does not count
    other = client.post("/api/projects", json={"name": "Site", "goal": "x"}).json()["project"]["id"]
    assert client.get(f"/api/projects/{other}").json()["lenses"] == ["list"]
    client.post(f"/api/tasks/{t['id']}/cancel")
    assert client.get(f"/api/projects/{pid}").json()["lenses"] == ["list"]
    assert client.get(f"/api/projects/{pid}").json()["lens"] == "list"


def test_each_project_and_home_remember_their_lens(client, two_tenants, make_tenant):
    a, b = two_tenants
    pid = client.post("/api/projects", json={"name": "Jobs", "goal": "x"}).json()["project"]["id"]
    client.post("/api/tasks", json={"project_id": pid, "title": "Fit", "day": "2026-11-25",
                                    "place": "9 Orchard Close"})  # fmt: skip
    assert client.get(f"/api/projects/{pid}").json()["lens"] == "list"
    r = client.put("/api/lens", json={"lens": "places", "project_id": pid})
    assert r.status_code == 200 and r.json()["lens"] == "places"
    assert client.get(f"/api/projects/{pid}").json()["lens"] == "places"
    assert client.get("/api/home").json()["lens"] == "list"  # Home keeps its own

    assert client.put("/api/lens", json={"lens": "schedule"}).json()["lens"] == "schedule"
    assert client.get("/api/home").json()["lens"] == "schedule"
    assert client.get(f"/api/projects/{pid}").json()["lens"] == "places"
    log = _log(a, "lenses.set")
    assert [r["status"] for r in log] == ["ok", "ok"] and log[0]["input"]["lens"] == "places"

    assert client.put("/api/lens", json={"lens": "map", "project_id": pid}).status_code == 422
    # the other workspace: cannot set this project's lens, and its Home is untouched
    cb = client_for(b)
    assert cb.put("/api/lens", json={"lens": "list", "project_id": pid}).status_code == 404
    assert cb.get("/api/home").json()["lens"] == "list"
    assert client.get(f"/api/projects/{pid}").json()["lens"] == "places"


def test_schedule_feed_is_one_week_in_order(client, two_tenants):
    a, _ = two_tenants
    _person(a, "Callum Reyes")
    pid = client.post("/api/projects", json={"name": "Jobs", "goal": "x"}).json()["project"]["id"]

    def add(title, day, **kw):
        body = {"project_id": pid, "title": title, "day": day.isoformat(), **kw}
        return client.post("/api/tasks", json=body).json()

    late = add("Afternoon", MON, from_time="13:00", to_time="15:00", who="Callum Reyes")
    early = add("Morning", MON, from_time="08:00")
    sunday = add("Sunday", MON + timedelta(days=6))
    add("Next week", MON + timedelta(days=7))
    add("Last week", MON - timedelta(days=1))
    gone = add("Cancelled", MON)
    client.post(f"/api/tasks/{gone['id']}/cancel")
    client.post("/api/tasks", json={"project_id": pid, "title": "No day"})

    feed = client.get("/api/lens/schedule", params={"start": MON.isoformat()}).json()
    assert (feed["from"], feed["to"]) == ("2026-11-23", "2026-11-29")
    assert [t["id"] for t in feed["tasks"]] == [early["id"], late["id"], sunday["id"]]
    assert feed["tasks"][1]["who"]["name"] == "Callum Reyes"
    nxt = client.get("/api/lens/schedule", params={"start": "2026-11-30"}).json()
    assert [t["title"] for t in nxt["tasks"]] == ["Next week"]

    # scoped to one project
    other = client.post("/api/projects", json={"name": "Site", "goal": "x"}).json()["project"]["id"]
    client.post("/api/tasks", json={"project_id": other, "title": "Elsewhere",
                                    "day": MON.isoformat()})  # fmt: skip
    both = client.get("/api/lens/schedule", params={"start": MON.isoformat()}).json()
    one = client.get("/api/lens/schedule",
                     params={"start": MON.isoformat(), "project_id": other}).json()  # fmt: skip
    assert len(both["tasks"]) == 4 and [t["title"] for t in one["tasks"]] == ["Elsewhere"]
    assert client.get("/api/lens/schedule").status_code == 422  # a week needs a start


def test_places_feed_groups_by_place(client, two_tenants):
    a, _ = two_tenants
    for name in ("Callum Reyes", "Dan Whitlock"):
        _person(a, name)
    proj = client.post("/api/projects", json={"name": "Jobs", "goal": "x"}).json()
    pid = proj["project"]["id"]
    plan = client.get(f"/api/projects/{pid}").json()["to_decide"][0]
    today = date.today()
    payload = {"milestones": [{"name": "Re-pipe", "place": "Unit 5, Dock Road", "tasks": [
        {"title": "Cut in the riser", "day": (today + timedelta(days=1)).isoformat(),
         "who": "Callum Reyes"},
        {"title": "Write the quote"},
    ]}]}  # fmt: skip
    client.post(f"/api/proposals/{plan['id']}/resolve",
                json={"decision": "accept", "final_payload": payload})  # fmt: skip
    same = client.post("/api/tasks", json={"project_id": pid, "title": "Backflow test",
                                           "place": "unit 5 dock road", "who": "Dan Whitlock",
                                           "day": today.isoformat()}).json()  # fmt: skip
    client.post("/api/tasks", json={"project_id": pid, "title": "Burst hose",
                                    "place": "31 Station Road"})  # fmt: skip
    old = client.post("/api/tasks", json={"project_id": pid, "title": "Old visit",
                                          "place": "31 Station Road"}).json()  # fmt: skip
    client.post("/api/tasks", json={"project_id": pid, "title": "Nowhere"})
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE tasks SET status = 'done', stage = 'done', done_at = now(),"
                         " on_day = current_date - 30 WHERE id = %s", (old["id"],))  # fmt: skip

    groups = client.get("/api/lens/places").json()["places"]
    assert [g["place"] for g in groups] == ["Unit 5, Dock Road", "31 Station Road"]
    dock, station = groups
    # one group however the address was typed; soonest first; who is on it
    assert [t["title"] for t in dock["tasks"]] == ["Backflow test", "Cut in the riser",
                                                    "Write the quote"]  # fmt: skip
    assert dock["tasks"][0]["id"] == same["id"] and dock["next"] == today.isoformat()
    assert sorted(dock["people"]) == ["Callum Reyes", "Dan Whitlock"] and dock["done"] == 0
    # finished and past: counted, not listed
    assert [t["title"] for t in station["tasks"]] == ["Burst hose"] and station["done"] == 1
    assert station["people"] == [] and station["next"] is None

    other = client.post("/api/projects", json={"name": "Site", "goal": "x"}).json()["project"]["id"]
    assert client.get("/api/lens/places", params={"project_id": other}).json() == {"places": []}


def test_lens_feeds_never_cross_tenants(client, two_tenants):
    a, b = two_tenants
    pid = client.post("/api/projects", json={"name": "Jobs", "goal": "x"}).json()["project"]["id"]
    client.post("/api/tasks", json={"project_id": pid, "title": "Ours", "day": MON.isoformat(),
                                    "place": "9 Orchard Close"})  # fmt: skip
    cb = client_for(b)
    assert cb.get("/api/lens/schedule", params={"start": MON.isoformat()}).json()["tasks"] == []
    assert cb.get("/api/lens/schedule",
                  params={"start": MON.isoformat(), "project_id": pid}).json()["tasks"] == []  # fmt: skip
    assert cb.get("/api/lens/places").json() == {"places": []}
    assert cb.get("/api/home").json()["lenses"] == ["list"]
    # a person is found by name only inside the caller's own workspace
    _person(a, "Callum Reyes")
    with pytest.raises(tools.ToolError):
        _call(b, "tasks.create", {"title": "Theirs", "who": "Callum Reyes"})


def test_planner_keeps_stated_days_and_places_and_drops_unreadable_ones(two_tenants):
    a, _ = two_tenants
    data = {"milestones": [{"name": "Shoot", "place": " Studio B ", "tasks": [
        {"title": "Film the interview", "kind": "build", "day": "2026-12-02",
         "from_time": "09:30", "to_time": "12:00", "who": "Sam", "spec": {"instructions": "x"}},
        {"title": "Edit", "kind": "build", "day": "next Tuesday", "from_time": "09:00",
         "place": "", "spec": {"instructions": "x"}},
        {"title": "Review", "kind": "chore", "day": "2026-12-03", "from_time": "25:00",
         "spec": {"instructions": "x"}},
    ]}]}  # fmt: skip
    with db.tenant_conn(a) as conn:
        project = {"id": None, "name": "Film", "goal": ""}
        plan, _ = normalize_plan(conn, project, data, [])
    ms = plan["milestones"][0]
    assert ms["place"] == "Studio B"
    film, edit, review = ms["tasks"]
    assert (film["day"], film["from_time"], film["to_time"], film["who"]) == (
        "2026-12-02", "09:30", "12:00", "Sam")  # fmt: skip
    assert not {"day", "from_time", "place", "who"} & set(edit)  # nothing invented
    assert review["day"] == "2026-12-03" and "from_time" not in review
