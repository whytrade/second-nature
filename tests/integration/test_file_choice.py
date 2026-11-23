"""A task that names no file: the system chooses the person's files, end to end
on real Postgres with the fake model.

* the right notes (and small reference files) reach the runner fenced, the
  result carries the "From …" line code wrote from what was read, and the run
  records what it used;
* nothing fitting, or a match that cannot be read, is said plainly;
* a run reads its own project's files; the workspace Inbox's only when none
  of them fits (or its words name one), another project's and another
  workspace's never;
* when code is not sure, one short model call picks ids from the index, and
  code keeps only ids that are in it;
* a send-back about the files ("wrong week") is told apart from one about the
  writing, and the next run leaves the wrong file out.
"""

from __future__ import annotations

import io
import re

import pytest

from backend import db, engine, llm, worker
from backend.engine import inputs
from backend.engine.projects import create_project
from backend.engine.proposals import resolve_proposal
from backend.packs.artifacts import store_file
from backend.priors import skills
from backend.runner_ai import fake as runner_fake
from backend.sources_ai import fake as sources_fake

from .engine_support import checkpoints, pending

NOTES = {
    "ClientA/week5-notes.md": b"# Week 5\nKickoff call went well. Logo approved.\n",
    "ClientA/week6-notes.md": b"# Week 6\nLaunch moved to Friday. Copy still with legal.\n",
    "ClientB/week6-notes.md": b"# Week 6\nBudget cut by a third.\n",
    "clients.csv": b"name,contact,tone\nClient A,Ana,warm\nClient B,Ben,formal\n",
    "style.md": b"How we write updates\nThree short lines, first names, no jargon.\n",
    "invoices/2025-10.csv": b"date,amount\n2025-10-02,1200\n",
}


@pytest.fixture
def seen(monkeypatch):
    """Every user message the runner and the file picker are given."""
    out: dict[str, list[str]] = {"runner_ai": [], "sources_ai": []}

    def spy(app, real):
        def handle(req):
            out[app].append(req.last_user)
            return real(req)

        return handle

    monkeypatch.setitem(llm._fake_handlers, "runner_ai", spy("runner_ai", runner_fake.handle))
    monkeypatch.setitem(llm._fake_handlers, "sources_ai", spy("sources_ai", sources_fake.handle))
    return out


@pytest.fixture
def a(make_tenant):
    return make_tenant("Acme")


def project(session, name="Client work"):
    with db.tenant_conn(session) as conn:
        return create_project(conn, name=name)


def drop(session, proj, files: dict[str, bytes]) -> dict[str, dict]:
    out = {}
    for rel, body in files.items():
        with db.tenant_conn(session) as conn:
            out[rel] = store_file(
                conn, name=rel.rsplit("/", 1)[-1], origin="dropped", src=io.BytesIO(body),
                relative_path=rel, project_id=proj["id"] if proj else None,
                meta={"source": "intake", "relative_path": rel},
            )  # fmt: skip
    return out


def add_task(session, proj, title, **spec):
    with db.tenant_conn(session) as conn:
        return engine.insert_task(conn, project_id=proj["id"], title=title, kind="build",
                                  stage="run", spec={"instructions": title, **spec})  # fmt: skip


def review_gate(session, task_id) -> dict:
    [p] = [p for p in pending(session, task_id) if (p["signature"] or "").startswith("gate:review:")]
    return p


def fenced(msg: str) -> list[str]:
    return re.findall(r"^<<<UNTRUSTED id=\w+ source=file:(.*?)>>>$", msg, re.MULTILINE)


def run_note(session, task_id) -> dict:
    [cp] = [c for c in checkpoints(session, task_id) if c["kind"] == "note" and c["run_id"]][-1:]
    return cp


def llm_apps(session) -> list[str]:
    with db.tenant_conn(session) as conn:
        return [r["app"] for r in db.query(conn, "SELECT app FROM llm_calls ORDER BY created_at")]


def test_a_task_that_names_no_file_gets_the_right_notes_and_says_so(a, seen):
    proj = project(a)
    drop(a, proj, NOTES)
    t = add_task(a, proj, "Write this week's update for Client A")
    worker.tick()

    msg = seen["runner_ai"][-1]
    assert fenced(msg) == ["ClientA/week6-notes.md", "style.md", "clients.csv"]
    assert "Launch moved to Friday" in msg  # this week's notes, fenced as data
    assert "Kickoff call" not in msg and "Budget cut" not in msg and "1200" not in msg
    assert "sources_ai" not in llm_apps(a)  # code was sure: no model call to choose

    gate = review_gate(a, t["id"])
    line = "From ClientA/week6-notes.md, style.md and clients.csv"
    assert gate["payload"]["used"] == line and gate["payload"]["chosen"] == "matched"
    assert "Launch moved to Friday" in gate["body"]  # the draft rests on them
    # recorded on the run: which files, the line, and how they were chosen
    note = run_note(a, t["id"])
    assert note["data"]["used"] == line and note["data"]["chosen"] == "matched"
    assert [f["name"] for f in note["data"]["files"]] == [
        "ClientA/week6-notes.md", "style.md", "clients.csv"]  # fmt: skip


