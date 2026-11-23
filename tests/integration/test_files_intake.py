"""Dropped files: POST /api/files/upload (relative paths kept, limits, traversal,
hidden files, audited tool, tenant isolation) and the onboarding drop beat that
compiles derived facts from what was dropped."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

import pytest

from backend import db, tools
from backend.config import settings
from backend.packs.artifacts import PathRejected, tenant_dir
from backend.tools.files import clean_relative_path

from .test_packs_api import client_for, confirm_field

SAMPLE = Path(__file__).resolve().parents[2] / "packs" / "media" / "samples" / "sample.mp4"


def upload(client, files: list[tuple[str, bytes]], batch: str | None = None):
    data = {"paths": [p for p, _ in files]}
    if batch:
        data["batch"] = batch
    return client.post(
        "/api/files/upload",
        files=[("files", (p.rsplit("/", 1)[-1], body)) for p, body in files],
        data=data,
    )


def test_upload_keeps_relative_paths_and_audits(client, two_tenants):
    a, _ = two_tenants
    r = upload(
        client,
        [
            ("Northlight/footage/intro.mp4", SAMPLE.read_bytes()),
            ("Northlight/notes/plan.md", b"# Launch plan\nShoot, cut, publish.\n"),
            ("Northlight/.DS_Store", b"junk"),
            ("Northlight/node_modules/x.js", b"junk"),
        ],
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert sorted(f["relative_path"] for f in body["files"]) == [
        "Northlight/footage/intro.mp4", "Northlight/notes/plan.md",
    ]  # fmt: skip
    assert sorted(body["skipped"]) == ["Northlight/.DS_Store", "Northlight/node_modules/x.js"]
    kinds = {f["relative_path"]: f["kind"] for f in body["files"]}
    assert kinds["Northlight/footage/intro.mp4"] == "video"
    batch = body["batch"]
    with db.tenant_conn(a) as conn:
        rows = db.query(conn, "SELECT * FROM artifacts WHERE kind = 'file' ORDER BY title")
        log = db.query(conn, "SELECT tool, status, input FROM tool_call_log")
    assert {r_["meta"]["relative_path"] for r_ in rows} == {
        "Northlight/footage/intro.mp4", "Northlight/notes/plan.md",
    }  # fmt: skip
    assert all(r_["meta"]["batch"] == batch for r_ in rows)
    today = date.today().isoformat()
    for row in rows:  # no project yet: inbox/<date>/<relative path>, fingerprinted
        assert row["path"] == f"inbox/{today}/{row['meta']['relative_path']}"
        stored = tenant_dir(a.tenant_id) / row["path"]
        assert stored.is_file()
        assert row["sha256"] == hashlib.sha256(stored.read_bytes()).hexdigest()
        assert row["origin"] == "dropped" and row["derived_from"] is None
    assert {f["sha256"] for f in body["files"]} == {r_["sha256"] for r_ in rows}
    assert [(x["tool"], x["status"]) for x in log] == [("files.intake", "ok")]
    staging = tenant_dir(a.tenant_id) / ".staging"
    assert not staging.exists() or not list(staging.iterdir())
    assert not (tenant_dir(a.tenant_id) / "intake").exists()

    # a second drop into the same batch keeps both copies of a clashing name
    r2 = upload(client, [("Northlight/notes/plan.md", b"v2")], batch=batch)
    assert r2.status_code == 200
    with db.tenant_conn(a) as conn:
        paths = sorted(x["path"] for x in db.query(conn, "SELECT path FROM artifacts"))
    assert f"inbox/{today}/Northlight/notes/plan-2.md" in paths

    listed = client.get("/api/files/intake").json()["batches"]
    assert listed[0]["batch"] == batch and listed[0]["files"] == 3
    assert listed[0]["kinds"] == {"video": 1, "doc": 2}


def test_the_same_file_dropped_again_is_the_same_record(client, two_tenants):
    a, _ = two_tenants
    first = upload(client, [("Northlight/notes/plan.md", b"v1")]).json()
    # picked again in a new drop: same place, same bytes → the one record, now in this drop
    again = upload(client, [("Northlight/notes/plan.md", b"v1")]).json()
    assert again["batch"] != first["batch"]
    assert again["files"][0]["artifact_id"] == first["files"][0]["artifact_id"]
    with db.tenant_conn(a) as conn:
        rows = db.query(conn, "SELECT * FROM artifacts WHERE kind = 'file'")
    assert len(rows) == 1 and rows[0]["meta"]["batch"] == again["batch"]
    stored = sorted(p.name for p in (tenant_dir(a.tenant_id) / rows[0]["path"]).parent.iterdir())
    assert stored == ["plan.md"]  # no second copy of the bytes
    staging = tenant_dir(a.tenant_id) / ".staging"
    assert not staging.exists() or not list(staging.iterdir())
    # other bytes under the same name are another file: numbered, kept
    other = upload(client, [("Northlight/notes/plan.md", b"v2")]).json()
    assert other["files"][0]["artifact_id"] != first["files"][0]["artifact_id"]
    assert other["files"][0]["path"].endswith("plan-2.md")
    # and v2 dropped again finds its own record at the numbered place
    v2 = upload(client, [("Northlight/notes/plan.md", b"v2")]).json()
    assert v2["files"][0]["artifact_id"] == other["files"][0]["artifact_id"]


def test_active_types_are_stored_as_plain_text(client, two_tenants):
    r = upload(client, [("site/index.html", b"<script>alert(1)</script>"), ("a.svg", b"<svg/>")])
    assert {f["mime"] for f in r.json()["files"]} == {"text/plain"}


@pytest.mark.parametrize(
    "raw", ["../escape.txt", "a/../../b.txt", "a/b/../../../c", "..", "/", "", "./.."]
)
def test_traversal_is_refused(client, raw):
    r = client.post("/api/files/upload", files=[("files", ("x.txt", b"x"))], data={"paths": [raw]})
    # an empty path falls back to the file name; everything else that climbs is refused
    if raw in ("", "/"):
        assert r.status_code in (200, 400)
        if r.status_code == 200:
            assert r.json()["files"][0]["relative_path"] == "x.txt"
    else:
        assert r.status_code == 400, (raw, r.text)


def test_clean_relative_path():
    assert clean_relative_path("C:\\Users\\me\\clip.mp4") == "Users/me/clip.mp4"
    assert clean_relative_path("/etc/passwd") == "etc/passwd"
    assert clean_relative_path("a//./b\x07c") == "a/bc"
    for bad in ("..", "a/../..", "x/../../y", "\x00"):
        with pytest.raises(PathRejected):
            clean_relative_path(bad)


def test_limits(client, monkeypatch):
    monkeypatch.setattr(settings, "upload_max_files", 2)
    r = upload(client, [("a.txt", b"1"), ("b.txt", b"2"), ("c.txt", b"3")])
    assert r.status_code == 413 and "more than 2 files" in r.json()["detail"]

    monkeypatch.setattr(settings, "upload_max_files", 50)
    monkeypatch.setattr(settings, "upload_max_file_mb", 1)
    r = upload(client, [("big.bin", b"x" * (1024 * 1024 + 1))])
    assert r.status_code == 413 and "big.bin is over 1 MB" in r.json()["detail"]

    monkeypatch.setattr(settings, "upload_max_file_mb", 2)
    monkeypatch.setattr(settings, "upload_max_total_mb", 2)
    r = upload(client, [("a.bin", b"x" * (1024 * 1024)), ("b.bin", b"y" * (1024 * 1024 + 10))])
    assert r.status_code == 413 and "drop is over 2 MB" in r.json()["detail"]

    r = client.post("/api/files/upload", json={"x": 1})
    assert r.status_code == 415


def test_staged_ids_cannot_reach_outside(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        with pytest.raises(tools.ToolValidationError):
            tools.call(
                "files.intake",
                {"batch": "0123456789ab", "items": [{"staged": "../../x", "relative_path": "x"}]},
                conn=conn, session=a,
            )  # fmt: skip
        with pytest.raises(tools.ToolError):
            tools.call(
                "files.intake",
                {"batch": "0123456789ab", "items": [{"staged": "f" * 32, "relative_path": "x"}]},
                conn=conn, session=a,
            )  # fmt: skip


def test_cross_tenant(client, two_tenants):
    a, b = two_tenants
    r = upload(client, [("secret/plan.md", b"# a's plan")])
    art = r.json()["files"][0]["artifact_id"]
    cb = client_for(b)
    assert cb.get("/api/files/intake").json()["batches"] == []
    assert cb.get(f"/api/artifacts/{art}").status_code == 404
    assert cb.get(f"/api/artifacts/{art}/download").status_code == 404
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM artifacts") == []
    # B adding to A's batch id lands in B's own folder, never A's
    rb = upload(cb, [("x.md", b"b")], batch=r.json()["batch"])
    assert rb.status_code == 200
    with db.tenant_conn(b) as conn:
        path = db.query_one(conn, "SELECT path FROM artifacts")["path"]
    assert (tenant_dir(b.tenant_id) / path).is_file()
    assert not (tenant_dir(a.tenant_id) / path).exists()


# --- onboarding from files ----------------------------------------------------------


def test_onboarding_drop_compiles_derived_facts(client, two_tenants):
    a, b = two_tenants
    r = upload(
        client,
        [
            ("Northlight Media/footage/intro.mp4", SAMPLE.read_bytes()),
            ("Northlight Media/footage/outro.mov", b"\x00\x00not-really-a-movie"),
            ("Northlight Media/research/brief.md",
             b"# Research brief\nCompetitor reports: https://example.com/rivals\n"),
        ],
    )  # fmt: skip
    batch = r.json()["batch"]
    ob = client.post("/api/onboarding/drop", json={"batches": [batch]}).json()
    assert ob["step"] == "start"
    drop = ob["answers"]["drop"]
    assert drop["batches"] == [batch]
    prof = drop["analysis"]["profile"]
    assert prof["files"] == 3 and prof["kinds"] == {"video": 2, "doc": 1}
    assert prof["root"] == "Northlight Media"
    # no stock first project: what the drop makes "obvious" is not proposed by code
    assert "first_project" not in drop["analysis"]
    # what code found, per top-level folder (a video is named and counted, not opened)
    assert ob["read"]["files"] == [{"file": "footage/", "fact": "2 videos"},
                                   {"file": "research/", "fact": "2 lines"}]  # fmt: skip

    facts = {f["field"]: f for f in ob["facts"]}
    media = facts["pack.media"]
    assert media["trust"] == "derived" and media["value"]["suggested"] is True
    assert (media["support"], media["total"]) == (2, 3)
    assert media["reason"].startswith("From your files: 2 videos")
    # the web-page pack is suggested for the link in the brief, and says so
    assert facts["pack.research"]["trust"] == "derived"
    assert facts["pack.research"]["reason"] == "From your files: 1 web link."
    assert (
        facts["org_name"]["facet"] == "identity"
        and facts["org_name"]["value"] == "Northlight Media"
    )
    assert facts["org_name"]["mode"] == "soft" and facts["org_name"]["trust"] == "derived"
    # what was read about the person is a guess on record, never more
    assert all(f["trust"] == "derived" for f in facts.values())
    # still onboarding: the reveal shows them, so no fact proposals are parked
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT id FROM proposals WHERE kind = 'fact'") == []
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == "Acme"

    # Confirming the organisation guess renames the workspace; confirming media installs it.
    with db.tenant_conn(a) as conn:
        confirm_field(conn, a, facts["org_name"]["id"])
        confirm_field(conn, a, media["id"])
    assert client.get("/api/auth/me").json()["tenant"]["name"] == "Northlight Media"
    packs_ = {p["key"]: p for p in client.get("/api/packs").json()["packs"]}
    assert packs_["media"]["installed"] is True

    # B saw none of it
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM facet_fields") == []
        assert db.query_one(conn, "SELECT onboarding FROM tenants")["onboarding"] == {}


def test_onboarding_drop_validation(client):
    assert client.post("/api/onboarding/drop", json={}).status_code == 422
    assert client.post("/api/onboarding/drop", json={"batches": ["../x"]}).status_code == 422
    # an unknown batch is just an empty drop: nothing derived, nothing broken
    ob = client.post("/api/onboarding/drop", json={"batches": ["0123456789abcdef"]}).json()
    assert ob["answers"]["drop"]["analysis"]["profile"]["files"] == 0
    assert ob["facts"] == [] and ob["read"]["evidence"] == [] and ob["read"]["files"] == []
    # with nothing to read, the model is not asked anything either
    ob = client.post("/api/onboarding/key", json={"skip": True}).json()
    assert ob["read"]["status"] == "empty" and ob["read"]["who"] is None


def test_a_repository_drop_leaves_out_build_output_and_says_what_one_drop_takes(client, two_tenants):
    lim = client.get("/api/files/limits").json()
    assert lim == {"files": settings.upload_max_files, "file_bytes": settings.upload_max_file_mb * 2**20,
                   "total_bytes": settings.upload_max_total_mb * 2**20}  # fmt: skip
    r = upload(client, [("shop/package.json", b'{"name": "shop"}'), ("shop/src/app.ts", b"export {}"),
                        ("shop/dist/app.js", b"built"), ("shop/.github/workflows/ci.yml", b"name: CI"),
                        ("plans/build/site.pdf", b"%PDF")])  # fmt: skip
    assert r.status_code == 200, r.text
    assert sorted(f["relative_path"] for f in r.json()["files"]) == [
        "plans/build/site.pdf", "shop/.github/workflows/ci.yml", "shop/package.json", "shop/src/app.ts"]
    assert r.json()["skipped"] == ["shop/dist/app.js"]  # beside a project file: build output


def test_files_go_into_a_project_and_a_run_there_reads_them(client, two_tenants):
    from backend.engine import inputs
    from backend.engine.projects import create_project

    a, b = two_tenants
    body = upload(client, [("notes/week6-notes.md", b"Launch moved to Friday.\n"),
                           ("notes/clients.csv", b"name,tone\nAna,warm\n")]).json()  # fmt: skip
    ids = [f["artifact_id"] for f in body["files"]]
    with db.tenant_conn(a) as conn:
        proj = create_project(conn, name="Launch")
    r = client.post("/api/files/move", json={"artifact_ids": ids, "project_id": str(proj["id"])})
    assert r.status_code == 200 and r.json() == {"moved": 2}
    with db.tenant_conn(a) as conn:
        rows = db.query(conn, "SELECT path, project_id FROM artifacts WHERE id = ANY(%s::uuid[])", (ids,))
        log = [x["tool"] for x in db.query(conn, "SELECT tool FROM tool_call_log WHERE status = 'ok'")]
        task = {"id": None, "project_id": proj["id"], "title": "Write the latest update", "spec": {}}
        names = {e.name for e in inputs.index(conn, task)}
    assert all(x["project_id"] == proj["id"] and x["path"].startswith(f"{proj['key']}/sources/") for x in rows)
    for x in rows:
        assert (tenant_dir(a.tenant_id) / x["path"]).is_file()  # the bytes moved with the record
    assert log.count("storage.move") == 2
    assert names == {"notes/week6-notes.md", "notes/clients.csv"}
    # back to the Inbox; another workspace's ids or projects are not found
    assert client.post("/api/files/move", json={"artifact_ids": ids[:1]}).json() == {"moved": 1}
    cb = client_for(b)
    assert cb.post("/api/files/move", json={"artifact_ids": ids[:1]}).status_code == 404
    assert cb.post("/api/files/move", json={"artifact_ids": ids[:1],
                                            "project_id": str(proj["id"])}).status_code == 404  # fmt: skip
