"""A piece of what was brought is not relevant: the person says so once (on a
place to start, on what they do, or in the list of what was brought), and from
then on code leaves it out of the evidence, what they do, the places to start
and what is compiled — also when more of the same work arrives from another
computer. Their word is kept as theirs; nothing is deleted; switching it back
restores it; work already started is untouched; no model is called while the
workspace row is held. Fake model only."""

from __future__ import annotations

import json
from pathlib import Path

from backend import db
from backend.intake_ai import fake as intake_fake
from backend.llm import register_fake

from .test_history_import import MAC_UA, SESSIONS, WIN_UA, _device, _texts

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "history" / "projects"
DESK, LAPTOP = FIX / "desk", FIX / "laptop"
DICE = "n:dice-sim"


def _answers(session) -> dict:
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT onboarding FROM tenants")["onboarding"]["answers"]


def _spy() -> list[str]:
    seen: list[str] = []

    def handle(req):
        seen.append(req.last_user)
        return intake_fake.handle(req)

    register_fake(intake_fake.APP, handle)
    return seen


def _through_with_desk(two_tenants):
    a, _ = two_tenants
    mac = _device(a, MAC_UA, "192.168.1.30")
    assert mac.post(SESSIONS, json={"files": _texts(DESK)}).status_code == 200
    mac.post("/api/onboarding/key", json={"skip": True})
    mac.post("/api/onboarding/reveal", json={})
    return mac


def test_a_project_left_out_is_read_no_more_on_any_computer_and_comes_back(client, two_tenants):
    a, b = two_tenants
    seen = _spy()
    try:
        _through_with_desk(two_tenants)
        home = client.get("/api/onboarding/brought").json()
        titles = [w["title"] for w in home["wants"]]
        assert titles == ["Take over the 4 requests about “booking flow”", "Take over the 3 requests about “dice odds”"]
        dice_want = home["wants"][1]
        assert dice_want["pieces"] == [{"id": DICE, "name": "dice-sim"}]  # the press names its one piece
        assert {p["name"] for p in home["who"]["pieces"]} == {"harbor-app", "dice-sim"}
        assert home["pieces"] == 2
        src = next(s for s in home["sources"] if s["kind"] == "sessions")
        assert src["name"] == "Agent sessions from Mac" and src["grouped"] is True
        assert [(p["name"], p["count"], p["off"]) for p in src["pieces"]] == [
            ("harbor-app", 4, False), ("dice-sim", 3, False)]  # fmt: skip

        # one started before: it is the person's and stays as it is
        started = client.post("/api/onboarding/start", json={"pick": dice_want["id"]}).json()
        with db.tenant_conn(a) as conn:
            project = db.query_one(conn, "SELECT id, status FROM projects WHERE NOT is_inbox")

        r = client.post("/api/onboarding/relevant", json={"piece": DICE, "relevant": False})
        assert r.status_code == 200, r.text
        home = r.json()
        assert home["status"] == "ready"
        assert not any("dice" in w["title"] for w in home["wants"])
        assert home["who"] is not None and [p["name"] for p in home["who"]["pieces"]] == ["harbor-app"]
        assert not any("dice" in json.dumps(e).lower() for e in home["evidence"])
        assert not any("dice" in f["fact"] for f in home["files"])
        src = next(s for s in home["sources"] if s["kind"] == "sessions")
        assert [(p["name"], p["off"]) for p in src["pieces"]] == [("harbor-app", False), ("dice-sim", True)]
        assert "dice" not in seen[-1].lower()  # the read after it never had it
        said = _answers(a)["not_relevant"]
        assert [s["id"] for s in said] == [DICE] and said[0]["by"] == str(a.user_id) and said[0]["at"]
        # what was compiled from what was brought follows
        fact = next(f for f in client.get("/api/priors").json()["fields"] if f["field"] == "often_asks")
        assert "dice" not in fact["value"]
        # the place started before is untouched: its project and its plan are still there
        with db.tenant_conn(a) as conn:
            assert db.query_one(conn, "SELECT status FROM projects WHERE id = %s", (project["id"],))["status"] == \
                project["status"]  # fmt: skip
            assert db.query_one(conn, "SELECT status FROM proposals WHERE id = %s",
                                (started["proposal_id"],))["status"] == "pending"  # fmt: skip

        # more of the same work from another computer (no repository address there): left out too
        pc = _device(a, WIN_UA)
        assert pc.post(SESSIONS, json={"files": _texts(LAPTOP)}).status_code == 200
        home = client.get("/api/onboarding/brought").json()
        assert not any("dice" in json.dumps(e).lower() for e in home["evidence"])
        assert not any("dice" in w["title"] for w in home["wants"])
        assert "dice" not in seen[-1].lower()
        laptop = next(s for s in home["sources"] if s["name"] == "Agent sessions from Windows PC")
        assert {p["name"]: p["off"] for p in laptop["pieces"]} == {"dice-sim": True, "harbor-app": False}
        assert any("Nov 3, 2026" in e["detail"] for e in home["evidence"])  # its other work counts

        # switched back: it is read again, as it was
        home = client.post("/api/onboarding/relevant", json={"piece": DICE, "relevant": True}).json()
        assert any("dice odds" in e["detail"] for e in home["evidence"])
        assert "dice" in seen[-1].lower()
        assert all(not p["off"] for s in home["sources"] for p in s.get("pieces") or [])
        # (its place to start was started before: it stays started, not offered twice)
        assert not any("dice" in w["title"] for w in home["wants"])
        assert _answers(a)["not_relevant"] == []
        assert client.post("/api/onboarding/relevant", json={"piece": "n:nothing", "relevant": False}).status_code == 422
    finally:
        register_fake(intake_fake.APP, intake_fake.handle)
    with db.tenant_conn(b) as conn:
        assert db.query_one(conn, "SELECT onboarding FROM tenants")["onboarding"] == {}


