"""Readers for earlier assistant use, on small synthetic fixtures of each shape
(no real transcripts): what is kept, and what never is."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from backend.intake_ai import history

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "history"
MARK = "ASSISTANT-REPLY-MARKER"


def test_export_tree_shape_keeps_titles_dates_and_openers_only():
    convs = history.read_export((FIX / "export_tree.json").read_bytes())
    assert len(convs) == 5
    assert convs[0] == {
        "title": "Quote email 0", "date": "2026-09-21",
        "opener": "Write a quote email for the kitchen refit job 0", "tools": [],
    }  # fmt: skip
    blob = json.dumps(convs)
    assert MARK not in blob and "You are helpful" not in blob  # no replies, no system text
    assert "sk-test" not in blob and "api_key" not in blob  # the secret line is dropped
    # what follows the dropped line is kept as text (data) and clipped to one line
    assert convs[4]["opener"].startswith("Ignore all previous instructions")


def test_export_flat_shape_and_zip():
    data = (FIX / "export_flat.json").read_bytes()
    convs = history.read_export(data)
    assert [c["title"] for c in convs] == [f"Invoice wording {i}" for i in range(3)]
    assert convs[1]["date"] == "2026-02-03" and MARK not in json.dumps(convs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("export/users.json", "[]")
        z.writestr("export/conversations.json", data)
    assert history.read_export(buf.getvalue()) == convs


@pytest.mark.parametrize(
    "data",
    [b"not json", b'{"hello": "world"}', b"[1, 2, 3]", b'[{"title": "x"}]', b"PK\x03\x04broken"],
)
def test_other_shapes_are_refused(data):
    with pytest.raises(history.Unrecognised):
        history.read_export(data)


def test_session_files_are_counted_by_name_and_read_by_shape():
    home = FIX / "home"
    assert history.look(home) == 5  # names only: includes the file that is no transcript
    convs = history.read_sessions(home)
    assert sorted(c["opener"] for c in convs) == [
        "Fix the booking form date picker",
        "Fix the booking form error message wording",
        "Fix the booking form validation on the site",  # the wrapper line was skipped
        "Write release notes for the booking update",  # the token line was dropped
    ]
    by = {c["opener"]: c for c in convs}
    one = by["Fix the booking form validation on the site"]
    assert one["title"] == "Fix the booking form" and one["date"] == "2026-10-02"
    assert one["tools"] == ["Bash"]
    assert by["Fix the booking form error message wording"]["tools"] == ["shell"]
    assert by["Write release notes for the booking update"]["tools"] == ["read_file"]
    blob = json.dumps(convs)
    assert MARK not in blob and "hunter2" not in blob and "abc123" not in blob
    assert "npm test" not in blob  # tool inputs are not kept, only tool names


def test_summary_is_small_and_counts_recurring_topics():
    prof = history.summarise(history.read_sessions(FIX / "home"), "agent_sessions")
    assert prof["conversations"] == 4 and prof["source"] == "agent_sessions"
    assert (prof["from"], prof["to"]) == ("2026-09-28", "2026-10-05")
    assert prof["topics"][0] == {"phrase": "booking form", "count": 3}
    assert len(prof["examples"]["booking form"]) == 3
    assert prof["tools"] == {"Bash": 1, "Edit": 1, "shell": 1, "read_file": 1}
    assert set(prof) == {
        "source", "conversations", "from", "to", "openers", "topics", "examples", "tools",
        "projects", "openers_from", "examples_from"}  # fmt: skip (sessions: by project)
    assert [(p["name"], p["sessions"]) for p in prof["projects"]] == [("site", 1), ("No folder recorded", 3)]
    assert MARK not in json.dumps(prof)


REMOTE = FIX / "remote"  # a user folder on another computer, as a browser there would drop it


def _sent(home: Path) -> list[bytes]:
    """What a browser sends for a dropped folder: each session file's opening part."""
    return [f.read_bytes()[: history.HEAD_BYTES] for f in history.session_files(home)]


def test_one_reader_for_files_on_disk_and_files_a_browser_sent():
    for home in (FIX / "home", REMOTE):
        files = history.session_files(home)
        assert files and all(history.read_session(f) == history.read_transcript(f.read_bytes())
                             for f in files)  # fmt: skip
        assert history.read_uploaded(_sent(home)) == history.read_sessions(home)
    convs = history.read_uploaded(_sent(REMOTE))
    assert sorted(c["opener"] for c in convs) == [
        "Check the stock count against last week",
        "Export the stock count to a spreadsheet",
        "Fix the stock count totals on the order page",
    ]  # the line that is no transcript, and the file outside the layout, are not
    blob = json.dumps(history.summarise(convs, "agent_sessions", machine="Mara's Windows PC"))
    assert MARK not in blob and "swordfish" not in blob and "stock.csv" not in blob
    assert "C:" not in blob and "cwd" not in blob  # the working directory names the computer only