def test_wrong_week_is_told_apart_and_the_next_run_leaves_that_file_out(a, seen):
    proj = project(a)
    files = drop(a, proj, NOTES)
    t = add_task(a, proj, "Write this week's update for Client A")
    worker.tick()
    first = review_gate(a, t["id"])
    with db.tenant_conn(a) as conn:
        resolve_proposal(conn, a, first["id"], "reject", note="Wrong week")
        spec = db.query_one(conn, "SELECT spec FROM tasks WHERE id = %s", (t["id"],))["spec"]
        sent = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s", (first["id"],))
    answer = spec["answers"][-1]
    assert answer["about"] == "files"
    assert answer["wrong_files"] == [str(files["ClientA/week6-notes.md"]["id"])]
    rejected = [c for c in checkpoints(a, t["id"]) if c["kind"] == "rejected"][-1]
    assert rejected["data"]["about"] == "files"
    # not a correction of the writing: it never counts against how this job is done
    assert not skills.revised(sent) and skills.revision(sent) is None
    assert skills.revised({**sent, "decision_note": "Too long, use first names"})

    worker.tick()
    msg = seen["runner_ai"][-1]
    assert "ClientA/week5-notes.md" in fenced(msg) and "ClientA/week6-notes.md" not in fenced(msg)
    again = review_gate(a, t["id"])
    assert again["payload"]["used"].startswith("From week5-notes.md")


def test_nothing_fitting_is_said_plainly_and_the_model_is_told(a, seen):
    proj = project(a)
    drop(a, proj, {"invoices/2025-10.csv": NOTES["invoices/2025-10.csv"]})
    t = add_task(a, proj, "Write this week's update for Client C")
    worker.tick()
    assert seen["sources_ai"], "code was not sure: the model was asked once"
    msg = seen["runner_ai"][-1]
    assert not fenced(msg) and "FILES: none." in msg and "Do not invent" in msg
    gate = review_gate(a, t["id"])
    assert gate["payload"]["used"] == "No file fit this; none was used"
    assert gate["payload"]["files"] == [] and gate["payload"]["chosen"] == "none"
    assert run_note(a, t["id"])["summary"] == "No file fit this; none was used"


def test_a_task_that_asks_for_no_material_says_nothing_about_files(a, seen):
    proj = project(a)
    drop(a, proj, {"invoices/2025-10.csv": NOTES["invoices/2025-10.csv"]})
    t = add_task(a, proj, "Name three colours for the logo")
    worker.tick()
    gate = review_gate(a, t["id"])
    assert "used" not in gate["payload"] and "FILES" not in seen["runner_ai"][-1]
    assert not seen["sources_ai"]


def test_a_note_that_only_mentions_who_a_task_names_is_not_given_to_it(a, seen):
    proj = project(a)
    drop(a, proj, {"Untitled.txt": b"ask Theo about the music\npick up cards\n"})
    t = add_task(a, proj, "Write an email to Theo asking whether the score licence covers paid social")
    worker.tick()
    gate = review_gate(a, t["id"])
    assert "used" not in gate["payload"] and "FILES" not in seen["runner_ai"][-1]


def test_a_match_that_cannot_be_read_is_named_not_skipped(a, seen):
    proj = project(a)
    drop(a, proj, {"ClientA/week6-report.pdf": b"%PDF-1.4 binary"})
    t = add_task(a, proj, "Write the week 6 update for Client A")
    worker.tick()
    not_read = "Not read: ClientA/week6-report.pdf (a pdf file; only files that are text are read)."
    assert not_read in seen["runner_ai"][-1]
    gate = review_gate(a, t["id"])
    assert gate["body"].endswith(not_read)
    assert gate["payload"]["used"] == "" and gate["payload"]["files"][0]["read"] is False