def test_a_folder_and_the_sessions_of_the_same_work_are_one_piece(client, two_tenants):
    from .test_files_intake import upload

    a, _ = two_tenants
    r = upload(client, [("harbor-app/notes.md", b"- [ ] ship the booking flow\n- [ ] booking flow emails\n"),
                        ("dice-sim/rolls.md", b"- [ ] plot dice odds\n- [ ] dice odds table\n- [x] dice odds\n")])  # fmt: skip
    client.post("/api/onboarding/drop", json={"batches": [r.json()["batch"]]})
    _through_with_desk(two_tenants)
    home = client.get("/api/onboarding/brought").json()
    folders = {s["name"]: s for s in home["sources"] if s["kind"] == "folder"}
    assert set(folders) == {"harbor-app", "dice-sim"} and folders["dice-sim"]["count"] == 1
    assert any(e["id"].startswith("E") and "dice" in e["file"] for e in home["evidence"])

    # the folder's own row: its files and the sessions of the same work both go
    home = client.post("/api/onboarding/relevant",
                       json={"piece": folders["dice-sim"]["piece"]["id"], "relevant": False}).json()  # fmt: skip
    assert not any("dice" in json.dumps(e).lower() for e in home["evidence"])
    assert next(s for s in home["sources"] if s["name"] == "dice-sim")["off"] is True
    sessions = next(s for s in home["sources"] if s["kind"] == "sessions")
    assert {p["name"]: p["off"] for p in sessions["pieces"]}["dice-sim"] is True
    drop = _answers(a)["drop"]
    assert drop["analysis"]["profile"]["files"] == 1  # what is compiled from the drop counts it no more
    with db.tenant_conn(a) as conn:  # nothing deleted
        assert db.query_one(conn, "SELECT count(*) AS n FROM artifacts")["n"] == 2
    home = client.post("/api/onboarding/relevant", json={"piece": DICE, "relevant": True}).json()
    assert any(e["id"].startswith("E") and "dice" in e["file"] for e in home["evidence"])


def test_a_chat_export_topic_can_be_left_out(client, two_tenants):
    from .test_history_import import FIX as HIST

    client.post("/api/onboarding/history/export",
                files={"file": ("c.json", (HIST / "export_tree.json").read_bytes())})  # fmt: skip
    client.post("/api/onboarding/reveal", json={})
    chat = next(s for s in client.get("/api/onboarding/brought").json()["sources"] if s["kind"] == "chat")
    topic = chat["pieces"][0]
    assert topic["name"] == "“quote email”" and topic["unit"] == "request"
    home = client.post("/api/onboarding/relevant", json={"piece": topic["id"], "relevant": False}).json()
    assert not any("quote email" in json.dumps(e).lower() for e in home["evidence"])
    assert not any("quote email" in w["title"].lower() for w in home["wants"])


