"""Pack views end to end: listed for installed packs only, read through
``tools.call`` (audited), a verb runs as the person, a gated verb asks a person."""

from __future__ import annotations

import shutil

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from backend import auth, db, packs, tools, worker
from backend.main import app
from backend.packs import views
from backend.packs.artifacts import insert_artifact
from backend.session import Role, Session
from backend.tools import registry

from ..unit.test_pack_reload import HEAD, make_scratch, put_back, tool_src, view_src, write
from .engine_support import make_prior


def client_for(session) -> TestClient:
    c = TestClient(app)
    c.cookies.set(auth.COOKIE, auth.create_session(session.user_id, session.tenant_id))
    return c


def _log(session, tool: str) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT tool, status, input, user_id FROM tool_call_log WHERE tool = %s ORDER BY created_at",
            (tool,),
        )


def _video(session, title: str, *, height: int = 1080) -> None:
    with db.tenant_conn(session) as conn:
        insert_artifact(
            conn, kind="file", title=title, path=f"inbox/{title}", mime="video/mp4", nbytes=420_000,
            meta={"probe": {"width": height * 16 // 9, "height": height, "duration_s": 3.0,
                            "codec": "h264"}},
            origin="produced",
        )  # fmt: skip


@pytest.fixture
def media(two_tenants):
    tools.load_all()
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        packs.install(conn, a, "media")
    return a, b


def test_only_an_installed_pack_shows_its_view(media):
    a, b = media
    assert client_for(a).get("/api/views").json() == {
        "views": [
            {"pack": "media", "key": "videos", "name": "Videos", "mark": "video"},
            {"pack": "media", "key": "pictures", "name": "Pictures", "mark": "image"},
        ],
        "failed": [],
    }
    assert client_for(b).get("/api/views").json()["views"] == []
    assert client_for(b).get("/api/views/media/videos").status_code == 404
    r = client_for(b).post("/api/views/media/videos/all/run", json={"row": {"input": "sample"}})
    assert r.status_code == 404
    assert _log(b, "media.transcode") == []


