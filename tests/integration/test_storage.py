"""Stored files: the layout on real intake/media writes, the four storage tools
(each through ``tools.call`` with its ``tool_call_log`` row), adopting an
old-layout workspace, and ``GET /api/files`` with tenant isolation."""

from __future__ import annotations

import hashlib
from datetime import date

import pytest

from backend import db, engine, packs, storage, tools
from backend.engine import projects
from backend.packs.artifacts import tenant_dir

from .test_files_intake import upload
from .test_packs_api import client_for

TODAY = date.today().isoformat()


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


def _log(session, tool: str) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT tool, status, input, output, user_id FROM tool_call_log WHERE tool = %s "
            "ORDER BY created_at",
            (tool,),
        )


def _project(session, name="Northlight launch", key="NL") -> dict:
    with db.tenant_conn(session) as conn:
        return projects.create_project(conn, name=name, key=key)


def _files(session) -> dict[str, dict]:
    with db.tenant_conn(session) as conn:
        rows = db.query(conn, "SELECT * FROM artifacts WHERE kind = 'file'")
    return {r["path"]: r for r in rows}


def _on_disk(session) -> list[str]:
    return sorted(s.key for s in storage.get_store(session.tenant_id).list())


def _call(session, name, payload):
    with db.tenant_conn(session) as conn:
        return tools.call(name, payload, conn=conn, session=session)


# --- layout on write ----------------------------------------------------------------


def test_intake_into_a_project_lands_in_its_sources(two_tenants):
    a, _ = two_tenants
    project = _project(a)
    import io

    from backend.tools import files as intake

    sid, _n = intake.stage(a.tenant_id, io.BytesIO(b"raw footage"), max_bytes=1000)
    out = _call(
        a,
        "files.intake",
        {"batch": "0123456789ab", "project_id": str(project["id"]),
         "items": [{"staged": sid, "relative_path": "shoot/day 1/intro.mp4"}]},
    )  # fmt: skip
    f = out.files[0]
    assert f.path == "NL/sources/shoot/day 1/intro.mp4"
    assert f.sha256 == hashlib.sha256(b"raw footage").hexdigest()
    row = _files(a)[f.path]
    assert row["project_id"] == project["id"] and row["origin"] == "dropped"
    assert (tenant_dir(a.tenant_id) / f.path).read_bytes() == b"raw footage"
    assert _log(a, "files.intake")[0]["status"] == "ok"