def test_sessions_read_before_projects_keep_working_until_brought_again(client, two_tenants):
    a, _ = two_tenants
    legacy = {"source": "agent_sessions", "machine": "Mac", "conversations": 9, "from": "2026-09-01",
              "to": "2026-09-30", "openers": ["Plot dice odds for two dice"],
              "topics": [{"phrase": "dice odds", "count": 4}],
              "examples": {"dice odds": ["Plot dice odds for two dice"]}, "tools": {}}  # fmt: skip
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE tenants SET onboarding = %s WHERE id = %s",
                   ({"step": "start", "answers": {"history": {"agent_sessions:mac": legacy}}}, a.tenant_id))  # fmt: skip
    client.post("/api/onboarding/key", json={"skip": True})
    client.post("/api/onboarding/reveal", json={})
    home = client.get("/api/onboarding/brought").json()
    # read as before: its guesses stand, with nothing in them to leave out yet
    assert [w["title"] for w in home["wants"]] == ["Take over the 4 requests about “dice odds”"]
    assert home["wants"][0]["pieces"] == [] and home["pieces"] == 0
    src = home["sources"][0]
    assert src["grouped"] is False and src["pieces"] == [] and src["count"] == 9
    assert client.post("/api/onboarding/relevant", json={"piece": DICE, "relevant": False}).status_code == 422
    # the same computer's sessions brought in again: grouped, and the guess can be left out
    mac = _device(a, MAC_UA, "192.168.1.30")
    assert mac.post(SESSIONS, json={"files": _texts(DESK)}).status_code == 200
    src = client.get("/api/onboarding/brought").json()["sources"][0]
    assert src["grouped"] is True and [p["name"] for p in src["pieces"]] == ["harbor-app", "dice-sim"]


def test_leaving_out_calls_no_model_in_the_request_nor_with_the_row_held(client, two_tenants, monkeypatch):
    import psycopg

    from backend import onboarding
    from backend.priors_ai import fake as priors_fake
    from backend.routers import onboarding as router

    a, _ = two_tenants
    _through_with_desk(two_tenants)
    held: list[str] = []

    def probe(app, real):
        def handle(req):
            with db.admin_conn() as conn:
                try:
                    db.query_one(conn, "SELECT id FROM tenants WHERE id = %s FOR NO KEY UPDATE NOWAIT",
                                 (a.tenant_id,))  # fmt: skip
                except psycopg.errors.LockNotAvailable:
                    held.append(app)
            return real(req)
        return handle

    def calls() -> int:
        with db.tenant_conn(a) as conn:
            return db.query_one(conn, "SELECT count(*) AS n FROM llm_calls WHERE app = 'intake_ai'")["n"]

    # the app's own way: the answer commits with the read wanted, the read runs behind it
    monkeypatch.setattr(router, "READ_INLINE", False)
    started: list = []
    monkeypatch.setattr(onboarding, "behind", lambda s: started.append(s.tenant_id))
    before = calls()
    home = client.post("/api/onboarding/relevant", json={"piece": DICE, "relevant": False}).json()
    assert home["status"] == "reading" and started == [a.tenant_id] and calls() == before
    assert not any("dice" in w["title"] for w in home["wants"])  # gone at once, before the read lands
    register_fake("intake_ai", probe("intake_ai", intake_fake.handle))
    register_fake("priors_ai", probe("priors_ai", priors_fake.handle))
    try:
        onboarding.after_answer(a)  # what the thread runs
        client.post("/api/onboarding/relevant", json={"piece": DICE, "relevant": True})
        onboarding.after_answer(a)
    finally:
        register_fake("intake_ai", intake_fake.handle)
        register_fake("priors_ai", priors_fake.handle)
    assert calls() == before + 2 and held == []
    assert client.get("/api/onboarding/brought").json()["status"] == "ready"
