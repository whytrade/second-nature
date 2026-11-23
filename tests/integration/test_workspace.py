"""Linked server folders: root allowlist, symlink escape, adjacency, link/unlink
through the audited tools, agent read tools bounded by linked roots, tenant
isolation, owner-only, and the onboarding folder drop."""

from __future__ import annotations

import os

import pytest

from backend import db, tools
from backend.config import settings
from backend.session import Role, Session
from backend.tools import workspace as ws

from .test_packs_api import client_for


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """allowed/clients/northlight/{footage/a.mp4, notes.md, .git/x}, siblings
    allowed/clients/{harbour/, invoices.csv}, plus a secret outside the root
    and symlinks pointing at it."""
    allowed = tmp_path / "allowed"
    nl = allowed / "clients" / "northlight"
    (nl / "footage").mkdir(parents=True)
    (nl / "footage" / "a.mp4").write_bytes(b"\x00" * 10)
    (nl / "notes.md").write_text("# Northlight\nShot list.\n")
    (nl / ".git").mkdir()
    (nl / ".git" / "HEAD").write_text("ref")
    (allowed / "clients" / "harbour").mkdir()
    (allowed / "clients" / "harbour" / "brief.pdf").write_bytes(b"%PDF")
    (allowed / "clients" / "harbour" / "logo.png").write_bytes(b"png")
    (allowed / "clients" / "invoices.csv").write_text("a,b\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret")
    os.symlink(outside, nl / "escape")  # a symlinked folder inside the tree
    os.symlink(outside / "secret.txt", nl / "secret.txt")  # a symlinked file
    os.symlink(outside, allowed / "link-out")  # a root-level symlink to outside
    monkeypatch.setattr(settings, "workspace_roots", str(allowed))
    return {"allowed": allowed, "nl": nl, "outside": outside}


def test_scan_walks_and_reports_adjacent(client, tree):
    r = client.post("/api/workspace/scan", json={"path": str(tree["nl"])})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == str(tree["nl"].resolve()) and body["name"] == "northlight"
    rels = sorted(f["relative_path"] for f in body["files"])
    assert rels == ["footage/a.mp4", "notes.md"]  # no .git, no symlinks followed
    assert body["kinds"] == {"video": 1, "doc": 1} and body["truncated"] is False
    adj = {a["name"]: a for a in body["adjacent"]}
    assert set(adj) == {"harbour", "invoices.csv"}
    assert adj["harbour"]["is_dir"] is True and adj["harbour"]["count"] == 2
    assert adj["invoices.csv"]["kind"] == "data"
    # relative to the allowed root works too
    r = client.post("/api/workspace/scan", json={"path": "clients/harbour"})
    assert r.status_code == 200 and r.json()["total_files"] == 2
    assert {a["name"] for a in r.json()["adjacent"]} == {"northlight", "invoices.csv"}
    # the root itself: nothing adjacent (its parent is outside)
    r = client.post("/api/workspace/scan", json={"path": str(tree["allowed"])})
    assert r.status_code == 200 and r.json()["adjacent"] == []


def test_scan_refuses_outside_and_symlink_escape(client, tree, monkeypatch):
    for path in (str(tree["outside"]), str(tree["nl"] / "escape"), str(tree["allowed"] / "link-out"),
                 str(tree["nl"] / "secret.txt"), str(tree["nl"] / ".." / ".." / ".." / "outside"),
                 "../outside", "/etc", "clients/nope", str(tree["nl"] / ".git")):  # fmt: skip
        r = client.post("/api/workspace/scan", json={"path": path})
        assert r.status_code == 400, (path, r.text)
        assert "top secret" not in r.text
    monkeypatch.setattr(settings, "workspace_roots", "")
    r = client.post("/api/workspace/scan", json={"path": str(tree["nl"])})
    assert r.status_code == 400 and "No server folders" in r.json()["detail"]


def test_scan_caps(client, tree, monkeypatch):
    monkeypatch.setattr(settings, "workspace_scan_max_files", 1)
    body = client.post("/api/workspace/scan", json={"path": str(tree["nl"])}).json()
    assert body["total_files"] == 1 and body["truncated"] is True
    monkeypatch.setattr(settings, "workspace_scan_max_files", 100)
    monkeypatch.setattr(settings, "workspace_scan_max_depth", 0)
    body = client.post("/api/workspace/scan", json={"path": str(tree["nl"])}).json()
    assert [f["relative_path"] for f in body["files"]] == ["notes.md"]