@pytest.mark.skipif(
    not (packs.shutil.which("ffmpeg") and packs.shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe not installed",
)
def test_media_result_lands_in_project_results_and_points_at_its_source(client, two_tenants):
    from .test_files_intake import SAMPLE

    a, _ = two_tenants
    project = _project(a)
    dropped = upload(client, [("shoot/intro.mp4", SAMPLE.read_bytes())]).json()["files"][0]
    with db.tenant_conn(a) as conn:
        packs.install(conn, a, "media")
        moved = tools.call(
            "storage.move", {"artifact_id": dropped["artifact_id"], "project_key": "NL"},
            conn=conn, session=a,
        )  # fmt: skip
        task = engine.create_task(conn, project_id=project["id"], title="Make 360p", kind="ops")
        out = tools.call(
            "media.transcode", {"input": moved.path, "height": 360, "crf": 32},
            conn=conn, session=a, task_id=task["id"],
        )  # fmt: skip
    assert moved.path == "NL/sources/shoot/intro.mp4"
    assert out.output_path == "NL/results/intro-360p.mp4"
    result = _files(a)[out.output_path]
    assert str(result["derived_from"]) == dropped["artifact_id"]
    assert result["origin"] == "produced" and result["sha256"] and result["task_id"] == task["id"]
    # the screen's row says what it was made from, and which task made it
    body = client.get("/api/files", params={"prefix": "NL/results"}).json()
    row = body["files"][0]
    assert row["derived_from"] == dropped["artifact_id"]
    assert row["derived_from_name"] == "intro.mp4" and row["task_ref"] == task["ref"]
    assert row["origin"] == "produced" and row["url"].endswith("/download")
    # previews are not files of the workspace
    assert _on_disk(a) == ["NL/results/intro-360p.mp4", "NL/sources/shoot/intro.mp4"]
    assert client.get(f"/api/artifacts/{out.artifact_id}/poster").status_code == 200
    assert client.get(f"/api/artifacts/{out.artifact_id}/download").content[4:8] == b"ftyp"


# --- storage.list -------------------------------------------------------------------


def test_list_sorts_pages_and_is_audited(client, two_tenants):
    a, b = two_tenants
    upload(client, [("b.md", b"22"), ("a.mp4", b"4444"), ("deep/c.txt", b"1")])
    names = lambda out: [f.name for f in out.files]  # noqa: E731
    by_name = _call(a, "storage.list", {"sort": "name"})
    assert names(by_name) == ["a.mp4", "b.md", "c.txt"] and by_name.total == 3
    assert names(_call(a, "storage.list", {"sort": "size"})) == ["a.mp4", "b.md", "c.txt"]
    assert names(_call(a, "storage.list", {"sort": "size", "descending": False})) == [
        "c.txt", "b.md", "a.mp4",
    ]  # fmt: skip
    assert names(_call(a, "storage.list", {"sort": "kind"})) == ["b.md", "c.txt", "a.mp4"]
    page = _call(a, "storage.list", {"sort": "name", "limit": 2, "offset": 1})
    assert names(page) == ["b.md", "c.txt"] and page.more is False
    assert _call(a, "storage.list", {"sort": "name", "limit": 2}).more is True
    sub = _call(a, "storage.list", {"prefix": f"inbox/{TODAY}/deep"})
    assert [f.path for f in sub.files] == [f"inbox/{TODAY}/deep/c.txt"]
    f = by_name.files[0]
    assert (f.origin, f.kind, f.bytes, f.folder, f.area) == ("dropped", "video", 4, "inbox", TODAY)
    assert f.sha256 == hashlib.sha256(b"4444").hexdigest()
    with pytest.raises(tools.ToolError):
        _call(a, "storage.list", {"prefix": "../"})
    log = _log(a, "storage.list")
    assert [x["status"] for x in log].count("ok") == 7 and log[-1]["status"] == "tool_error"
    assert log[0]["user_id"] == a.user_id and log[0]["output"]["total"] == 3
    # the other workspace sees nothing
    assert _call(b, "storage.list", {}).total == 0


# --- storage.move -------------------------------------------------------------------


def test_move_keeps_the_id_and_moves_record_and_bytes_together(client, two_tenants):
    a, b = two_tenants
    project = _project(a)
    f = upload(client, [("Northlight/notes/plan.md", b"# plan")]).json()["files"][0]
    old = f"inbox/{TODAY}/Northlight/notes/plan.md"
    out = _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "NL"})
    assert (out.from_path, out.path, out.moved) == (
        old,
        "NL/sources/Northlight/notes/plan.md",
        True,
    )
    row = _files(a)[out.path]
    assert str(row["id"]) == f["artifact_id"] and row["project_id"] == project["id"]
    assert row["sha256"] == hashlib.sha256(b"# plan").hexdigest()
    assert _on_disk(a) == ["NL/sources/Northlight/notes/plan.md"]
    assert client.get(f"/api/artifacts/{f['artifact_id']}/download").content == b"# plan"

    # into a named folder; a taken name is numbered
    upload(client, [("plan.md", b"other")])
    other = _files(a)[f"inbox/{TODAY}/plan.md"]
    _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "NL",
                              "subfolder": ""})  # fmt: skip
    again = _call(a, "storage.move", {"artifact_id": str(other["id"]), "project_key": "NL"})
    assert again.path == "NL/sources/plan-2.md"
    same = _call(a, "storage.move", {"artifact_id": str(other["id"]), "project_key": "NL"})
    assert same.moved is False and same.path == "NL/sources/plan-2.md"

    # back to the inbox
    back = _call(a, "storage.move", {"artifact_id": f["artifact_id"]})
    assert back.path == f"inbox/{TODAY}/plan.md"
    assert _files(a)[back.path]["project_id"] is None

    log = _log(a, "storage.move")
    assert [x["status"] for x in log] == ["ok"] * 5
    assert log[0]["input"]["project_key"] == "NL"
    assert log[0]["output"]["path"] == "NL/sources/Northlight/notes/plan.md"

    # another workspace cannot move it, and unknown targets are refused
    with pytest.raises(tools.ToolError, match="no stored file"):
        _call(b, "storage.move", {"artifact_id": f["artifact_id"]})
    with pytest.raises(tools.ToolError, match="no project"):
        _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "ZZ"})
    with pytest.raises(tools.ToolValidationError):
        _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "../x"})
    with pytest.raises(tools.ToolError):
        _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "NL",
                                  "subfolder": "../../escape"})  # fmt: skip
    with pytest.raises(tools.ToolError):
        _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "NL",
                                  "subfolder": ".staging"})  # fmt: skip
    assert back.path in _files(a) and back.path in _on_disk(a)


