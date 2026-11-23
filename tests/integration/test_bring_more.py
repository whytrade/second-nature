"""Bringing more after setup: the same thing twice is kept once and said to be already
here; agent sessions add to what a computer already brought and can be read again, by
computer, project and session; the inbox is listed by what was brought."""

from __future__ import annotations

import json

from backend import db
from backend.engine import projects as projects_mod

from .test_files_intake import upload
from .test_history_import import REMOTE, _device, _texts

AGENT = "/api/files/agent-sessions"


def _session(sid: str, cwd: str, said: list[tuple[str, str]], day: str = "2026-11-26") -> str:
    lines = []
    for i, (role, text) in enumerate(said):
        lines.append({"type": role, "sessionId": sid, "cwd": cwd, "timestamp": f"{day}T09:0{i}:00Z",
                      "message": {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]}})  # fmt: skip
    return "\n".join(json.dumps(x) for x in lines)


def test_a_second_batch_adds_and_each_session_reads_as_who_said_what(two_tenants):
    a, b = two_tenants
    pc = _device(a)
    first = pc.post(AGENT, json={"files": _texts(REMOTE)}).json()
    assert first["added"] == {"new": 3, "grown": 0, "again": 0} and first["read"]["conversations"] == 3
    key = first["key"]

    more = _session("w9", "C:\\Users\\Mara\\shop", [("user", "Reprice the shelf labels"),
                                                     ("assistant", "Done: 14 labels, token: abc123def456")])  # fmt: skip
    second = pc.post(AGENT, json={"files": [*_texts(REMOTE)[:1], more]}).json()
    assert second["added"] == {"new": 1, "grown": 0, "again": 1}  # nothing replaced, nothing doubled
    assert second["read"]["conversations"] == 4

    kept = pc.get(AGENT).json()["computers"]
    assert [(c["name"], c["count"], c["stored"]) for c in kept] == [("Agent sessions from Mara's Windows PC", 4, 4)]
    shop = next(p for p in kept[0]["projects"] if p["name"] == "shop")
    rows = pc.get(f"{AGENT}/list", params={"machine": key, "project": shop["key"]}).json()["sessions"]
    assert rows[0]["opener"] == "Reprice the shelf labels"  # newest first
    one = pc.get(f"{AGENT}/{rows[0]['id']}").json()
    assert [(t["role"], t["text"]) for t in one["turns"]] == [
        ("user", "Reprice the shelf labels"), ("assistant", "Done: 14 labels, token: ••••")]  # fmt: skip
    assert one["machine"] == "Mara's Windows PC" and one["project"] == "shop"

    # a tool's output never shows as something said; another workspace sees none of it
    every = json.dumps([pc.get(f"{AGENT}/{r['id']}").json() for r in rows])
    assert "swordfish" not in every
    other = _device(b)
    assert other.get(f"{AGENT}/{rows[0]['id']}").status_code == 404
    assert other.get(AGENT).json()["computers"] == []


def test_the_same_file_brought_again_is_already_here_wherever_it_went(client, two_tenants):
    a, _ = two_tenants
    files = [("field-notes/notes.md", b"# Beds\nWater twice a week.\n"), ("brief.txt", b"Plan the garden.\n")]
    first = upload(client, files).json()
    assert [f["again"] for f in first["files"]] == [False, False]
    with db.tenant_conn(a) as conn:
        proj = projects_mod.create_project(conn, name="Garden", goal="Spring beds")
    notes = next(f["artifact_id"] for f in first["files"] if f["relative_path"] == "field-notes/notes.md")
    assert client.post("/api/files/move", json={"artifact_ids": [notes], "project_id": str(proj["id"])}).json() == {"moved": 1}

    again = upload(client, [*files, ("field-notes/water.md", b"Drip line on beds 1 and 2.\n")]).json()
    by = {f["relative_path"]: f for f in again["files"]}
    assert by["field-notes/notes.md"]["again"] and by["field-notes/notes.md"]["artifact_id"] == notes
    assert by["brief.txt"]["again"] and not by["field-notes/water.md"]["again"]
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM artifacts WHERE kind = 'file'")["n"] == 3

    # the inbox, by what was brought: each folder, then the files brought alone
    tree = client.get("/api/files").json()["tree"]
    inbox = next(n for n in tree if n["kind"] == "inbox")
    assert [(c["group"], c["files"]) for c in inbox["children"] if c["area"] == "brought"] == [
        ("field-notes", 1), ("", 1)]  # fmt: skip
    loose = client.get("/api/files", params={"prefix": "inbox", "group": ""}).json()
    assert [f["name"] for f in loose["files"]] == ["brief.txt"] and loose["total"] == 1