def test_opening_a_view_reads_through_tools_call_in_the_persons_own_workspace(media):
    a, b = media
    _video(a, "teaser-1080p.mp4")
    with db.tenant_conn(b) as conn:
        packs.install(conn, b, "media")
    _video(b, "their-cut.mp4", height=720)

    body = client_for(a).get("/api/views/media/videos").json()
    assert body["view"]["name"] == "Videos"
    [s] = body["sections"]
    assert s["error"] is None and s["verb"]["label"] == "Resize" and s["verb"]["effect"] == "write"
    assert [f["name"] for f in s["verb"]["ask"]] == ["height", "format"]
    [row] = s["rows"]  # never the other workspace's video
    assert row["title"] == "teaser-1080p.mp4" and row["facts"] == ["1080p", "3.0s"]
    assert {"label": "Frame", "value": "1920×1080"} in row["details"]
    assert row["video"].startswith("/api/artifacts/") and row["args"] == {"input": "inbox/teaser-1080p.mp4"}

    [logged] = _log(a, "media.videos")
    assert logged["status"] == "ok" and logged["user_id"] == a.user_id
    assert [r["title"] for r in client_for(b).get("/api/views/media/videos").json()["sections"][0]["rows"]] == [
        "their-cut.mp4"
    ]


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="no ffmpeg")
def test_a_row_verb_runs_the_tool_as_the_person_who_pressed_it(media):
    a, _ = media
    r = client_for(a).post(
        "/api/views/media/videos/all/run",
        json={"row": {"input": "sample"}, "input": {"height": 360, "format": "mp4"}},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok" and out["output"]["height"] == 360
    [ran] = _log(a, "media.transcode")
    assert ran["status"] == "ok" and ran["user_id"] == a.user_id
    assert ran["input"] == {"input": "sample", "height": 360, "format": "mp4"}


def test_a_verb_takes_only_what_it_asks_for(media):
    a, _ = media
    c = client_for(a)
    run = "/api/views/media/videos/all/run"
    assert c.post(run, json={"row": {"input": "sample"}, "input": {"crf": 1}}).status_code == 422
    assert c.post(run, json={"row": {"input": "sample", "crf": 1}}).status_code == 422
    assert c.post(run, json={"input": {}}).status_code == 404  # the section has no control
    assert c.post("/api/views/media/videos/nope/run", json={"row": {}}).status_code == 404
    bad = c.post(run, json={"row": {"input": "sample"}, "input": {"height": 7}})
    assert bad.status_code == 422 and "height" in bad.json()["detail"]
    [refused] = _log(a, "media.transcode")
    assert refused["status"] == "validation_error"


# --- a gated verb ---------------------------------------------------------------------

SHARED: list[str] = []

SHARE_VIEW = """
[[view]]
key = "videos"
name = "Videos"
mark = "video"

  [[view.section]]
  key = "all"
  name = "Videos"
  read = "media.videos"
  rows = "items"
  title = "name"

    [view.section.verb]
    label = "Publish"
    tool = "media.share"
    from_row = { path = "path" }
"""


class _ShareIn(BaseModel):
    path: str


class _ShareOut(BaseModel):
    shared: bool


@pytest.fixture
def share_view(media, monkeypatch):
    """A publish tool in the media pack and a view whose row verb is it (none ships)."""
    SHARED.clear()

    @tools.tool(name="media.share", description="test: publish a video", effect="publish", pack="media")
    def _share(inp: _ShareIn) -> _ShareOut:
        SHARED.append(inp.path)
        return _ShareOut(shared=True)

    loaded = tuple(views.load("media", SHARE_VIEW))
    monkeypatch.setattr(views, "views_of", lambda key: loaded if key == "media" else ())
    yield media
    registry._registry.pop("media.share", None)


def _pending(session) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT * FROM proposals WHERE status = 'pending'")


def _task(session, task_id) -> dict:
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT * FROM tasks WHERE id = %s", (task_id,))


def test_a_gated_verb_is_not_run_and_asks_a_person_at_the_run_gate(share_view):
    a, _ = share_view
    _video(a, "launch-teaser.mp4")
    s = client_for(a).get("/api/views/media/videos").json()["sections"][0]
    assert s["verb"]["effect"] == "publish" and s["verb"]["asks_a_person"] is True
    row = s["rows"][0]

    r = client_for(a).post("/api/views/media/videos/all/run", json={"row": row["args"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "needs_person" and SHARED == []
    [p] = _pending(a)
    assert str(p["id"]) == out["proposal_id"] and p["signature"] == "gate:run:ops"
    assert p["payload"] == {"tool": "media.share", "args": {"path": "inbox/launch-teaser.mp4"}}
    t = _task(a, p["task_id"])
    assert (t["status"], t["stage"]) == ("waiting", "run")
    [made] = _log(a, "tasks.create")
    assert made["status"] == "ok" and made["user_id"] == a.user_id
    [denied] = _log(a, "media.share")
    assert denied["status"] == "gate_denied"

    worker.tick()  # a parked task stays parked
    assert SHARED == []
    ok = client_for(a).post(f"/api/proposals/{p['id']}/resolve", json={"decision": "accept"})
    assert ok.status_code == 200, ok.text
    worker.tick()
    assert SHARED == ["inbox/launch-teaser.mp4"]


def test_only_a_confirmed_prior_lets_the_worker_pass_a_gated_verb(share_view):
    a, _ = share_view
    make_prior(a, facet="gates", field="auto_pass.tool.media.share", value=True, confirmed=False)
    r = client_for(a).post("/api/views/media/videos/all/run", json={"row": {"path": "inbox/x.mp4"}})
    assert r.json()["status"] == "needs_person"  # a derived prior never opens a gate
    assert SHARED == []

    make_prior(a, facet="gates", field="auto_pass.tool.media.share", value=True, confirmed=True,
               scope_kind="party_class", scope_ref="kind:ops")  # fmt: skip
    r = client_for(a).post("/api/views/media/videos/all/run", json={"row": {"path": "inbox/y.mp4"}})
    assert r.json()["status"] == "queued"
    worker.tick()
    assert "inbox/y.mp4" in SHARED


def test_pictures_lists_the_workspaces_image_files(media):
    a, _ = media
    _video(a, "teaser.mp4")
    with db.tenant_conn(a) as conn:
        insert_artifact(conn, kind="file", title="cover.png", path="inbox/cover.png", mime="image/png",
                        nbytes=2048, origin="dropped")  # fmt: skip
    [s] = client_for(a).get("/api/views/media/pictures").json()["sections"]
    [row] = s["rows"]  # the image, not the video
    assert (row["title"], row["facts"], s["verb"]) == ("cover.png", ["PNG", "2 KB"], None)
    assert row["image"].startswith("/api/artifacts/") and row["video"] is None
    assert {"label": "From", "value": "Yours"} in row["details"]
    [logged] = _log(a, "media.pictures")
    assert logged["status"] == "ok" and logged["user_id"] == a.user_id


# --- plugging in while the app runs ---------------------------------------------------


@pytest.fixture
def scratch(two_tenants, tmp_path, monkeypatch):
    """A temporary pack, ``scratch``, installed in the first workspace only; the
    real packs come back after."""
    folder = make_scratch(tmp_path, monkeypatch)
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        packs.install(conn, a, "scratch")
    yield a, b, folder
    put_back(monkeypatch)


def _member(tenant: Session) -> Session:
    with db.admin_conn() as conn:
        u = auth.add_member(conn, tenant.tenant_id, name="Mo", email="mo@acme.test")
    return Session(tenant_id=tenant.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo")


def test_a_view_plugged_in_while_the_app_runs_shows_and_a_broken_one_says_why(scratch):
    a, b, folder = scratch
    c = client_for(a)
    write(folder / "views.toml", view_src("notes", "scratch.notes"))
    assert [v["key"] for v in c.get("/api/views").json()["views"]] == ["notes"]

    # a tool and two views added to the running app: one checks, one does not
    write(folder / "tools.py", HEAD + tool_src("notes") + tool_src("pins"))
    write(folder / "views.toml", view_src("notes", "scratch.notes") + view_src("pins", "scratch.pins")
          + view_src("broken", "scratch.pins", title="headline"))  # fmt: skip
    body = c.get("/api/views").json()
    assert [v["key"] for v in body["views"]] == ["notes", "pins"]  # the good ones stay
    [failed] = body["failed"]
    assert failed == {"pack": "scratch", "key": "broken", "reason": (
        "Rows of 'scratch.pins' have no field 'headline' (scratch/views.toml view 'broken' section 'all').")}

    [s] = c.get("/api/views/scratch/pins").json()["sections"]
    assert [r["title"] for r in s["rows"]] == ["pins one"]
    [ran] = _log(a, "scratch.pins")  # the new tool ran through tools.call, audited
    assert ran["status"] == "ok" and ran["user_id"] == a.user_id

    r = c.get("/api/views/scratch/broken")
    assert r.status_code == 404 and r.json()["detail"] == failed["reason"]

    m = client_for(_member(a))  # the reason is for an owner
    assert "failed" not in m.get("/api/views").json()
    assert m.get("/api/views/scratch/broken").json()["detail"] == "No such page here"

    other = client_for(b)  # another workspace did not install it
    assert other.get("/api/views").json() == {"views": [], "failed": []}
    gone = other.get("/api/views/scratch/pins")
    assert gone.status_code == 404
    assert gone.json()["detail"] == "Scratch is not installed in this workspace. Install it in Settings, Packs."
    assert _log(b, "scratch.pins") == []
    assert c.get("/api/home").status_code == 200
