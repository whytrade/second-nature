"""iMessage door: fixture chat.db (sqlite, built here) + a fake osascript
runner. Nothing touches a real Mac; the adapter itself is untested on one."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from backend import db, engine
from backend.channels import imessage
from backend.channels.imessage import SEND_SCRIPT, IMessageChannel, IMessageUnavailable


class FakeOsa:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, args, **kw):
        assert isinstance(args, list) and kw.get("check") is False and "shell" not in kw
        self.calls.append(args)
        return SimpleNamespace(returncode=0, stderr=b"")

    @property
    def texts(self) -> list[tuple[str, str]]:
        return [(c[3], c[4]) for c in self.calls]


def _chat_db(path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, style INTEGER);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, handle_id INTEGER,
                              is_from_me INTEGER DEFAULT 0, date INTEGER DEFAULT 0);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        INSERT INTO handle (ROWID, id) VALUES (1, '+15551230001'), (2, 'stranger@x.test');
        INSERT INTO message (text, handle_id) VALUES ('old history, never replayed', 1);
        """
    )
    con.commit()
    return con


def _say(con, handle_rowid: int, text: str, from_me: int = 0) -> None:
    con.execute("INSERT INTO message (text, handle_id, is_from_me) VALUES (?, ?, ?)",
                (text, handle_rowid, from_me))  # fmt: skip
    con.commit()


@pytest.fixture
def door(tmp_path, two_tenants):
    a, _ = two_tenants
    path = tmp_path / "chat.db"
    con = _chat_db(path)
    osa = FakeOsa()
    ch = IMessageChannel({"+1 555 123 0001": a.email}, db_path=path, runner=osa)
    yield ch, con, osa, a
    con.close()


def test_refuses_to_start_unless_enabled_on_macos(monkeypatch):
    monkeypatch.delenv("IMESSAGE_ENABLED", raising=False)
    with pytest.raises(IMessageUnavailable, match="IMESSAGE_ENABLED=1"):
        IMessageChannel.from_env()
    ok, why = imessage.availability(
        {"IMESSAGE_ENABLED": "1", "IMESSAGE_ALLOWED_HANDLES": "+1555"}, platform="linux"
    )
    assert not ok and "needs macOS" in why
    assert imessage.availability(
        {"IMESSAGE_ENABLED": "1", "IMESSAGE_ALLOWED_HANDLES": "+1555"}, platform="darwin"
    ) == (True, "local Messages database + osascript")


def test_parse_allowed_normalises_handles():
    assert imessage.parse_allowed("+1 (555) 123-0001:Owner@X.test, me@iCloud.com") == {
        "+15551230001": "owner@x.test",
        "me@icloud.com": None,
    }


def test_inbound_allowed_handles_only_and_no_replay(door):
    ch, con, osa, a = door
    assert ch.poll_once() == 0  # first start: begins at the newest message
    _say(con, 1, "Research https://example.com")
    _say(con, 2, "let me in")
    _say(con, 1, "talking to myself", from_me=1)
    assert ch.poll_once() == 2
    [(to, text)] = osa.texts
    assert to == "+15551230001" and text.startswith("Queued INBOX-1")
    with db.tenant_conn(a) as conn:
        msg = db.query_one(conn, "SELECT * FROM channel_messages WHERE direction = 'in'")
        assert (
            db.query_one(conn, "SELECT kind FROM tasks WHERE source = 'channel'")["kind"]
            == "research"
        )
    assert msg["meta"]["rowid"] == 2 and msg["sender"] == "+15551230001"
    # a restarted door resumes after the last handled row
    osa2 = FakeOsa()
    again = IMessageChannel(ch.allowed, db_path=ch.db_path, runner=osa2)
    again.poll_once()  # only the stranger's row is re-read, and dropped again
    assert osa2.calls == []
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tasks")["n"] == 1


def test_osascript_gets_text_as_argv_never_as_source(door):
    ch, con, osa, _ = door
    nasty = 'x" & (do shell script "rm -rf ~") & "'
    ch.send("+15551230001", nasty)
    [args] = osa.calls
    assert args[:3] == ["/usr/bin/osascript", "-e", SEND_SCRIPT] and args[4] == nasty
    assert nasty not in args[2]


def test_plain_text_one_tap_answers(door):
    ch, con, osa, a = door
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        risk = engine.create_proposal(conn, kind="risk", title="Budget may slip",
                                      project_id=inbox["id"])  # fmt: skip
    with db.tenant_conn(a) as conn:
        q = engine.create_proposal(conn, kind="question", title="Which codec?",
                                   project_id=inbox["id"], options=[
                                       {"key": "A", "label": "h264"}, {"key": "B", "label": "vp9"}])  # fmt: skip
    ch.poll_once()
    assert ch.push_pending() == 2
    assert ch.push_pending() == 0  # sent once
    first, second = osa.texts
    assert (
        first[1].startswith("#1 Budget may slip") and "Reply 1 to accept, 2 to reject." in first[1]
    )
    assert second[1].startswith("#2 Which codec?") and "Reply 1 for h264, 2 for vp9." in second[1]
    _say(con, 1, "2")  # bare number → the newest open prompt (#2) → option 2 = vp9 (key B)
    _say(con, 1, "1.1")  # prompt 1, answer 1 = accept
    _say(con, 1, "1.1")  # already decided
    ch.poll_once()
    replies = [t for _, t in osa.texts[2:]]
    assert replies == ["Done: vp9.", "Done: Accept.", "#1 is already decided."]
    with db.tenant_conn(a) as conn:
        st = {
            r["id"]: (r["status"], r["answer"]) for r in db.query(conn, "SELECT * FROM proposals")
        }
    assert st[risk["id"]][0] == "accepted" and st[q["id"]] == ("answered", "B")


def test_unreadable_database_says_full_disk_access(tmp_path, two_tenants):
    ch = IMessageChannel({"+15551230001": two_tenants[0].email}, db_path=tmp_path / "none.db",
                         runner=FakeOsa())  # fmt: skip
    with pytest.raises(IMessageUnavailable, match="Full Disk Access"):
        ch.poll_once()


def test_channels_endpoint(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:secret")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHATS", "111")
    monkeypatch.delenv("IMESSAGE_ENABLED", raising=False)
    out = client.get("/api/channels").json()["channels"]
    by = {c["key"]: c for c in out}
    assert list(by) == ["web", "telegram", "imessage"]
    assert by["web"]["enabled"] and by["telegram"]["enabled"] and by["telegram"]["configured"]
    assert by["imessage"]["enabled"] is False and "IMESSAGE_ENABLED" in by["imessage"]["detail"]
    assert "secret" not in str(out)
    assert set(by["web"]) == {"key", "name", "enabled", "configured", "detail"}