def test_move_changes_nothing_when_the_bytes_cannot_move(client, two_tenants, monkeypatch):
    a, _ = two_tenants
    _project(a)
    f = upload(client, [("plan.md", b"# plan")]).json()["files"][0]
    old = f"inbox/{TODAY}/plan.md"

    def refuse(self, src, dest):
        raise OSError("disk says no")

    monkeypatch.setattr(storage.LocalStore, "move", refuse)
    with pytest.raises(tools.ToolError, match="disk says no"):
        _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "NL"})
    monkeypatch.undo()
    row = _files(a)[old]  # the record did not move either
    assert str(row["id"]) == f["artifact_id"] and row["project_id"] is None
    assert _on_disk(a) == [old]
    assert [x["status"] for x in _log(a, "storage.move")] == ["tool_error"]

    # recorded but gone from storage: refused, record untouched
    (tenant_dir(a.tenant_id) / old).unlink()
    with pytest.raises(tools.ToolError, match="not in storage"):
        _call(a, "storage.move", {"artifact_id": f["artifact_id"], "project_key": "NL"})
    assert old in _files(a)


# --- storage.verify -----------------------------------------------------------------


def test_verify_reports_missing_changed_and_unrecorded(client, two_tenants):
    a, _ = two_tenants
    upload(client, [("ok.md", b"fine"), ("gone.md", b"gone"), ("edited.md", b"before")])
    root = tenant_dir(a.tenant_id)
    assert _call(a, "storage.verify", {}).model_dump() == {
        "checked": 3, "intact": 3, "missing": [], "changed": [], "unrecorded": [],
        "without_fingerprint": 0, "outside_layout": 0, "truncated": False,
    }  # fmt: skip
    (root / f"inbox/{TODAY}/gone.md").unlink()
    (root / f"inbox/{TODAY}/edited.md").write_bytes(b"after!")
    (root / "inbox" / "stray.bin").write_bytes(b"who put this here")
    before = _files(a)
    out = _call(a, "storage.verify", {})
    assert (out.checked, out.intact) == (3, 1)
    assert [m.path for m in out.missing] == [f"inbox/{TODAY}/gone.md"]
    assert [c.path for c in out.changed] == [f"inbox/{TODAY}/edited.md"]
    assert [u.path for u in out.unrecorded] == ["inbox/stray.bin"]
    assert out.missing[0].artifact_id == str(before[f"inbox/{TODAY}/gone.md"]["id"])
    assert _files(a) == before  # a read: nothing was repaired or rewritten
    log = _log(a, "storage.verify")
    assert [x["status"] for x in log] == ["ok", "ok"]
    assert len(log[1]["output"]["missing"]) == 1


# --- storage.adopt ------------------------------------------------------------------


