"""Pieces of what was brought, and the person's word that one is not relevant:
agent sessions grouped by project (no path, no address kept), one identity for
the same work on any computer, and what is left out removed by code before
anything is read, so it can never be cited."""

from __future__ import annotations

import json
from pathlib import Path

from backend.intake_ai import check, evidence, history, relevant

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "history" / "projects"


def _desk() -> dict:
    return history.summarise(history.read_sessions(FIX / "desk"), "agent_sessions", machine="Mac")


def _laptop() -> dict:
    return history.summarise(history.read_sessions(FIX / "laptop"), "agent_sessions", machine="Windows PC")


def _project(prof: dict, name: str) -> dict:
    return next(p for p in prof["projects"] if p["name"] == name)


def test_sessions_are_grouped_by_project_with_names_counts_and_dates_only():
    desk = _desk()
    got = [(p["name"], p["sessions"], p["from"], p["to"]) for p in desk["projects"]]
    # harbor-app/web ran inside harbor-app: one project; the hobby project is its own
    assert got == [("harbor-app", 4, "2026-10-01", "2026-10-08"), ("dice-sim", 3, "2026-09-10", "2026-09-14")]
    harbor, dice = _project(desk, "harbor-app"), _project(desk, "dice-sim")
    assert harbor["id"].startswith("r:") and len(harbor["repo"]) == 12  # a hash of the address
    assert dice["id"] == "n:dice-sim" and "repo" not in dice
    assert harbor["topics"] == {"booking flow": 4} and dice["topics"] == {"dice odds": 3}
    assert desk["openers_from"].count("n:dice-sim") == 3
    blob = json.dumps(desk)
    # never a path, a repository address, a reply or a user folder: a bare folder name
    for gone in ("/work", "play/", "harbor-app/web", "git.example.com", "studio/harbor-app", "ASSISTANT-REPLY"):
        assert gone not in blob, gone
    assert "cwd" not in blob and "remote" not in blob


def test_places_that_are_no_project_and_names_that_are_no_person():
    convs = [
        {"title": "", "date": "2026-10-01", "opener": "Say hello", "tools": [], "cwd": "/Users/ines"},
        {"title": "", "date": "2026-10-02", "opener": "List the folders", "tools": [], "cwd": "/Users/ines/code"},
        {"title": "", "date": "2026-10-03", "opener": "Fix the site", "tools": [], "cwd": "/Users/ines/code/site"},
        {"title": "", "date": "2026-10-04", "opener": "Fix the site menu", "tools": [],
         "cwd": "/Users/ines/code/site/.worktrees/menu"},
        {"title": "", "date": "2026-10-05", "opener": "No folder", "tools": []},
        {"title": "", "date": "2026-10-06", "opener": "Key rotation", "tools": [],
         "cwd": "/srv/c29tZXRoaW5nLXZlcnktbG9uZy1hbmQtb3BhcXVlLXN0cmluZw"},
        {"title": "", "date": "2026-10-07", "opener": "Refresh tokens", "tools": [], "cwd": "/srv/token-service"},
    ]
    projects, _ = history.group(convs, [])
    names = {p["name"]: p["sessions"] for p in projects}
    # "code" only holds projects: a session there is its own, never the parent of "site"
    assert names["site"] == 2 and names["code"] == 1
    assert names["Home folder"] == 1 and names["No folder recorded"] == 1
    assert names["token-service"] == 1  # a word in a name is a name; only a key-like run is hidden
    assert "ines" not in json.dumps(projects)  # the user folder is never a project's name
    opaque = next(p for p in projects if p["name"].startswith("Unnamed folder"))
    assert "c29tZXRo" not in json.dumps(opaque)
    assert [p["id"] for p in projects if p["id"].startswith("~")] == ["~home", "~none"]
    assert history.piece_of({"id": "~home", "name": "Home folder"}) is None  # no piece to leave out


def test_the_same_work_is_one_piece_on_any_computer():
    harbor = history.piece_of(_project(_desk(), "harbor-app"))
    other = history.piece_of(_project(_laptop(), "harbor-app"))  # no address recorded there
    assert other["id"] == "n:harbor-app" and relevant.same(harbor, other)
    assert relevant.repo_id("git@git.example.com:studio/harbor-app.git") == relevant.repo_id(
        "https://git.example.com/Studio/harbor-app") == harbor["repo"]  # fmt: skip
    fork = relevant.work("harbor-app", repo=relevant.repo_id("https://git.example.com/other/harbor-app"))
    assert not relevant.same(harbor, fork)  # both know their repository: not the same one
    assert relevant.same(relevant.work("Dice_Sim"), relevant.work("dice-sim"))
    assert relevant.repo_id("not an address") == "" and relevant.remote_key("C:\\work") == ""


