"""Progressive checkpoints (journal lines land as they happen, on their own
connection; a rolled-back tool appends ``failed`` instead of deleting), media
heartbeats + poster frames, Home ``results``, and the reviewer's re-probe of a
real transcode."""

from __future__ import annotations

import threading

import pytest
from pydantic import BaseModel

from backend import db, engine, packs, tools, worker
from backend.tools import registry

from .engine_support import client_for, pending, task

needs_ffmpeg = pytest.mark.skipif(
    not (packs.shutil.which("ffmpeg") and packs.shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe not installed",
)


class _SlowIn(BaseModel):
    fail: bool = False


class _SlowOut(BaseModel):
    ok: bool


GATE = threading.Event()
SEEN = threading.Event()


def _slow_tool():
    try:
        tools.get("_slow_steps")
    except tools.ToolNotFound:

        @tools.tool(name="_slow_steps", description="test: two steps", effect="write")
        def _slow(inp: _SlowIn, *, conn: db.TenantConn, ctx: tools.ToolContext) -> _SlowOut:
            ctx.checkpoint("tool", "step one done")
            db.execute(conn, "UPDATE tenants SET name = 'touched by slow tool'")
            SEEN.set()
            GATE.wait(10)
            if inp.fail:
                raise RuntimeError("step two broke")
            return _SlowOut(ok=True)


def _task(client, spec) -> dict:
    r = client.post("/api/tasks", json={"title": "Steps", "kind": "ops", "spec": spec})
    assert r.status_code == 201, r.text
    return r.json()


def _journal(session, task_id) -> list[dict]:
    with db.tenant_conn(session) as conn:  # a SECOND connection: sees only committed rows
        return db.query(
            conn, "SELECT kind, summary, data FROM checkpoints WHERE task_id = %s ORDER BY seq",
            (task_id,),
        )  # fmt: skip


def _run_in_thread():
    th = threading.Thread(target=worker.tick, kwargs={"max_runs": 1})
    th.start()
    return th


def test_progress_is_visible_before_the_run_finishes(client, two_tenants):
    a, _ = two_tenants
    _slow_tool()
    GATE.clear()
    SEEN.clear()
    t = _task(client, {"tool": "_slow_steps", "args": {}})
    th = _run_in_thread()
    try:
        assert SEEN.wait(10)
        lines = _journal(a, t["id"])  # the run is still inside its transaction
        assert [x["kind"] for x in lines][-2:] == ["started", "tool"]
        assert lines[-1]["summary"] == "step one done" and lines[-1]["data"]["progress"] is True
        assert task(a, t["id"])["status"] == "running"
    finally:
        GATE.set()
        th.join(10)
    ks = [x["kind"] for x in _journal(a, t["id"])]
    assert ks.count("tool") == 1  # exactly one summary line: the tool's own
    assert ks[-1] == "review_requested"


def test_rolled_back_tool_appends_failed_and_keeps_history(client, two_tenants):
    a, _ = two_tenants
    _slow_tool()
    GATE.set()
    t = _task(client, {"tool": "_slow_steps", "args": {"fail": True}})
    worker.tick()
    lines = _journal(a, t["id"])
    ks = [x["kind"] for x in lines]
    step = next(x for x in lines if x["summary"] == "step one done")  # never deleted
    rolled = next(x for x in lines if x["kind"] == "failed" and "rolled back" in x["summary"])
    assert ks.index("tool") < ks.index("failed")
    assert (
        rolled["data"]["call"] == step["data"]["call"] and len(rolled["data"]["rolled_back"]) == 1
    )
    with db.tenant_conn(a) as conn:  # the effect itself rolled back
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == "Acme"
    assert task(a, t["id"])["status"] == "waiting" and pending(a, t["id"])[0]["kind"] == "blocker"


def test_direct_call_keeps_checkpoints_in_its_transaction(two_tenants):
    a, _ = two_tenants
    _slow_tool()
    GATE.set()
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        t = engine.create_task(conn, project_id=inbox["id"], title="direct", kind="ops")
    with pytest.raises(tools.ToolError), db.tenant_conn(a) as conn:
        tools.call("_slow_steps", {"fail": True}, conn=conn, session=a, task_id=t["id"])
    assert _journal(a, t["id"]) == []  # no run: nothing to show, nothing kept


@pytest.fixture
def media_client(two_tenants, monkeypatch):
    tools.load_all()
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        packs.install(conn, a, "media")
    monkeypatch.setattr(registry, "HEARTBEAT_SECONDS", 0.0)
    return a, client_for(a)


@needs_ffmpeg
def test_transcode_heartbeats_poster_results_and_reviewer_reprobe(media_client):
    a, c = media_client
    t = _task(c, {"tool": "media.transcode", "args": {"input": "sample", "height": 360}})
    worker.tick()
    lines = _journal(a, t["id"])
    beats = [x for x in lines if x["kind"] == "progress"]
    assert beats and all(x["summary"].startswith("encoding ") for x in beats)
    assert [x["kind"] for x in lines].count("tool") == 1
    with db.tenant_conn(a) as conn:
        art = db.query_one(conn, "SELECT * FROM artifacts WHERE task_id = %s", (t["id"],))
    assert art["meta"]["poster"].startswith(".previews/")  # a preview, not a workspace file
    r = c.get(f"/api/artifacts/{art['id']}/poster")
    assert (
        r.status_code == 200
        and r.headers["content-type"] == "image/jpeg"
        and r.content[:2] == b"\xff\xd8"
    )

    [res] = c.get("/api/home").json()["results"]
    assert res["id"] == str(art["id"]) and res["kind"] == "file" and res["mime"] == "video/mp4"
    assert res["thumb_url"] == f"/api/artifacts/{art['id']}/poster"
    assert res["url"] == f"/api/artifacts/{art['id']}/download"
    assert res["task"]["id"] == t["id"] and res["project"]["name"] == "Inbox"
    assert "640×360" in res["summary"]

    out = c.post("/api/delegate", json={}).json()
    assert [x["decision"] for x in out["resolved"]] == ["accept"], out
    with db.tenant_conn(a) as conn:
        cp = db.query_one(conn, "SELECT data FROM checkpoints WHERE task_id = %s"
                          " AND kind = 'delegated'", (t["id"],))  # fmt: skip
    names = {x["name"]: x["ok"] for x in cp["data"]["checks"]}
    assert names["media_probe"] and names["height_matches"] and names["format_matches"]
    [d] = c.get("/api/home").json()["done_today"]
    assert d["artifact_ids"] == [str(art["id"])] and d["delegated"] is True


@needs_ffmpeg
def test_reviewer_rejects_a_file_that_is_not_what_was_asked(media_client):
    a, c = media_client
    t = _task(c, {"tool": "media.transcode", "args": {"input": "sample", "height": 360}})
    worker.tick()
    with db.tenant_conn(a) as conn:  # the request said 480; the file is 360
        db.execute(conn, "UPDATE tasks SET spec = jsonb_set(spec, '{args,height}', '480')"
                   " WHERE id = %s", (t["id"],))  # fmt: skip
    out = c.post("/api/delegate", json={}).json()
    assert [x["decision"] for x in out["resolved"]] == ["reject"]
    assert "height 360, requested 480" in out["resolved"][0]["reason"]
    # a sent-back output is no longer a result
    assert c.get("/api/home").json()["results"] == []


def test_results_include_findings_newest_first_and_skip_withdrawn(client, two_tenants):
    a, _ = two_tenants
    r = client.post("/api/tasks", json={"title": "Specs", "kind": "research",
                                        "spec": {"instructions": "x"}})  # fmt: skip
    tid = r.json()["id"]
    worker.tick()
    [p] = pending(a, tid)
    client.post(f"/api/proposals/{p['id']}/resolve", json={"decision": "accept"})
    res = client.get("/api/home").json()["results"]
    assert [x["kind"] for x in res] == ["finding"] and res[0]["url"] is None
    assert res[0]["thumb_url"] is None and res[0]["summary"]
    with db.tenant_conn(a) as conn:
        db.execute(conn, 'UPDATE artifacts SET meta = meta || \'{"withdrawn": "x"}\'::jsonb')
    assert client.get("/api/home").json()["results"] == []