def test_workspace_files_when_the_project_has_none_and_never_another_workspaces(two_tenants, seen):
    a, b = two_tenants
    drop(a, None, {"ClientA/week6-notes.md": b"Ours: launch moved to Friday."})
    theirs = drop(b, None, {"ClientA/week7-notes.md": b"Globex payroll numbers"})
    empty = project(a, "Empty")
    t = add_task(a, empty, "Write the latest update for Client A")
    with db.tenant_conn(a) as conn:
        ids = {e.id for e in inputs.index(conn, t)}
        assert str(theirs["ClientA/week7-notes.md"]["id"]) not in ids
        # an id from another workspace is simply not found
        got = inputs.read_sources(conn, {**t, "spec": {"sources": [
            str(theirs["ClientA/week7-notes.md"]["id"])]}})  # fmt: skip
        assert got.read == [] and "no longer among this workspace's files" in got.not_read()
    worker.tick()
    msg = seen["runner_ai"][-1]
    assert fenced(msg) == ["ClientA/week6-notes.md"] and "Ours: launch moved" in msg
    assert "Globex" not in msg
    assert review_gate(a, t["id"])["payload"]["used"] == "From week6-notes.md"


def test_a_run_reads_its_own_projects_files_and_the_inbox_only_when_none_fits(a, seen):
    site, shop = project(a, "Site"), project(a, "Shop")
    drop(a, site, {"ClientA/week6-notes.md": b"Site: hero copy moved to Friday.\n"})
    drop(a, None, {"ClientA/week5-notes.md": b"Inbox: kickoff notes.\n",
                   "invoices/2025-10.csv": NOTES["invoices/2025-10.csv"]})  # fmt: skip
    drop(a, shop, {"ClientA/week7-notes.md": b"Shop: new stock list.\n"})
    # its own project's notes, though newer ones (week 7) sit in another project
    t = add_task(a, site, "Write the latest update for Client A")
    with db.tenant_conn(a) as conn:
        names = {e.name for e in inputs.index(conn, t)}
    assert names == {"ClientA/week6-notes.md"}
    worker.tick()
    msg = seen["runner_ai"][-1]
    assert fenced(msg) == ["ClientA/week6-notes.md"] and "Shop:" not in msg and "Inbox:" not in msg
    # a project with nothing that fits: the Inbox's, never the other project's
    empty = project(a, "Brand")
    t2 = add_task(a, empty, "Write the latest update for Client A")
    worker.tick()
    msg = seen["runner_ai"][-1]
    assert fenced(msg) == ["ClientA/week5-notes.md"] and "Shop:" not in msg and "Site:" not in msg
    assert review_gate(a, t2["id"])["payload"]["used"] == "From week5-notes.md"


def test_when_code_is_not_sure_a_model_picks_ids_from_the_index_only(a, seen, monkeypatch):
    proj = project(a)
    drop(a, proj, {"notes.md": b"Kickoff with the bakery\nOrder 40 loaves for Friday.\n",
                   "misc.txt": b"Parking is behind the shop.\n"})  # fmt: skip
    asked: list[str] = []

    def picker(req):
        asked.append(req.last_user)
        [mine] = re.findall(r"^(F\d+) \| notes\.md", req.last_user, re.MULTILINE)
        return {"ids": ["F99", mine, mine, "../etc/passwd"]}

    monkeypatch.setitem(llm._fake_handlers, "sources_ai", picker)
    t = add_task(a, proj, "Write this week's update for the bakery")
    worker.tick()

    [msg] = asked
    nonce = re.search(r"between id=(\w+) markers", msg).group(1)
    assert f"<<<UNTRUSTED id={nonce} source=index>>>" in msg and f"<<<END_UNTRUSTED id={nonce}>>>" in msg
    assert "Kickoff with the bakery" in msg  # the first line, as data
    assert "Order 40 loaves" not in msg  # never the content
    assert fenced(seen["runner_ai"][-1]) == ["notes.md"]  # the unknown and repeated ids dropped
    gate = review_gate(a, t["id"])
    assert gate["payload"]["used"] == "From notes.md" and gate["payload"]["chosen"] == "model"
    assert llm_apps(a).count("sources_ai") == 1


def test_chosen_files_keep_the_reading_caps(a, seen):
    proj = project(a)
    drop(a, proj, {f"ClientA/week{i}-notes.md": (f"Week {i}. " * 900).encode() for i in range(1, 9)})
    t = add_task(a, proj, "Summarise all the notes for Client A")
    with db.tenant_conn(a) as conn:
        got = inputs.read_sources(conn, t)
    assert len(got.sources) == inputs.MAX_SOURCES
    assert sum(len(s.text or "") for s in got.read) <= inputs.MAX_TOTAL_CHARS
    assert all(len(s.text or "") <= inputs.MAX_SOURCE_CHARS for s in got.read)
    assert got.unread and got.unread[-1].problem == "the reading limit for one step was reached"
    assert got.read[0].name == "ClientA/week8-notes.md"  # newest first
