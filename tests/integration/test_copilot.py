"""Talk to the queue: /copilot/route writes nothing, a spoken decision is a
person's decision (decided_via='voice', note kept, fed to priors + reviewer),
"later" hides without deciding, speech-to-text proxies without storing,
tenant isolation."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from backend import db, engine, worker
from backend.config import settings
from backend.delegate_ai import agent as reviewer
from backend.routers import voice

from .engine_support import client_for, pending

ECHO = {"tool": "_test", "args": {"echo": "hi", "checkpoint": True}}


def _q(s, sql, params=()):
    with db.tenant_conn(s) as conn:
        return db.query(conn, sql, params)


def _counts(s) -> dict:
    [r] = _q(
        s,
        """
        SELECT (SELECT count(*) FROM proposals WHERE status = 'pending') AS pending,
               (SELECT count(*) FROM proposals WHERE snoozed_until IS NOT NULL) AS snoozed,
               (SELECT count(*) FROM checkpoints) AS cps,
               (SELECT count(*) FROM tool_call_log) AS tools,
               (SELECT count(*) FROM tasks) AS tasks,
               (SELECT count(*) FROM corrections) AS corrections,
               (SELECT count(*) FROM llm_calls WHERE app = 'copilot_ai') AS calls
        """,
    )
    return dict(r)


def _queue(s) -> dict:
    with db.tenant_conn(s) as conn:
        b = engine.create_proposal(
            conn, kind="blocker", title="Licensed music track not cleared for the final mix")
        q = engine.create_proposal(
            conn, kind="question", title="Burn captions in, or ship a sidecar file?",
            options=[{"key": "A", "label": "Burn in"}, {"key": "B", "label": "Sidecar .srt"},
                     {"key": "C", "label": "Both"}], leaning="A")  # fmt: skip
        sc = engine.create_proposal(
            conn, kind="scope", title="Add a 6-second bumper for pre-roll",
            payload={"title": "Add a 6-second bumper for pre-roll", "kind": "build"})  # fmt: skip
        f = engine.create_proposal(conn, kind="fact", title="Learned: Writing tone",
                                   payload={"field_id": "00000000-0000-0000-0000-000000000000"})
    return {"blocker": b, "question": q, "scope": sc, "fact": f}


OWNER = ("The licensed music track — that's fine, it's cleared, it's the client's own track… "
         "let's just do the burn-in for captions… that one I don't care about.")  # fmt: skip


def test_route_reads_the_owners_sentence_and_writes_nothing(client, two_tenants):
    a, _ = two_tenants
    items = _queue(a)
    before = _counts(a)
    visible = [str(items[k]["id"]) for k in ("blocker", "question", "scope", "fact")]
    t0 = time.monotonic()
    r = client.post("/api/copilot/route", json={"text": OWNER, "visible": visible,
                                                "focus": str(items["scope"]["id"])})  # fmt: skip
    wall = (time.monotonic() - t0) * 1000
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["source"] == "model" and out["tokens"] > 0 and out["ms"] < 2000
    got = {(i["proposal_id"], i["action"], i["option"]) for i in out["intents"]}
    assert got == {
        (str(items["blocker"]["id"]), "accept", None),
        (str(items["question"]["id"]), "answer", "A"),
        (str(items["scope"]["id"]), "reject", None),
    }
    b = next(i for i in out["intents"] if i["kind"] == "blocker")
    assert b["note"] == "it's the client's own track" and b["needs_confirm"] is False
    assert b["title"].startswith("Licensed music track") and b["heard"].startswith("The licensed")
    q = next(i for i in out["intents"] if i["kind"] == "question")
    assert q["option_label"] == "Burn in"
    sc = next(i for i in out["intents"] if i["kind"] == "scope")
    assert sc["destination"] == "not_doing"
    after = _counts(a)
    assert {k: v for k, v in after.items() if k != "calls"} == {
        k: v for k, v in before.items() if k != "calls"
    }
    assert after["calls"] == before["calls"] + 1  # the model's usage row, nothing else
    print(f"\n/copilot/route wall {wall:.1f} ms (server {out['ms']} ms, fake model)")


def test_route_flags_what_voice_may_not_commit(client, two_tenants):
    a, _ = two_tenants
    items = _queue(a)
    r = client.post("/api/copilot/route", json={
        "text": "the writing tone fact is fine", "visible": [str(items["fact"]["id"])]})  # fmt: skip
    [i] = r.json()["intents"]
    assert i["action"] == "accept" and i["needs_confirm"] is True and "learned fact" in i["why"]


def test_route_drops_foreign_decided_and_unrelated(client, two_tenants):
    a, b = two_tenants
    mine = _queue(a)
    theirs = _queue(b)
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE proposals SET status = 'rejected' WHERE id = %s",
                   (mine["scope"]["id"],))  # fmt: skip
    visible = [str(theirs["blocker"]["id"]), str(mine["scope"]["id"]), str(mine["question"]["id"])]
    out = client.post("/api/copilot/route", json={
        "text": "the music track is fine. the bumper is fine. burn it in.",
        "visible": visible}).json()  # fmt: skip
    # another tenant's item is invisible (RLS); a decided one is gone; the question remains
    assert [(i["proposal_id"], i["action"]) for i in out["intents"]] == [
        (str(mine["question"]["id"]), "answer")
    ]
    nothing = client.post("/api/copilot/route", json={
        "text": "what a lovely morning it is", "visible": visible}).json()  # fmt: skip
    assert nothing["intents"] == []
    empty = client.post("/api/copilot/route", json={"text": "fine", "visible": []}).json()
    assert empty == {"intents": [], "tokens": 0, "ms": empty["ms"], "source": "none"}


def test_route_falls_back_to_the_matcher_when_the_model_fails(client, two_tenants, monkeypatch):
    from backend import llm

    a, _ = two_tenants
    items = _queue(a)

    def broken(req):
        raise llm.LLMError("connection refused")

    monkeypatch.setitem(llm._fake_handlers, "copilot_ai", broken)
    out = client.post("/api/copilot/route", json={
        "text": "the music track is fine", "visible": [str(items["blocker"]["id"])]}).json()  # fmt: skip
    assert out["source"] == "fallback"
    assert [i["action"] for i in out["intents"]] == ["accept"]

    monkeypatch.setitem(llm._fake_handlers, "copilot_ai", lambda req: {"intents": [
        {"id": "i1", "act": "answer", "option": "Z"},  # not an option
        {"id": "i9", "act": "accept"},  # not in context
        {"id": "i1", "act": "explode"},  # not an act
    ]})  # fmt: skip
    out = client.post("/api/copilot/route", json={
        "text": "whatever", "visible": [str(items["question"]["id"])]}).json()  # fmt: skip
    assert out["source"] == "model" and out["intents"] == []


# --- committing: a voice decision is a person's decision -----------------------------------


def test_voice_resolve_records_via_and_note_and_feeds_priors_and_reviewer(client, two_tenants):
    a, _ = two_tenants
    t = client.post("/api/tasks", json={"title": "Echo it", "kind": "ops", "spec": ECHO}).json()
    worker.tick()
    [p] = pending(a, t["id"])
    before = _counts(a)
    r = client.post(f"/api/proposals/{p['id']}/resolve", json={
        "decision": "reject", "note": "it's the client's own track, keep the audio", "via": "voice"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["proposal"]["decided_via"] == "voice"
    [row] = _q(a, "SELECT * FROM proposals WHERE id = %s", (p["id"],))
    assert row["decided_via"] == "voice" and row["decided_by_user_id"] == a.user_id
    assert row["decision_note"] == "it's the client's own track, keep the audio"
    [cp] = _q(a, "SELECT * FROM checkpoints WHERE task_id = %s AND kind = 'rejected'", (t["id"],))
    assert cp["data"]["decided_via"] == "voice" and cp["data"]["note"].startswith("it's the client")
    assert _counts(a)["corrections"] > before["corrections"]  # fed to the priors like a click
    with db.tenant_conn(a) as conn:
        decisions = reviewer._decisions(conn, "ops")
        notes = reviewer.owner_notes(conn, "ops")
        [pred] = db.query(conn, "SELECT * FROM reviewer_predictions WHERE proposal_id = %s",
                          (p["id"],))  # fmt: skip
    assert [d["id"] for d in decisions] == [p["id"]]
    assert "it's the client's own track, keep the audio" in notes["reject"]
    assert pred["actual"] == "reject" and pred["actual_note"].startswith("it's the client")


def test_voice_review_accept_lands_in_done_today_with_the_reason(client, two_tenants):
    a, _ = two_tenants
    t = client.post("/api/tasks", json={"title": "Echo it", "kind": "ops", "spec": ECHO}).json()
    worker.tick()
    [p] = pending(a, t["id"])
    client.post(f"/api/proposals/{p['id']}/resolve",
                json={"decision": "accept", "note": "looks right", "via": "voice"})  # fmt: skip
    q = client.post("/api/proposals", json={"kind": "risk", "title": "Late footage"}).json()
    client.post(f"/api/proposals/{q['id']}/resolve",
                json={"decision": "reject", "note": "already in", "via": "voice"})  # fmt: skip
    home = client.get("/api/home").json()
    [done] = [d for d in home["done_today"] if d["task"]["id"] == t["id"]]
    assert done["voice"] is True and done["reason"] == "looks right" and not done["delegated"]
    # the task's receipt carries it; the task-less decision gets its own spoken receipt
    assert [(d["proposal_id"], d["summary"], d["reason"]) for d in home["decided_today"]] == [
        (q["id"], "Dismissed", "already in")
    ]


def test_click_resolve_stays_human(client, two_tenants):
    a, _ = two_tenants
    q = client.post("/api/proposals", json={"kind": "risk", "title": "Late footage"}).json()
    client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "accept", "via": "click"})
    [row] = _q(a, "SELECT decided_via FROM proposals WHERE id = %s", (q["id"],))
    assert row["decided_via"] == "human"
    assert client.get("/api/home").json()["decided_today"] == []
    bad = client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "accept", "via": "x"})
    assert bad.status_code == 422


# --- later (snooze) ------------------------------------------------------------------------


def test_later_hides_until_then_and_is_not_a_decision(client, two_tenants):
    a, b = two_tenants
    q = client.post("/api/proposals", json={"kind": "risk", "title": "Late footage"}).json()
    before = _counts(a)
    r = client.post(f"/api/proposals/{q['id']}/later", json={})
    assert r.status_code == 200, r.text
    until = datetime.fromisoformat(r.json()["snoozed_until"])
    assert until > datetime.now(UTC) + timedelta(hours=1) and until.astimezone(UTC).hour == 6
    assert r.json()["status"] == "pending" and r.json()["decided_at"] is None
    home = client.get("/api/home").json()
    assert q["id"] not in [n["proposal"]["id"] for n in home["needs_you"] if n["type"] == "proposal"]
    assert [x["proposal_id"] for x in home["later"]] == [q["id"]] and home["counts"]["later"] == 1
    after = _counts(a)
    assert after["corrections"] == before["corrections"] and after["pending"] == before["pending"]
    [cp] = _q(a, "SELECT * FROM checkpoints WHERE kind = 'snoozed'")
    assert cp["summary"] == "Later: Late footage"

    # due again → back in NEEDS YOU on its own
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE proposals SET snoozed_until = now() - interval '1 minute'"
                   " WHERE id = %s", (q["id"],))  # fmt: skip
    home = client.get("/api/home").json()
    assert q["id"] in [n["proposal"]["id"] for n in home["needs_you"] if n["type"] == "proposal"]
    assert home["later"] == []

    # explicit "bring back", a time, bad times, decided → 409, another tenant → 404
    client.post(f"/api/proposals/{q['id']}/later",
                json={"until": (datetime.now(UTC) + timedelta(hours=3)).isoformat()})  # fmt: skip
    assert client.get("/api/home").json()["counts"]["later"] == 1
    assert client.post(f"/api/proposals/{q['id']}/later", json={"back": True}).status_code == 200
    assert client.get("/api/home").json()["counts"]["later"] == 0
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert client.post(f"/api/proposals/{q['id']}/later", json={"until": past}).status_code == 422
    other = client_for(b).post(f"/api/proposals/{q['id']}/later", json={})
    assert other.status_code == 404
    client.post(f"/api/proposals/{q['id']}/resolve", json={"decision": "accept"})
    assert client.post(f"/api/proposals/{q['id']}/later", json={}).status_code == 409


# --- speech-to-text proxy ------------------------------------------------------------------


@pytest.fixture
def stt(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"text": "  the bumper   is fine "})

    monkeypatch.setattr(settings, "stt_base_url", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(settings, "stt_model", "small-speech")
    monkeypatch.setattr(voice, "transport", httpx.MockTransport(handler))
    return seen


def test_voice_config(client, monkeypatch):
    assert client.get("/api/voice/config").json() == {"server_stt": False, "test_hooks": True}
    assert client.post("/api/voice/transcribe", files={"audio": ("a.webm", b"x", "audio/webm")}
                       ).status_code == 404  # fmt: skip
    monkeypatch.setattr(settings, "stt_base_url", "http://127.0.0.1:9/v1")
    assert client.get("/api/voice/config").json()["server_stt"] is True


def test_transcribe_proxies_and_keeps_nothing(client, stt, tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    r = client.post("/api/voice/transcribe",
                    files={"audio": ("clip.webm", b"\x1a\x45\xdf\xa3" * 300_000, "audio/webm")})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "the bumper is fine"}
    [req] = stt
    assert str(req.url) == "http://127.0.0.1:9/v1/audio/transcriptions"
    body = req.read()
    assert b'name="model"' in body and b"small-speech" in body and b'filename="clip.webm"' in body
    assert "authorization" not in req.headers
    assert list(tmp_path.iterdir()) == []  # a 1.2 MB clip never spooled to disk


def test_transcribe_refuses_bad_input_and_blocked_endpoints(client, stt, monkeypatch):
    assert client.post("/api/voice/transcribe",
                       files={"audio": ("x.txt", b"hello", "text/plain")}).status_code == 415  # fmt: skip
    assert client.post("/api/voice/transcribe", content=b"raw",
                       headers={"content-type": "audio/webm"}).status_code == 415  # fmt: skip
    monkeypatch.setattr(settings, "stt_max_mb", 1)
    big = b"0" * (1024 * 1024 + 10)
    assert client.post("/api/voice/transcribe",
                       files={"audio": ("a.webm", big, "audio/webm")}).status_code == 413  # fmt: skip
    monkeypatch.setattr(settings, "stt_base_url", "http://169.254.169.254/v1")
    r = client.post("/api/voice/transcribe", files={"audio": ("a.webm", b"x", "audio/webm")})
    assert r.status_code == 503 and stt == []
    monkeypatch.setattr(settings, "stt_api_key", "k-123")
    monkeypatch.setattr(settings, "stt_base_url", "http://127.0.0.1:9/v1")
    client.post("/api/voice/transcribe", files={"audio": ("a.webm", b"x", "audio/webm")})
    assert stt[-1].headers["authorization"] == "Bearer k-123"


def test_voice_endpoints_need_a_session(two_tenants):
    from fastapi.testclient import TestClient

    from backend.main import app

    c = TestClient(app)
    assert c.post("/api/copilot/route", json={"text": "fine"}).status_code == 401
    assert c.get("/api/voice/config").status_code == 401


# --- migration -------------------------------------------------------------------------------


def test_migration_0003_down_and_up(db_ready):
    import subprocess

    from backend.config import settings as s

    env = {"DATABASE_URL": s.database_url}
    import os

    full = {**os.environ, **env}
    run = lambda *a: subprocess.run(["uv", "run", "alembic", *a], env=full, check=True,  # noqa: E731
                                    capture_output=True, text=True)  # fmt: skip
    try:
        run("downgrade", "0002_llm_billing")
        with db.admin_conn() as conn:
            cols = db.query(conn, "SELECT column_name FROM information_schema.columns"
                            " WHERE table_name = 'proposals' AND column_name = 'snoozed_until'")  # fmt: skip
            assert cols == []
    finally:
        run("upgrade", "head")
    with db.admin_conn() as conn:
        [c] = db.query(conn, "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint"
                       " WHERE conname = 'proposals_decided_via_check'")  # fmt: skip
        assert "'voice'" in c["d"]
