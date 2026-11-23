"""Plan edits retitle tasks (and the rewrite is not a correction of its own);
answering the planner's question revises a pending plan, or reaches the
accepted plan's tasks."""

from __future__ import annotations

import copy

import pytest

from backend import db, packs, tools

MEDIA = ["media.probe", "media.transcode", "media.thumbnail"]


@pytest.fixture
def with_media(monkeypatch):
    tools.load_all()
    base = packs.tools_for
    monkeypatch.setattr(packs, "tools_for", lambda conn: sorted(set(base(conn)) | set(MEDIA)))


def _media_plan(client) -> tuple[str, dict]:
    r = client.post("/api/projects", json={"name": "Reel", "goal": "Transcode the launch video"})
    body = r.json()
    return body["project"]["id"], body["proposal"]


def _transcode(plan: dict) -> tuple[int, int, dict]:
    for mi, m in enumerate(plan["milestones"]):
        for ti, t in enumerate(m["tasks"]):
            if (t.get("spec") or {}).get("tool") == "media.transcode":
                return mi, ti, t
    raise AssertionError("no transcode task")


def _titles(two_tenants, pid) -> list[str]:
    with db.tenant_conn(two_tenants[0]) as conn:
        return [r["title"] for r in db.query(
            conn, "SELECT title FROM tasks WHERE project_id = %s ORDER BY seq", (pid,))]  # fmt: skip


def _corrections(two_tenants) -> list[str]:
    with db.tenant_conn(two_tenants[0]) as conn:
        return [r["signature"] for r in db.query(conn, "SELECT signature FROM corrections")]


@pytest.mark.parametrize("client_retitles", [False, True])
def test_edited_arg_retitles_on_accept_without_a_title_correction(
    client, two_tenants, with_media, client_retitles
):
    pid, prop = _media_plan(client)
    final = copy.deepcopy(prop["payload"])
    mi, ti, t = _transcode(final)
    assert "1080p" in t["title"]
    t["spec"]["args"]["height"] = 720
    if client_retitles:  # a client that already rewrote the title itself
        t["title"] = t["title"].replace("1080p", "720p")
    r = client.post(f"/api/proposals/{prop['id']}/resolve",
                    json={"decision": "accept", "final_payload": final})  # fmt: skip
    assert r.status_code == 200, r.text
    titles = _titles(two_tenants, pid)
    assert "Transcode the clip to 720p mp4" in titles and not any("1080p" in x for x in titles)
    sigs = _corrections(two_tenants)
    assert "arg:media.transcode.height=720" in sigs
    assert not [s for s in sigs if s.startswith("edit:")]  # no separate title correction
    view = client.get(f"/api/proposals/{prop['id']}").json()
    assert view["edited"] is True


def test_own_title_is_kept(client, two_tenants, with_media):
    pid, prop = _media_plan(client)
    final = copy.deepcopy(prop["payload"])
    _, _, t = _transcode(final)
    t["spec"]["args"]["height"] = 720
    t["title"] = "Make the small cut"
    client.post(f"/api/proposals/{prop['id']}/resolve",
                json={"decision": "accept", "final_payload": final})  # fmt: skip
    assert "Make the small cut" in _titles(two_tenants, pid)


def _ambiguous(client):
    r = client.post("/api/projects",
                    json={"name": "Launch", "goal": "Launch on the web or the podcast first"})  # fmt: skip
    pid = r.json()["project"]["id"]
    plan = r.json()["proposal"]
    [q] = client.get(f"/api/proposals?project_id={pid}&kind=question").json()["proposals"]
    assert q["payload"]["plan_proposal_id"] == plan["id"]
    return pid, plan, q


def test_answer_while_plan_pending_reproposes_it(client):
    pid, plan, q = _ambiguous(client)
    r = client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "answer", "answer": "B"})
    assert r.status_code == 200, r.text
    [new_id] = r.json()["effects"]["proposal_ids"]
    old = client.get(f"/api/proposals/{plan['id']}").json()
    new = client.get(f"/api/proposals/{new_id}").json()
    assert old["status"] == "superseded" and new["status"] == "pending" and new["kind"] == "plan"
    assert "With your answer" in new["payload"]["milestones"][0]["tasks"][0]["description"]
    assert new["source"]["answers"][0]["label"] == q["options"][1]["label"]
    # no second question about the same thing
    qs = client.get(f"/api/proposals?project_id={pid}&kind=question&status=pending").json()
    assert qs["proposals"] == []
    journal = client.get(f"/api/projects/{pid}").json()["journal"]
    assert any(c["summary"].startswith("Plan revised with your answer") for c in journal)


def test_answer_after_plan_accepted_reaches_its_tasks(client, two_tenants):
    pid, plan, q = _ambiguous(client)
    client.post(f"/api/proposals/{plan['id']}/resolve", json={"decision": "accept"})
    r = client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "answer", "answer": "A"})
    tasks = r.json()["effects"]["tasks"]
    assert tasks
    with db.tenant_conn(two_tenants[0]) as conn:
        specs = [x["spec"] for x in db.query(
            conn, "SELECT spec FROM tasks WHERE project_id = %s", (pid,))]  # fmt: skip
        log = db.query(conn, "SELECT * FROM tool_call_log WHERE tool = 'tasks.add_answer'")
    assert all(s["answers"][-1]["label"] == q["options"][0]["label"] for s in specs)
    assert len(log) == len(specs)
    assert client.get(f"/api/proposals/{plan['id']}").json()["status"] == "accepted"