def test_what_is_left_out_is_gone_from_counts_topics_and_lines():
    kept = history.merge(history.merge(None, _desk()), _laptop())
    said = relevant.say([], history.piece_of(_project(_desk(), "dice-sim")), relevant=False, by="u1")
    assert said[0]["by"] == "u1" and said[0]["at"] and said[0]["id"] == "n:dice-sim"
    before = evidence.from_history(kept)
    assert any("dice" in json.dumps(e) for e in before)
    after = evidence.from_history(kept, said)
    assert not any("dice" in json.dumps(e).lower() for e in after)  # on both computers
    assert [e["detail"] for e in after] == [
        "4 requests about “booking flow”", "4 conversations, Oct 1 to Oct 8, 2026",
        "1 conversation, Nov 3, 2026"]  # fmt: skip
    assert [e["id"] for e in after] == ["H1", "H2", "H3"]
    desk = history.counted(kept["agent_sessions:mac"], said)
    assert desk["conversations"] == 4 and desk["left_out"] == 1 and desk["from"] == "2026-10-01"
    # taken back: as it was
    assert relevant.say(said, relevant.work("dice-sim"), relevant=True, by="u1") == []
    assert evidence.from_history(kept, []) == before


def test_a_summary_from_before_projects_is_read_as_it_was():
    legacy = {"agent_sessions": {
        "source": "agent_sessions", "conversations": 4, "from": "2026-09-28", "to": "2026-10-05",
        "openers": ["Fix the booking form validation on the site"],
        "topics": [{"phrase": "booking form", "count": 3}],
        "examples": {"booking form": ["Fix the booking form validation on the site"]},
    }}  # fmt: skip
    said = [{"id": "n:site", "kind": "work", "name": "site", "norm": "site"}]
    assert history.counted(legacy["agent_sessions"], said) == legacy["agent_sessions"]
    items = evidence.from_history(legacy, said)
    assert [e["detail"] for e in items] == ["3 requests about “booking form”", "4 conversations, Sep 28 to Oct 5, 2026"]
    assert all(not e.get("pieces") for e in items)  # nothing in it can be told apart


def test_a_chat_export_topic_is_its_piece():
    prof = history.summarise(history.read_export(
        (FIX.parent / "export_tree.json").read_bytes()), "chat_export")  # fmt: skip
    phrase = prof["topics"][0]["phrase"]
    items = evidence.from_history({"chat_export": prof})
    assert items[0]["pieces"] == [relevant.topic(phrase)]
    said = relevant.say([], relevant.topic(phrase), relevant=False, by=None)
    after = evidence.from_history({"chat_export": prof}, said)
    assert phrase not in json.dumps(after).lower()


def test_a_folder_left_out_is_never_read_and_paths_stay_as_they_were():
    files = [
        {"relative_path": "work/harbor-app/notes.md", "bytes": 40, "text": "- [ ] ship the booking flow\n",
         "piece": relevant.work("harbor-app")},
        {"relative_path": "work/dice-sim/rolls.md", "bytes": 40, "text": "- [ ] plot dice odds\n- [ ] more dice odds\n",
         "piece": relevant.work("dice-sim")},
    ]  # fmt: skip
    full = evidence.build(files)
    assert {e["pieces"][0]["name"] for e in full["evidence"]} == {"harbor-app", "dice-sim"}
    said = relevant.say([], relevant.work("dice-sim"), relevant=False, by=None)
    out = evidence.build(files, said=said)
    assert "dice" not in json.dumps(out)
    # still named as with everything brought: the shared top folder is "work/", not "harbor-app/"
    assert {e["file"] for e in out["evidence"]} <= {"harbor-app/notes.md", "harbor-app/"}


def test_nothing_resting_on_a_piece_left_out_can_be_cited(monkeypatch):
    """Even handed evidence that still carries it, and a model that cites it:
    the item never reaches the prompt and the guess citing it is dropped."""
    from backend.intake_ai import agent

    dice = relevant.work("dice-sim")
    ev = [
        {"id": "H1", "file": "Agent sessions from Mac", "detail": "4 requests about “booking flow”",
         "peek": {"lines": []}, "pieces": [relevant.work("harbor-app")]},
        {"id": "H2", "file": "Agent sessions from Mac", "detail": "3 requests about “dice odds”",
         "peek": {"lines": ["Plot dice odds for two dice"]}, "pieces": [dice]},
    ]  # fmt: skip
    said = relevant.say([], dice, relevant=False, by=None)
    out = check.keep_relevant(
        {"who": {"claim": "Work on two apps", "cites": ["H1", "H2"]},
         "wants": [{"id": "w1", "cites": ["H1"]}, {"id": "w2", "cites": ["H2"]}]},
        {e["id"]: e for e in ev}, said)  # fmt: skip
    assert out["who"] is None and [w["id"] for w in out["wants"]] == ["w1"]
    assert check.rests_on_left_out(["H2"], {e["id"]: e for e in ev}, said)

    seen: list[str] = []

    class Result:
        data = {"who": {"claim": "Dice odds and booking flow", "cites": ["H2"]},
                "wants": [{"title": "Take over the 3 requests about “dice odds”", "cites": ["H2"], "why": "dice odds."},
                          {"title": "Take over the 4 requests about “booking flow”", "cites": ["H1"],
                           "why": "4 requests about the booking flow."}]}  # fmt: skip

    class Model:
        def complete(self, system, user, **kw):
            seen.append(user)
            return Result()

    monkeypatch.setattr(agent, "get_llm", lambda app, conn: Model())
    monkeypatch.setattr(agent, "record_usage", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_can_do", lambda conn: [])
    got = agent.read(None, ev, said=said)
    assert "dice" not in seen[0].lower()  # left out before the prompt was built
    assert got["who"] is None  # it cited an id it was never shown
    assert [w["cites"] for w in got["wants"]] == [["H1"]]