def _old_layout(session) -> dict:
    """A workspace as the previous layout left it: rows written before the
    fingerprint columns existed, files under intake/<batch>/, media/ and files/."""
    root = tenant_dir(session.tenant_id)
    project = _project(session)
    files = {
        "intake/0123456789abcdef/Northlight/footage/intro.mp4": b"source video",
        "intake/0123456789abcdef/Northlight/notes/plan.md": b"# plan",
        "media/intro-720p-1a2b3c4d.mp4": b"encoded video",
        "media/intro-720p-1a2b3c4d-poster.jpg": b"\xff\xd8\xffposter",
        "media/intro-thumb-9f8e7d6c.jpg": b"\xff\xd8\xffthumb",
        "files/summary-0a1b2c3d.md": b"# summary",
        "intake/.staging/leftover": b"",
    }
    for key, body in files.items():
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    (root / "intake/.staging/leftover").unlink()
    with db.tenant_conn(session) as conn:
        task = engine.create_task(conn, project_id=project["id"], title="Make 720p", kind="ops")
        inbox_task = engine.create_task(
            conn, project_id=engine.default_inbox_project(conn)["id"], title="Summarise",
            kind="ops",
        )  # fmt: skip

        def add(path, title, meta, *, project_id=None, task_id=None, nbytes=None):
            return db.query_one(
                conn,
                "INSERT INTO artifacts (tenant_id, project_id, task_id, kind, title, path, bytes,"
                " meta, created_at) VALUES (%s, %s, %s, 'file', %s, %s, %s, %s,"
                " '2026-10-05 12:00:00+00') RETURNING id",
                (conn.tenant_id, project_id, task_id, title, path, nbytes, db.Jsonb(meta)),
            )["id"]

        src = "intake/0123456789abcdef/Northlight/footage/intro.mp4"
        ids = {
            "video": add(
                src,
                "intro.mp4",
                {
                    "source": "intake",
                    "batch": "0123456789abcdef",
                    "relative_path": "Northlight/footage/intro.mp4",
                    "kind": "video",
                },
                nbytes=12,
            ),  # fmt: skip
            "plan": add(
                "intake/0123456789abcdef/Northlight/notes/plan.md",
                "plan.md",
                {
                    "source": "intake",
                    "batch": "0123456789abcdef",
                    "relative_path": "Northlight/notes/plan.md",
                    "kind": "doc",
                },
            ),  # fmt: skip
            "encode": add(
                "media/intro-720p-1a2b3c4d.mp4",
                "intro-720p-1a2b3c4d.mp4",
                {
                    "source": "media.transcode",
                    "input": src,
                    "poster": "media/intro-720p-1a2b3c4d-poster.jpg",
                },
                project_id=project["id"],
                task_id=task["id"],
                nbytes=13,
            ),  # fmt: skip
            "thumb": add(
                "media/intro-thumb-9f8e7d6c.jpg",
                "intro-thumb-9f8e7d6c.jpg",
                {"source": "media.thumbnail", "input": "sample"},
            ),  # fmt: skip
            "summary": add(
                "files/summary-0a1b2c3d.md",
                "summary.md",
                {"source": "files.save"},
                task_id=inbox_task["id"],
            ),  # fmt: skip
            "lost": add(
                "media/never-written-00000000.mp4",
                "never-written.mp4",
                {"source": "media.transcode", "input": "sample"},
            ),  # fmt: skip
        }
    return ids