def test_sessions_brought_before_they_were_kept_are_not_lost_to_a_partial_batch(two_tenants):
    from pathlib import Path

    from backend.intake_ai import history

    a, _ = two_tenants
    desk = Path(__file__).resolve().parents[1] / "fixtures" / "history" / "projects" / "desk"
    earlier = history.summarise(history.read_sessions(desk), "agent_sessions", machine="Mac")
    counts = {p["name"]: p["sessions"] for p in earlier["projects"]}
    with db.tenant_conn(a) as conn:  # read before sessions were kept one by one: a summary only
        db.execute(conn, "UPDATE tenants SET onboarding = %s WHERE id = %s",
                   ({"step": "start", "answers": {"history": {"agent_sessions:mac": earlier}}}, a.tenant_id))  # fmt: skip
    mac = _device(a)
    mac.post("/api/app/device", json={"name": "Mac", "kind": "mac"})
    one = _session("d9", "/work/play/dice-sim", [("user", "Add a seed option to the dice roller")])
    r = mac.post(AGENT, json={"files": [one]}).json()
    # it may be one of those counted before (nothing says): counts never shrink nor double
    assert r["added"]["new"] == 1 and r["read"]["conversations"] == earlier["conversations"]
    computer = mac.get(AGENT).json()["computers"][0]
    got = {p["name"]: (p["count"], p["stored"]) for p in computer["projects"]}
    assert got == {n: (c, int(n == "dice-sim")) for n, c in counts.items()}  # the new one can be read
    assert computer["stored"] == 1 and computer["count"] == earlier["conversations"]


def test_a_summary_only_row_is_brought_again_by_one_press_and_keeps_what_was_left_out(
    client, two_tenants, monkeypatch
):
    """The owner's case: rows counted before sessions were kept one by one. On the computer
    that runs the server, Read again (the server reads its own folder: here a fixture
    folder, never a real one); from another computer, the app sends them again. Either way
    each session can then be read, nothing is doubled, and a project left out stays out."""
    from pathlib import Path

    from backend import onboarding
    from backend.intake_ai import history

    a, _ = two_tenants
    fix = Path(__file__).resolve().parents[1] / "fixtures" / "history"
    monkeypatch.setattr(onboarding, "history_home", lambda: fix / "home")
    monkeypatch.setattr(onboarding, "this_machine", lambda: "studio")
    mine = history.summarise(history.read_sessions(fix / "home"), "agent_sessions", machine="studio")
    theirs = history.summarise(history.read_uploaded([t.encode() for t in _texts(REMOTE)]), "agent_sessions",
                               machine="Mara's Windows PC")  # fmt: skip
    with db.tenant_conn(a) as conn:  # summaries only, as before sessions were kept
        db.execute(conn, "UPDATE tenants SET onboarding = %s WHERE id = %s",
                   ({"step": "start", "answers": {"history": {"agent_sessions:studio": mine,
                     "agent_sessions:mara-s-windows-pc": theirs}}}, a.tenant_id))  # fmt: skip
    rows = {c["key"]: c for c in client.get(AGENT).json()["computers"]}
    assert {k: (c["count"], c["stored"]) for k, c in rows.items()} == {
        "agent_sessions:studio": (4, 0), "agent_sessions:mara-s-windows-pc": (3, 0)}  # fmt: skip
    shop = next(p for p in rows["agent_sessions:mara-s-windows-pc"]["projects"] if p["name"] == "shop")
    assert client.post("/api/onboarding/relevant", json={"piece": shop["id"], "relevant": False}).status_code == 200

    # the server's computer: one press reads its own again
    r = client.post("/api/onboarding/history", json={"sessions": True}).json()
    assert r["added"] == {"new": 4, "grown": 0, "again": 0}
    # another computer, in the app: it sends them again (twice: the second adds nothing)
    pc = _device(a)
    assert pc.post(AGENT, json={"files": _texts(REMOTE)}).json()["added"]["new"] == 3
    assert pc.post(AGENT, json={"files": _texts(REMOTE)}).json()["added"] == {"new": 0, "grown": 0, "again": 3}

    rows = {c["key"]: c for c in client.get(AGENT).json()["computers"]}
    assert {k: (c["count"], c["stored"]) for k, c in rows.items()} == {
        "agent_sessions:studio": (4, 4), "agent_sessions:mara-s-windows-pc": (3, 3)}  # fmt: skip
    assert next(p for p in rows["agent_sessions:mara-s-windows-pc"]["projects"] if p["name"] == "shop")["off"]


def test_a_browser_brings_sessions_for_the_row_it_was_pressed_on(two_tenants):
    from backend.intake_ai import history

    a, _ = two_tenants
    old = history.summarise(history.read_uploaded([t.encode() for t in _texts(REMOTE)]), "agent_sessions",
                            machine="DESKTOP-X1")  # fmt: skip
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE tenants SET onboarding = %s WHERE id = %s",
                   ({"step": "start", "answers": {"history": {"agent_sessions:desktop-x1": old}}}, a.tenant_id))  # fmt: skip
    pc = _device(a)  # a browser: it cannot know its computer's name
    r = pc.post(AGENT, params={"for": "agent_sessions:desktop-x1"}, json={"files": _texts(REMOTE)}).json()
    assert r["key"] == "agent_sessions:desktop-x1" and r["added"]["new"] == 3
    assert [(c["key"], c["stored"]) for c in pc.get(AGENT).json()["computers"]] == [("agent_sessions:desktop-x1", 3)]
    # a key that is no computer here names nothing
    other = _session("z9", "C:\\Users\\Mara\\till", [("user", "Count the till")])
    assert pc.post(AGENT, params={"for": "agent_sessions:nowhere"}, json={"files": [other]}).json()["key"] != "agent_sessions:nowhere"