def test_link_read_and_isolation(client, two_tenants, tree):
    a, b = two_tenants
    assert client.get("/api/workspace").json() == {
        "enabled": True, "allowed": [str(tree["allowed"].resolve())], "linked": [],
    }  # fmt: skip
    r = client.post("/api/workspace/link", json={"paths": [str(tree["nl"])]})
    assert r.status_code == 200
    assert [x["name"] for x in r.json()["linked"]] == ["northlight"]
    assert (
        client.post("/api/workspace/link", json={"paths": [str(tree["outside"])]}).status_code
        == 400
    )

    with db.tenant_conn(a) as conn:
        log = [
            (x["tool"], x["status"])
            for x in db.query(conn, "SELECT tool, status FROM tool_call_log ORDER BY created_at")
        ]
        assert log == [("workspace.link", "ok"), ("workspace.link", "tool_error")]
        listed = tools.call("workspace.list", {}, conn=conn, session=a)
        assert [e.relative_path for e in listed.entries] == ["northlight"]
        inside = tools.call("workspace.list", {"path": str(tree["nl"])}, conn=conn, session=a)
        names = sorted(e.relative_path for e in inside.entries)
        assert names == ["footage", "notes.md"]  # symlinks + .git left out
        text = tools.call(
            "workspace.read", {"path": str(tree["nl"] / "notes.md")}, conn=conn, session=a
        )
        assert text.text.startswith("# Northlight") and text.untrusted is True
        for bad in (str(tree["nl"] / "secret.txt"), str(tree["outside"] / "secret.txt"),
                    str(tree["nl"] / "footage" / "a.mp4"),
                    str(tree["allowed"] / "clients" / "invoices.csv")):  # fmt: skip
            with pytest.raises(tools.ToolError):  # symlink out, outside, binary, not linked
                tools.call("workspace.read", {"path": bad}, conn=conn, session=a)

    # B linked nothing: it cannot list or read A's folder
    with db.tenant_conn(b) as conn:
        assert tools.call("workspace.list", {}, conn=conn, session=b).entries == []
        with pytest.raises(tools.ToolError):
            tools.call(
                "workspace.read", {"path": str(tree["nl"] / "notes.md")}, conn=conn, session=b
            )
    assert client_for(b).get("/api/workspace").json()["linked"] == []

    r = client.post("/api/workspace/unlink", json={"path": str(tree["nl"].resolve())})
    assert r.json()["linked"] == []
    with db.tenant_conn(a) as conn:
        with pytest.raises(tools.ToolError):
            tools.call(
                "workspace.read", {"path": str(tree["nl"] / "notes.md")}, conn=conn, session=a
            )


def test_member_cannot_scan_or_link(two_tenants, tree):
    from fastapi.testclient import TestClient

    from backend.auth import current_session
    from backend.main import app

    a, _ = two_tenants
    member = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.MEMBER)
    app.dependency_overrides[current_session] = lambda: member
    try:
        c = TestClient(app)
        assert c.post("/api/workspace/scan", json={"path": str(tree["nl"])}).status_code == 403
        assert c.post("/api/workspace/link", json={"paths": [str(tree["nl"])]}).status_code == 403
        assert c.get("/api/workspace").json()["allowed"] == []
        r = c.post("/api/onboarding/drop", json={"folders": [str(tree["nl"])]})
        assert r.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_onboarding_folder_drop(client, two_tenants, tree):
    a, _ = two_tenants
    ob = client.post("/api/onboarding/drop", json={"folders": [str(tree["nl"])]}).json()
    assert ob["step"] == "start"
    assert ob["answers"]["drop"]["folders"] == [str(tree["nl"].resolve())]
    prof = ob["answers"]["drop"]["analysis"]["profile"]
    assert prof["files"] == 2 and prof["root"] == "northlight"
    assert "heads" not in prof  # the files' own lines are kept only behind a fact
    found = {e["file"]: e for e in ob["read"]["evidence"]}
    assert found["notes.md"]["detail"] == "2 lines"
    assert found["notes.md"]["peek"]["lines"][0] == "# Northlight"
    assert ob["read"]["files"] == [{"file": "notes.md", "fact": "2 lines"},
                                   {"file": "footage/", "fact": "1 MP4"}]  # fmt: skip
    facts = {f["field"]: f for f in ob["facts"]}
    assert facts["pack.media"]["trust"] == "derived"
    assert facts["org_name"]["value"] == "Northlight"
    with db.tenant_conn(a) as conn:
        assert ws.stored_roots(conn) == [str(tree["nl"].resolve())]
    # nothing was copied into the workspace's own files
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT id FROM artifacts") == []
    r = client.post("/api/onboarding/drop", json={"folders": [str(tree["outside"])]})
    assert r.status_code == 400