def test_adopt_brings_an_old_workspace_into_the_layout_and_is_idempotent(client, two_tenants):
    a, b = two_tenants
    ids = _old_layout(a)
    upload(client_for(b), [("theirs.md", b"b's file")])
    b_before = _files(b)

    plan = _call(a, "storage.adopt", {"dry_run": True})
    assert plan.dry_run and plan.moved == 5 and plan.fingerprinted == 5
    assert "media/intro-720p-1a2b3c4d.mp4" in _on_disk(a)  # nothing moved yet
    assert all(r["sha256"] is None for r in _files(a).values())

    out = _call(a, "storage.adopt", {})
    assert (out.files, out.moved, out.fingerprinted, out.origin_set) == (6, 5, 5, 5)
    assert out.linked_to_source == 1 and out.relinked == 0 and out.unrecorded == 0
    assert [m.path for m in out.missing] == ["media/never-written-00000000.mp4"]
    moves = {m.from_path: m.path for m in out.moves}
    assert moves == {
        "intake/0123456789abcdef/Northlight/footage/intro.mp4":
            "inbox/2026-10-05/Northlight/footage/intro.mp4",
        "intake/0123456789abcdef/Northlight/notes/plan.md":
            "inbox/2026-10-05/Northlight/notes/plan.md",
        "media/intro-720p-1a2b3c4d.mp4": "NL/results/intro-720p.mp4",
        "media/intro-thumb-9f8e7d6c.jpg": "inbox/results/intro-thumb.jpg",
        "files/summary-0a1b2c3d.md": "inbox/results/summary.md",
    }  # fmt: skip
    assert _on_disk(a) == sorted(moves.values())  # old folders are gone, posters are hidden
    root = tenant_dir(a.tenant_id)
    assert not (root / "intake").exists() and not (root / "media").exists()
    rows = {str(r["id"]): r for r in _files(a).values()}
    encode, video = rows[str(ids["encode"])], rows[str(ids["video"])]
    assert encode["path"] == "NL/results/intro-720p.mp4" and encode["title"] == "intro-720p.mp4"
    assert encode["origin"] == "produced" and encode["derived_from"] == ids["video"]
    assert encode["sha256"] == hashlib.sha256(b"encoded video").hexdigest()
    assert encode["meta"]["poster"].startswith(".previews/")
    assert client.get(f"/api/artifacts/{ids['encode']}/poster").content == b"\xff\xd8\xffposter"
    assert video["origin"] == "dropped" and video["meta"]["batch"] == "0123456789abcdef"
    assert rows[str(ids["plan"])]["bytes"] == 6
    assert rows[str(ids["summary"])]["title"] == "summary.md"
    assert rows[str(ids["lost"])]["path"] == "media/never-written-00000000.mp4"  # left alone
    assert client.get(f"/api/artifacts/{ids['video']}/download").content == b"source video"

    # a second run changes nothing
    snapshot, disk = _files(a), _on_disk(a)
    again = _call(a, "storage.adopt", {})
    assert (again.moved, again.fingerprinted, again.origin_set, again.linked_to_source) == (
        0, 0, 0, 0,
    )  # fmt: skip
    assert again.unchanged == 5 and len(again.missing) == 1
    assert _files(a) == snapshot and _on_disk(a) == disk
    verify = _call(a, "storage.verify", {})
    assert verify.intact == 5 and verify.changed == [] and verify.unrecorded == []

    log = _log(a, "storage.adopt")
    assert [x["status"] for x in log] == ["ok", "ok", "ok"]
    assert log[1]["output"]["moved"] == 5 and log[2]["output"]["moved"] == 0
    assert _files(b) == b_before  # the other workspace was not touched


def test_adopt_finds_the_bytes_of_a_move_whose_record_was_lost(client, two_tenants):
    a, _ = two_tenants
    f = upload(client, [("plan.md", b"# plan")]).json()["files"][0]
    old = f"inbox/{TODAY}/plan.md"
    store = storage.get_store(a.tenant_id)
    store.move(old, "NL/sources/plan.md")  # bytes moved; the record still says inbox
    assert [m.path for m in _call(a, "storage.verify", {}).missing] == [old]
    out = _call(a, "storage.adopt", {})
    assert out.relinked == 1 and out.missing == []
    row = _files(a)["NL/sources/plan.md"]
    assert str(row["id"]) == f["artifact_id"]
    assert _call(a, "storage.verify", {}).intact == 1


# --- GET /api/files -----------------------------------------------------------------