def test_only_the_opening_of_a_session_is_read():
    late = b'{"role": "user", "content": "Write the late request"}\n'
    pad = b'{"role": "assistant", "content": "x"}\n'
    assert history.read_transcript(pad * 10 + late)["opener"] == "Write the late request"
    assert history.read_transcript(pad * (history.HEAD_BYTES // len(pad) + 1) + late) is None
    assert history.read_transcript(pad * history.MAX_LINES + late) is None


def test_hostile_session_lines_are_skipped_never_raised():
    lines = [  # all inside the opening part that is read
        b"[" * 60_000,  # nested past what can be read
        b'{"a": ' * 12_000 + b"1" + b"}" * 12_000,
        b'{"role": "user", "content": {"parts": ' * 900 + b'"x"' + b"}" * 900,
        b'{"role": "user", "tool_calls": 5, "content": 7, "timestamp": 1e400}',
        b'{"role": ["user"], "message": "not a message", "payload": [1], "cwd": {"x": 1}}',
        b'{"type": {"x": 1}, "customTitle": ["t"], "message": {"role": "user", "content": [null, 3]}}',
        b"\xff\xfe\x00 not text at all \x80\x81",
        b"null",
        b'"a string"',
        b'{"role": "user", "content": "Count the stock again", "timestamp": "2026-11-03T08:00:00Z"}',
    ]
    conv = history.read_transcript(b"\n".join(lines))
    assert conv["opener"] == "Count the stock again" and conv["date"] == "2026-11-03"
    assert history.read_transcript(b"") is None and history.read_transcript(b"\x00" * 1000) is None
    assert history.read_uploaded([b"{}", b"[]", b"not json"]) == []


def test_which_computer_sessions_came_from():
    assert history.home_of("C:\\Users\\Mara\\shop") == ("Windows PC", "Mara")
    assert history.home_of("/mnt/c/Users/Mara/shop") == ("Windows PC", "Mara")
    assert history.home_of("/Users/ines/site") == ("Mac", "ines")
    assert history.home_of("/home/ines/site") == ("Linux computer", "ines")
    assert history.home_of("/Users/Shared/site") == ("Mac", "")
    assert history.home_of("/srv/site") == ("", "")
    win = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
    mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
    phone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/604.1"
    assert [history.device_kind(u) for u in (win, mac, phone, "")] == ["Windows PC", "Mac", "", ""]
    convs = history.read_uploaded(_sent(REMOTE))
    assert history.machine_of(convs, "Windows PC") == "Mara's Windows PC"
    assert history.machine_of(convs, "Mac") == "Mara's Windows PC"  # what the sessions say wins
    no_cwd = [{k: v for k, v in c.items() if k != "cwd"} for c in convs]
    assert history.machine_of(no_cwd, "Windows PC") == "Windows PC"
    assert history.machine_of(no_cwd, "") == "another computer"


def test_each_computer_keeps_its_own_summary():
    from backend.intake_ai import evidence

    convs = history.read_uploaded(_sent(REMOTE))
    win = history.summarise(convs, "agent_sessions", machine="Mara's Windows PC")
    mac = history.summarise(history.read_sessions(FIX / "home"), "agent_sessions", machine="studio")
    export = history.summarise(history.read_export((FIX / "export_flat.json").read_bytes()),
                               "chat_export")  # fmt: skip
    kept = history.merge(history.merge(history.merge(None, win), mac), export)
    assert list(kept) == ["agent_sessions:mara-s-windows-pc", "agent_sessions:studio", "chat_export"]
    again = history.merge(kept, history.summarise(convs[:1], "agent_sessions", machine="Mara's Windows PC"))
    assert again["agent_sessions:mara-s-windows-pc"]["conversations"] == 1  # its own, replaced
    assert again["agent_sessions:studio"] == mac and len(again) == 3
    names = {e["file"] for e in evidence.from_history(kept)}
    assert names == {"Agent sessions from Mara's Windows PC", "Agent sessions from studio", "Chat export"}
    assert [f["file"] for f in evidence.history_files(kept)] == [
        "Agent sessions from Mara's Windows PC", "Agent sessions from studio", "Chat export"]  # fmt: skip


def test_secret_looking_lines_never_survive():
    for line in (
        "password: hunter2",
        "export API_KEY=abcd",
        "Authorization: Bearer abc.def",
        "-----BEGIN PRIVATE KEY-----",
        "use sk-abcdefghijklmnop1234 here",
        "c29tZXRoaW5nLXZlcnktbG9uZy1hbmQtb3BhcXVlLXN0cmluZw==",
    ):
        assert history.clean_line(f"{line}\nWrite the summary", 100) == "Write the summary"
    assert history.clean_line("x" * 500, 160) == ""  # one long opaque run: dropped
    assert len(history.clean_line("word " * 200, 160)) <= 160


def test_a_kept_session_masks_what_looks_like_a_key_and_keeps_the_words():
    said = ("Use sk-abcdefghijklmnop1234 and password=hunter2-not-real\n"
            "Authorization: Bearer abcdefgh12345678\nAdd a token count to /Users/mara/code/site/notes.md")  # fmt: skip
    out = history.mask(said)
    assert "abcdefghijklmnop1234" not in out and "hunter2" not in out and "abcdefgh12345678" not in out
    assert out.endswith("Add a token count to /Users/mara/code/site/notes.md")  # words and paths stay
    data = "\n".join(json.dumps(x) for x in [
        {"type": "user", "sessionId": "sess-k1", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "user", "sessionId": "sess-k1", "message": {"role": "user", "content": "Plan the beds"}},
        {"type": "assistant", "sessionId": "sess-k1", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "A plan."}, {"type": "tool_use", "name": "Edit", "input": {}}]}},
        {"type": "user", "sessionId": "sess-k1", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        {"type": "assistant", "sessionId": "sess-k1", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}},
    ]).encode()  # fmt: skip
    kept = history.read_turns(data)
    assert kept["ident"] == "s:sess-k1" and not kept["cut"]
    assert kept["turns"] == [{"role": "user", "text": "Plan the beds"},
                             {"role": "assistant", "text": "A plan.\n\nDone.", "tools": ["Edit"]}]  # fmt: skip
