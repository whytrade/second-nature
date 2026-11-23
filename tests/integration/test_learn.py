"""Learning a chore from a person's own session (``backend/engine/learn.py``):
the loop writes what done means and a first skill, has the agent redo the
chore three times per version, judges each try, revises for what was missed,
goes back to the better version when a revision did worse, stops by its rule
and waits for the person. A skill never carries the session's finished
result. Only the person's accept (a proposal, then an audited tool call)
makes a skill the agents use; it is then given to matching runs and said on
the task. Everything can be undone; nothing here passes or skips a gate.
All on the fake provider."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import agent_sessions, auth, db, engine, tools, worker
from backend.distill_ai import skill as sk
from backend.engine import learn
from backend.intake_ai import history
from backend.llm import register_fake
from backend.main import app
from backend.session import Role, Session

REQUEST = (
    "Write the release notes for 2.4 from the changelog below. People read these in the app, so keep it short.\n\n"
    "- New: Export invoices as CSV from the invoice list\n"
    "- New: Filter the dashboard by customer\n"
    "- Fixed: Totals rounded twice on multi-currency invoices\n"
    "- Fixed: The date picker forgot the chosen month after saving\n"
    "- Upgrade: Run the database migration before starting 2.4\n"
    "- Internal: Bumped the test runner"
)
DRAFT = "# 2.4\n\n- Export invoices as CSV\n- Filter by customer\n- Totals fix\n- Date picker fix\n- Migration\n- Test runner bump"
RESULT = (
    "# What's new in 2.4\n\n"
    "## New\n- Export invoices as CSV straight from the invoice list.\n- Filter the dashboard by customer.\n\n"
    "## Fixed\n- Totals on multi-currency invoices are no longer rounded twice.\n"
    "- The date picker keeps the month you chose after saving.\n\n"
    "## Before you upgrade\n- Run the database migration before starting 2.4."
)
LATER = "Leave out internal changes, nobody using the app cares. And put the upgrade step under its own heading."


def transcript(sid: str, said: list[tuple[str, str, list[str]]], cwd: str = "/home/me/work/releases") -> bytes:
    lines = []
    for i, (role, text, used) in enumerate(said):
        content = text if role == "user" else [{"type": "text", "text": text},
                                               *({"type": "tool_use", "name": u} for u in used)]  # fmt: skip
        lines.append({"type": role, "sessionId": sid, "cwd": cwd, "timestamp": f"2026-11-20T09:{i:02d}:00Z",
                      "message": {"role": role, "content": content}})  # fmt: skip
    return "\n".join(json.dumps(x) for x in lines).encode()


def bring(session: Session, data: bytes) -> str:
    with db.tenant_conn(session) as conn:
        read = history.read_turns(data)
        agent_sessions.keep(conn, [read], key="agent_sessions:studio", machine="studio")
        return str(db.query_one(conn, "SELECT id FROM agent_sessions WHERE ident = %s", (read["ident"],))["id"])


def release_session(session: Session) -> str:
    return bring(session, transcript("rel-24", [
        ("user", REQUEST, []), ("assistant", DRAFT, []), ("user", LATER, []),
        ("assistant", RESULT, []), ("user", "Perfect, thanks.", []), ("assistant", "Glad it works.", []),
    ]))  # fmt: skip


def signed_in(s: Session) -> TestClient:
    c = TestClient(app)
    c.cookies.set(auth.COOKIE, auth.create_session(s.user_id, s.tenant_id))
    return c


def settle(max_steps: int = 200) -> int:
    return worker.learn_tick(max_steps)


@pytest.fixture
def fakes():
    """Each test may swap a handler; the real fake is put back after."""
    from backend.distill_ai import fake

    yield fake
    register_fake("distill", fake.handle)


def _start(client, sid: str) -> dict:
    r = client.post("/api/learn", json={"session_id": sid})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_loop_learns_tries_three_times_revises_and_waits_for_the_person(two_tenants):
    a, b = two_tenants
    c = signed_in(a)
    sid = release_session(a)
    d = _start(c, sid)
    assert d["status"] == "working" and d["opener"] == REQUEST  # the request, word for word
    assert d["result"] == RESULT  # the session's finished result, not the closing line
    assert _start(c, sid)["id"] == d["id"]  # pressing again finds the one already going

    assert settle() > 0
    d = c.get(f"/api/learn/{d['id']}").json()
    assert d["status"] == "waiting" and d["can"]["decide"]
    assert 4 <= len(d["criteria"]) <= 10
    assert any(x.get("check") == {"lacks": "internal"} for x in d["criteria"])  # the person's correction
    v1, v2 = d["versions"][:2]
    assert [t["verdict"] for t in d["tries"][v1["id"]]] == ["close"] * 3
    assert "Before you upgrade" in d["tries"][v1["id"]][0]["divergence"]
    assert "Before you upgrade" in v2["change"] and v2["basis_id"] == v1["id"]
    assert [t["verdict"] for t in d["tries"][v2["id"]]] == ["match"] * 3  # stop: all three match
    assert d["shown_version_id"] == v2["id"] and len(d["versions"]) == 2
    kinds = [x["kind"] for x in d["track"]]
    for k in ("started", "criteria", "version", "tried", "judged", "revised", "waiting"):
        assert k in kinds
    # a try is the runner itself, given only the request and the frozen skill
    out = d["tries"][v2["id"]][0]["output"]
    assert "## Before you upgrade" in out and "test runner" not in out.lower()

    with db.tenant_conn(a) as conn:
        [p] = db.query(conn, "SELECT * FROM proposals WHERE kind = 'skill'")
        assert p["status"] == "pending" and p["payload"]["distillation_id"] == d["id"]
        assert db.query(conn, "SELECT count(*) AS n FROM distill_trials")[0]["n"] == 6
        # not something any list of decisions shows: it is decided beside its tries
        home = engine.views.home(conn)
        assert all(n["proposal"]["kind"] != "skill" for n in home.get("needs_you", []))
    assert signed_in(b).get(f"/api/learn/{d['id']}").status_code == 404  # another workspace sees none of it
    assert signed_in(b).get("/api/learn").json()["items"] == []


def test_no_skill_carries_the_sessions_result(two_tenants, fakes):
    a, _ = two_tenants
    c = signed_in(a)

    def copying(req):
        out = fakes.handle(req)
        if req.system.lstrip().startswith(("WRITE A SKILL", "REVISE A SKILL")):
            lines = [x.strip("- ") for x in RESULT.splitlines() if x.startswith("- ")]
            out["skill"]["steps"] = [*out["skill"]["steps"], *({"do": f"Write: {x}"} for x in lines)]
            out["skill"]["goal"] = RESULT.replace("\n", " ")
        return out

    register_fake("distill", copying)
    d = _start(c, release_session(a))
    settle()
    d = c.get(f"/api/learn/{d['id']}").json()
    allowed = [REQUEST, LATER, "Perfect, thanks."]
    for v in d["versions"]:
        assert not sk.leaks(sk.parse(v["text"]), RESULT, allowed), v["text"]
        assert "straight from the invoice list" not in v["text"]
    assert any(x["kind"] == "kept_out" for x in d["track"])


def test_leak_rule_allows_the_persons_own_words_and_catches_copied_lines():
    body = sk.normalize({"steps": [{"do": "Run the database migration before starting 2.4."},
                                   {"do": "Totals on multi-currency invoices are no longer rounded twice."},
                                   {"do": "Write a section headed “Fixed”."}]}, name="Release notes")  # fmt: skip
    leaked = sk.leaks(body, RESULT, [REQUEST])
    assert leaked == ["Totals on multi-currency invoices are no longer rounded twice."]
    clean, gone = sk.strip_leaks(body, RESULT, [REQUEST])
    assert gone == 1 and [s["do"] for s in clean["steps"]][-1] == "Write a section headed “Fixed”."
    assert sk.parse(sk.render(clean)) == clean  # the text a person edits reads back the same


def test_a_revision_that_does_worse_is_gone_back_from(two_tenants, fakes):
    a, _ = two_tenants
    c = signed_in(a)

    def worse(req):
        out = fakes.handle(req)
        if req.system.lstrip().startswith("REVISE A SKILL"):
            out["skill"]["steps"] = [{"do": "Write it however seems right."}]
            out["change"] = "Simplified the steps."
        return out

    register_fake("distill", worse)
    d = _start(c, release_session(a))
    settle()
    d = c.get(f"/api/learn/{d['id']}").json()
    v1, v2 = d["versions"][:2]
    assert v2["worse"] and d["shown_version_id"] == v1["id"]
    assert any(x["kind"] == "reverted" for x in d["track"])
    assert len(d["versions"]) >= 3 and d["versions"][2]["basis_id"] == v1["id"]  # revised from the better one
    assert d["status"] == "waiting" and len(d["versions"]) <= learn.MAX_ROUNDS


def test_the_stop_rule_is_bounded_when_it_never_matches(two_tenants, fakes):
    a, _ = two_tenants
    c = signed_in(a)

    def never(req):
        out = fakes.handle(req)
        if req.system.lstrip().startswith("COMPARE ONE TRY"):
            out.update(verdict="miss", divergence="It reads differently.")
        return out

    register_fake("distill", never)
    d = _start(c, release_session(a))
    settle()
    d = c.get(f"/api/learn/{d['id']}").json()
    assert d["status"] == "waiting" and len(d["versions"]) <= learn.MAX_ROUNDS
    assert d["line"].startswith(("Still differs", "Stopped getting closer"))


def _waiting(a: Session) -> tuple[TestClient, dict]:
    c = signed_in(a)
    d = _start(c, release_session(a))
    settle()
    return c, c.get(f"/api/learn/{d['id']}").json()


def test_accept_is_the_persons_through_the_proposal_and_audited_then_used_on_matching_work(two_tenants):
    a, _ = two_tenants
    c, d = _waiting(a)
    with db.tenant_conn(a) as conn:  # nobody but a person: not the worker, not an outside agent
        with pytest.raises(tools.GateDenied):
            tools.call("learn.accept", {"distillation_id": d["id"]}, conn=conn, session=Session.system(a.tenant_id))
    out = c.post(f"/api/learn/{d['id']}/accept").json()
    assert out["status"] == "accepted" and out["accepted_version_id"] == d["shown_version_id"]
    with db.tenant_conn(a) as conn:
        [p] = db.query(conn, "SELECT * FROM proposals WHERE kind = 'skill'")
        assert p["status"] == "accepted" and p["decided_by_user_id"] == a.user_id
        [log] = db.query(conn, "SELECT * FROM tool_call_log WHERE tool = 'learn.accept' AND status = 'ok'")
        assert log["status"] == "ok" and log["proposal_id"] == p["id"] and log["user_id"] == a.user_id

        inbox = engine.default_inbox_project(conn)
        task = engine.create_task(conn, project_id=inbox["id"], title="Release notes for 2.5", kind="chore",
                                  spec={"instructions": "Release notes for 2.5:\n- New: Dark mode\n- Fixed: Slow search"},
                                  gate_policy={"plan": False})  # fmt: skip
    worker.tick()
    with db.tenant_conn(a) as conn:
        cps = db.query(conn, "SELECT kind, summary, data FROM checkpoints WHERE task_id = %s ORDER BY seq", (task["id"],))
        started = next(x for x in cps if x["kind"] == "started")
        assert started["data"]["learned"] == d["id"]
        assert any(x["summary"] == f"Used: {out['name']}" for x in cps)  # said on the task, as a fact
        review = db.query_one(conn, "SELECT * FROM proposals WHERE task_id = %s AND status = 'pending'", (task["id"],))
        assert review is not None  # the result still waits for the person's review: nothing passed a gate
        assert "## Fixed" in json.dumps(review["payload"])  # the run followed the skill
    card = next(x for x in c.get("/api/learn").json()["skills"] if x["id"] == d["id"])
    assert card["used"][0]["task_id"] == str(task["id"]) and card["steps"]


def test_send_back_words_make_the_next_version_follow_them(two_tenants):
    a, _ = two_tenants
    c, d = _waiting(a)
    words = "Put the Before you upgrade part first, people skip the bottom."
    out = c.post(f"/api/learn/{d['id']}/send-back", json={"words": words}).json()
    assert out["status"] == "working"
    settle()
    d2 = c.get(f"/api/learn/{d['id']}").json()
    assert d2["status"] == "waiting"
    new = d2["versions"][-1]
    assert new["instruction"] == words and "first" in new["change"].lower()
    steps = sk.parse(new["text"])["steps"]
    assert "Before you upgrade" in steps[1]["do"]  # right after the heading
    tries = d2["tries"][new["id"]]
    assert tries[0]["output"].index("Before you upgrade") < tries[0]["output"].index("## New")
    assert d2["shown_version_id"] == new["id"]
    with db.tenant_conn(a) as conn:
        ps = db.query(conn, "SELECT status, decision_note FROM proposals WHERE kind = 'skill' ORDER BY created_at")
    assert [p["status"] for p in ps] == ["rejected", "pending"] and ps[0]["decision_note"] == words


def test_everything_can_be_undone(two_tenants):
    a, _ = two_tenants
    c, d = _waiting(a)
    did = d["id"]
    c.post(f"/api/learn/{did}/accept")
    back = c.post(f"/api/learn/{did}/unaccept").json()
    assert back["status"] == "waiting" and back["can"]["decide"] and back["accepted_version_id"] is None
    with db.tenant_conn(a) as conn:
        assert learn.match(conn, {"title": "Release notes for 2.5", "spec": {}}) is None
    gone = c.post(f"/api/learn/{did}/drop").json()
    assert gone["status"] == "dropped" and c.get("/api/learn").json()["dropped"][0]["id"] == did
    again = c.post(f"/api/learn/{did}/restore").json()
    assert again["status"] == "waiting" and again["can"]["decide"]
    c.post(f"/api/learn/{did}/accept")
    assert c.post(f"/api/learn/{did}/drop").json()["status"] == "dropped"  # remove an accepted one
    assert c.post(f"/api/learn/{did}/restore").json()["status"] == "accepted"  # and put it back as it was
    with db.tenant_conn(a) as conn:
        assert learn.match(conn, {"title": "Release notes for 2.5", "spec": {}})["id"] == did


def test_the_person_edits_the_text_and_that_is_what_is_accepted(two_tenants):
    a, _ = two_tenants
    c, d = _waiting(a)
    shown = next(v for v in d["versions"] if v["id"] == d["shown_version_id"])
    text = shown["text"].replace("## Don't", "## Don't\n- Mentioning version numbers in a heading — they change")
    out = c.post(f"/api/learn/{d['id']}/accept", json={"text": text}).json()
    mine = out["versions"][-1]
    assert mine["made_by"] == "person" and out["accepted_version_id"] == mine["id"]
    assert "Mentioning version numbers" in mine["text"]


def test_a_repository_session_whose_repository_is_not_here_says_so(two_tenants):
    a, _ = two_tenants
    c = signed_in(a)
    sid = bring(a, transcript("csv-1", [
        ("user", "Add a CSV export to the invoice tool: a button on the list that downloads what is shown.", []),
        ("assistant", "I'll look at the list view first.", ["Read", "Grep"]),
        ("assistant", "Added an Export CSV button to the invoice list. It downloads the rows shown, with the "
                      "filters applied, as invoices.csv. Tests for the export pass.", ["Edit", "Write", "Bash"]),
    ], cwd="/home/me/code/invoice-tool"))  # fmt: skip
    d = _start(c, sid)
    assert d["kind"] == "repo"
    settle()
    d = c.get(f"/api/learn/{d['id']}").json()
    assert d["status"] == "cannot" and d["reason"].startswith("Can't be tried here")
    assert "invoice-tool" in d["reason"] and d["can"]["decide"]
    assert all(not ts for ts in d["tries"].values())  # nothing pretended


def test_a_change_is_checked_against_a_scratch_copy(tmp_path):
    files = [("app/export.py", "def export():\n    return []\n")]
    good = "--- a/app/export.py\n+++ b/app/export.py\n@@ -1,2 +1,3 @@\n def export():\n     return []\n+# csv\n"
    bad = "--- a/app/export.py\n+++ b/app/export.py\n@@ -1,2 +1,3 @@\n def other():\n     return []\n+# csv\n"
    ok, _ = learn.applies(files, good)
    if ok is None:
        pytest.skip("git is not installed here")
    assert ok is True
    assert learn.applies(files, bad)[0] is False
    assert learn.applies(files, "")[0] is False


def test_nothing_here_gates_and_no_gate_reads_it():
    root = Path(__file__).resolve().parents[2] / "backend"
    for f in [root / "engine" / "gates.py", root / "engine" / "delegate.py", *(root / "policy").glob("*.py"),
              *(root / "delegate_ai").glob("*.py")]:  # fmt: skip
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"\blearn\b|\blearn_views\b|distill", text), f
    for name in ("learn.start", "learn.accept", "learn.send_back", "learn.drop", "learn.restore", "learn.unaccept",
                 "learn.edit", "learn.resume"):  # fmt: skip
        tools.load_all()
        assert tools.get(name).effect not in tools.GATED_EFFECTS


def test_suggestions_are_finished_substantial_sessions_not_learned_from_yet(two_tenants):
    a, _ = two_tenants
    c = signed_in(a)
    sid = release_session(a)
    bring(a, transcript("tiny", [("user", "What time is it in Lisbon?", []), ("assistant", "About 3pm.", [])]))
    got = c.get("/api/learn/suggestions").json()["sessions"]
    assert [s["session_id"] for s in got] == [sid] and got[0]["corrected"] >= 1
    _start(c, sid)
    assert c.get("/api/learn/suggestions").json()["sessions"] == []  # nothing starts unasked; once asked, gone


def test_an_outside_agents_key_cannot_decide_it(two_tenants):
    a, _ = two_tenants
    from backend import access_keys

    assert "learn.accept".startswith(access_keys.PERSON_ONLY_PREFIXES)
    agent = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.OWNER, key_id=a.user_id, key_name="laptop")
    _, d = _waiting(a)
    with db.tenant_conn(a) as conn, pytest.raises(tools.GateDenied):
        tools.call("learn.accept", {"distillation_id": d["id"]}, conn=conn, session=agent)


def test_the_app_never_deletes_what_was_learned(db_ready):
    with db.admin_conn() as conn:
        for table in ("distillations", "distill_versions", "distill_trials", "distill_ledger"):
            r = db.query_one(conn, "SELECT has_table_privilege('app_user', %s, 'DELETE') AS ok", (table,))
            assert r["ok"] is False, table


def test_when_the_repository_is_here_a_try_is_a_patch_checked_against_a_copy(two_tenants):
    import io
    import shutil

    from backend.engine.projects import create_project
    from backend.packs.artifacts import store_file

    if shutil.which("git") is None:
        pytest.skip("git is not installed here")
    a, _ = two_tenants
    c = signed_in(a)
    with db.tenant_conn(a) as conn:
        proj = create_project(conn, name="invoice-tool")
        store_file(conn, name="export.py", origin="dropped", src=io.BytesIO(b"def export(rows):\n    return rows\n"),
                   relative_path="app/export.py", project_id=proj["id"],
                   meta={"source": "intake", "batch": "0123456789abcdef", "relative_path": "app/export.py"})  # fmt: skip
    sid = bring(a, transcript("csv-2", [
        ("user", "Add a CSV export to the invoice tool.", []),
        ("assistant", "Added the export: the list has an Export CSV button that downloads the rows shown, as "
                      "invoices.csv, and its route has a test.", ["Edit", "Bash"]),
    ], cwd="/home/me/code/invoice-tool"))  # fmt: skip
    d = _start(c, sid)
    settle()
    d = c.get(f"/api/learn/{d['id']}").json()
    assert d["status"] == "waiting"
    t = d["tries"][d["versions"][0]["id"]][0]
    assert t["output"].startswith("--- a/app/export.py") and t["applies"] is True
    assert "Nothing was run" in t["checked"]  # said plainly: a patch was checked, nothing executed


def test_nothing_changes_for_runs_while_nothing_is_accepted(two_tenants):
    from backend.runner_ai import agent as runner

    a, _ = two_tenants
    assert runner.system_prompt() == runner.PROMPT and learn.render(None) == ""
    with db.tenant_conn(a) as conn:
        assert learn.match(conn, {"title": "Release notes for 2.5", "spec": {"instructions": "x"}}) is None
        assert learn.render_list(conn) == ""