def test_files_endpoint_tree_sort_and_isolation(client, two_tenants):
    a, b = two_tenants
    assert client.get("/api/files").json() == {
        "tree": [], "total_files": 0, "total_bytes": 0, "files": [], "total": 0, "offset": 0,
    }  # fmt: skip
    project = _project(a)
    up = upload(client, [("shoot/a.mp4", b"4444"), ("b.md", b"22")]).json()["files"]
    video = next(f for f in up if f["relative_path"] == "shoot/a.mp4")
    _call(a, "storage.move", {"artifact_id": video["artifact_id"], "project_key": "NL"})

    body = client.get("/api/files", params={"sort": "name"}).json()
    assert (body["total_files"], body["total_bytes"], body["total"]) == (2, 6, 2)
    assert [f["name"] for f in body["files"]] == ["a.mp4", "b.md"]
    assert body["tree"] == [
        {"folder": "NL", "name": "Northlight launch", "kind": "project",
         "project_id": str(project["id"]), "prefix": "NL/", "files": 1, "bytes": 4,
         "children": [{"area": "sources", "prefix": "NL/sources/", "files": 1, "bytes": 4}]},
        {"folder": "inbox", "name": "Inbox", "kind": "inbox", "project_id": None,
         "prefix": "inbox/", "files": 1, "bytes": 2,
         # by what was brought (a file brought alone), not by the day it came in
         "children": [{"area": "brought", "group": "", "prefix": "inbox/", "files": 1, "bytes": 2}]},
    ]  # fmt: skip
    only = client.get("/api/files", params={"prefix": "NL/"}).json()
    assert [f["path"] for f in only["files"]] == ["NL/sources/shoot/a.mp4"] and only["total"] == 1
    assert only["files"][0]["origin"] == "dropped" and only["files"][0]["kind"] == "video"
    assert len(only["tree"]) == 2  # the tree is the whole workspace, the list is the folder
    assert client.get("/api/files", params={"sort": "size"}).json()["files"][0]["name"] == "a.mp4"
    assert client.get("/api/files", params={"sort": "nope"}).status_code == 422
    assert client.get("/api/files", params={"prefix": "../"}).status_code == 400
    assert _log(a, "storage.list") == []  # the screen polls: reads are not audit rows

    # workspace B: nothing of A's, by list, by prefix or by id
    cb = client_for(b)
    theirs = cb.get("/api/files").json()
    assert theirs["tree"] == [] and theirs["files"] == [] and theirs["total_files"] == 0
    assert cb.get("/api/files", params={"prefix": "NL/"}).json()["files"] == []
    assert cb.get(f"/api/artifacts/{video['artifact_id']}/download").status_code == 404
    upload(cb, [("b-only.md", b"b")])
    assert [f["name"] for f in cb.get("/api/files").json()["files"]] == ["b-only.md"]
    assert [f["name"] for f in client.get("/api/files").json()["files"]] != ["b-only.md"]
    assert not (tenant_dir(a.tenant_id) / f"inbox/{TODAY}/b-only.md").exists()

    from fastapi.testclient import TestClient

    from backend.main import app

    assert TestClient(app).get("/api/files").status_code == 401


def test_files_come_in_the_order_the_api_keeps(client, two_tenants):
    """With no sort asked for: what was made before what was brought, newest first,
    files of one kind together where the minute ties. Asked-for sorts still work."""
    a, _ = two_tenants
    upload(client, [("x.md", b"1"), ("y.mp4", b"22"), ("z.md", b"3"), ("w.md", b"4"),
                    ("r.png", b"55")])  # fmt: skip
    at = {"x.md": "2 hours", "y.mp4": "10 minutes", "z.md": "10 minutes", "w.md": "10 minutes",
          "r.png": "3 hours"}  # fmt: skip
    with db.tenant_conn(a) as conn:
        base = db.query_one(conn, "SELECT date_trunc('minute', now()) AS t")["t"]
        for name, ago in at.items():
            db.execute(
                conn,
                "UPDATE artifacts SET created_at = %s - %s::interval, meta = meta - 'modified_at'"
                " WHERE path LIKE %s",
                (base, ago, f"%/{name}"),
            )
        # r.png is what a task made (a result), though the oldest
        db.execute(
            conn, "UPDATE artifacts SET origin = 'produced' WHERE path LIKE %s", ("%/r.png",)
        )
    names = [f["name"] for f in client.get("/api/files").json()["files"]]
    assert names == ["r.png", "w.md", "z.md", "y.mp4", "x.md"]
    assert [f.name for f in _call(a, "storage.list", {}).files] == names
    by_date = [f["name"] for f in client.get("/api/files", params={"sort": "date"}).json()["files"]]
    assert by_date[-1] == "r.png" and by_date[0] in ("w.md", "y.mp4", "z.md")
