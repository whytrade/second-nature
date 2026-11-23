"""A dropped zip through POST /api/files/upload: it comes in as the files
inside it, as if its folder had been dropped (paths, rules, limits, each
file's modified time), a newer download supersedes the older copy, and a zip
that cannot be opened safely refuses the drop in plain words, storing nothing."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime

from backend import db
from backend.config import settings
from backend.engine import inputs
from backend.packs.artifacts import tenant_dir

JAN = (2026, 1, 5, 9, 30, 0)
MAR = (2026, 3, 9, 16, 45, 10)


def zipped(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, *when in entries:
            info = zipfile.ZipInfo(name, date_time=when[0] if when else JAN)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


def drop(client, name: str, body: bytes, *also: tuple[str, bytes]):
    parts = [(name, body), *also]
    return client.post(
        "/api/files/upload",
        files=[("files", (p.rsplit("/", 1)[-1], b)) for p, b in parts],
        data={"paths": [p for p, _ in parts]},
    )


def _staging_empty(tenant) -> bool:
    staging = tenant_dir(tenant.tenant_id) / ".staging"
    return not staging.exists() or not list(staging.iterdir())


def test_a_dropped_zip_comes_in_as_its_folder(client, two_tenants):
    a, b = two_tenants
    body = zipped([
        ("Northlight/", b""),
        ("Northlight/notes/plan.md", b"# Plan\nShip on Friday.\n", MAR),
        ("Northlight/data/q1.csv", b"name,amount\nAna,10\n"),
        ("Northlight/old/archive.zip", zipped([("x.txt", b"inner")])),
        ("Northlight/.gitignore", b"*.log\n"), ("Northlight/run.log", b"noise"),
        ("Northlight/node_modules/left-pad/index.js", b"x"), ("Northlight/.DS_Store", b"\0"),
    ])  # fmt: skip
    r = drop(client, "Northlight-20260309T000000Z-001.zip", body, ("brief.md", b"# Brief\n"))
    assert r.status_code == 200, r.text
    out = r.json()
    assert sorted(f["relative_path"] for f in out["files"]) == [
        "Northlight/data/q1.csv", "Northlight/notes/plan.md", "Northlight/old/archive.zip", "brief.md",
    ]  # fmt: skip
    assert out["skipped"] == [] and out["left_out"] == 0
    with db.tenant_conn(a) as conn:
        rows = {x["meta"]["relative_path"]: x for x in db.query(conn, "SELECT * FROM artifacts")}
        log = db.query(conn, "SELECT tool, status FROM tool_call_log")
    assert [(x["tool"], x["status"]) for x in log] == [("files.intake", "ok")]  # one audited call
    plan = rows["Northlight/notes/plan.md"]
    assert plan["meta"]["modified_at"] == datetime(*MAR, tzinfo=UTC).isoformat()
    assert plan["meta"]["kind"] == "doc" and rows["Northlight/old/archive.zip"]["meta"]["kind"] == "archive"
    assert (tenant_dir(a.tenant_id) / plan["path"]).read_bytes() == b"# Plan\nShip on Friday.\n"
    assert not any(p.endswith("-001.zip") for p in rows)  # the zip itself is not kept
    assert _staging_empty(a)
    # what the drop is: a folder named Northlight, as if that folder had been dropped
    ob = client.post("/api/onboarding/drop", json={"batches": [out["batch"]]}).json()
    assert ob["answers"]["drop"]["analysis"]["profile"]["files"] == 4
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM artifacts") == []


def test_past_the_drop_limits_the_most_relevant_come_in_and_the_rest_are_counted(client, monkeypatch):
    monkeypatch.setattr(settings, "upload_max_files", 3)
    body = zipped([("w/clip.mp4", b"\0" * 10, MAR), ("w/old.md", b"old"), ("w/new.md", b"new", MAR),
                   ("w/mid.txt", b"mid", (2026, 2, 1, 0, 0, 0))])  # fmt: skip
    r = drop(client, "w.zip", body, ("loose.txt", b"loose"))
    assert r.status_code == 200, r.text
    assert sorted(f["relative_path"] for f in r.json()["files"]) == ["loose.txt", "w/mid.txt", "w/new.md"]
    assert r.json()["left_out"] == 2


def test_a_newer_download_supersedes_the_older_copy(client, two_tenants):
    a, _ = two_tenants
    first = drop(client, "Northlight.zip", zipped([("Northlight/plan.md", b"v1", JAN)])).json()
    second = drop(client, "Northlight (1).zip", zipped([("Northlight/plan.md", b"v2", MAR)])).json()
    assert first["files"][0]["relative_path"] == second["files"][0]["relative_path"]
    newer = second["files"][0]["artifact_id"]
    assert newer != first["files"][0]["artifact_id"]
    with db.tenant_conn(a) as conn:
        task = {"id": None, "project_id": None, "title": "Write the update", "spec": {}}
        listed = [(e.name, e.id) for e in inputs.index(conn, task)]
    assert listed == [("Northlight/plan.md", newer)]  # the older copy is superseded
    # the same download dropped again is the same record, not a third copy
    again = drop(client, "Northlight (2).zip", zipped([("Northlight/plan.md", b"v2", MAR)])).json()
    assert again["files"][0]["artifact_id"] == newer


def test_a_zip_that_cannot_be_opened_safely_refuses_the_drop_in_plain_words(client, two_tenants):
    a, _ = two_tenants
    cases = [
        (b"not a zip at all", "bad.zip is damaged or is not a zip"),
        (zipped([("ok.txt", b"ok"), ("../../escape.txt", b"pwned")]), "bad.zip has paths that point outside it"),
        (zipped([("ok.txt", b"ok"), ("..\\..\\escape.txt", b"pwned")]), "bad.zip has paths that point outside it"),
        (zipped([("zeros.bin", b"\0" * (4 * 1024 * 1024))]),
         "bad.zip holds a file that unpacks to over 100 times its size"),
    ]  # fmt: skip
    for body, words in cases:
        r = drop(client, "bad.zip", body, ("fine.md", b"fine"))
        assert r.status_code == 422 and r.json() == {"detail": words}, r.text
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT id FROM artifacts") == []
    root = tenant_dir(a.tenant_id)
    assert _staging_empty(a)
    assert not list(root.parent.rglob("escape.txt"))  # never written anywhere


def test_a_zip_inside_a_dropped_folder_is_a_file_of_that_folder(client):
    r = drop(client, "Work/old.zip", zipped([("x.txt", b"inner")]))
    assert r.status_code == 200 and [f["relative_path"] for f in r.json()["files"]] == ["Work/old.zip"]
