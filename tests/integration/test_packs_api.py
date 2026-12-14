"""Packs: install (idempotent, unknown key), confirm hook, API, tenant isolation, artifacts."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import auth, db, packs, tools
from backend.main import app


def client_for(session) -> TestClient:
    c = TestClient(app)
    c.cookies.set(auth.COOKIE, auth.create_session(session.user_id, session.tenant_id))
    return c


def add_capability_suggestion(conn, key: str, *, why: str = "You mentioned video.") -> dict:
    """Stand-in for the priors compiler: one derived capabilities/pack.<key> row."""
    facet = db.query_one(
        conn,
        """
        INSERT INTO facets (tenant_id, key, label) VALUES (%s, 'capabilities', 'Capabilities')
        ON CONFLICT (tenant_id, key) DO UPDATE SET label = EXCLUDED.label RETURNING id
        """,
        (conn.tenant_id,),
    )
    return db.query_one(
        conn,
        """
        INSERT INTO facet_fields (tenant_id, facet_id, field, label, derived_value, derived_reason,
                                  compiled_at, trust, source)
        VALUES (%s, %s, %s, %s, %s, %s, now(), 'derived', 'onboarding') RETURNING *
        """,
        (
            conn.tenant_id,
            facet["id"],
            f"pack.{key}",
            f"{key.title()} pack",
            {"suggested": True, "why": why, "needs": ["video transcode"]},
            why,
        ),
    )


def confirm_field(conn, session, field_id) -> None:
    """Through the priors confirm door (runs the capability hook)."""
    from backend.priors import confirm as door  # noqa: PLC0415

    door.confirm(conn, session, field_id)


def test_install_idempotent_and_unknown(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        assert packs.installed(conn) == {"core"}
        packs.install(conn, a, "media")
        packs.install(conn, a, "media")
        packs.install(conn, a, "core")  # always on: no row
        rows = db.query(conn, "SELECT pack_key, version, installed_by_user_id FROM packs_installed")
        assert [(r["pack_key"], r["installed_by_user_id"]) for r in rows] == [("media", a.user_id)]
        assert packs.installed(conn) == {"core", "media"}
        with pytest.raises(packs.UnknownPack):
            packs.install(conn, a, "../../etc")
        with pytest.raises(packs.UnknownPack):
            packs.install(conn, a, "remote-registry-pack")


def test_tools_for_core_plus_installed(two_tenants):
    tools.load_all()
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        packs.install(conn, a, "media")
        names_a = packs.tools_for(conn)
    with db.tenant_conn(b) as conn:
        names_b = packs.tools_for(conn)
    for core in ("notes.create", "notes.list", "files.save", "files.list"):
        assert core in names_a and core in names_b
    assert "media.transcode" in names_a and "media.transcode" not in names_b
    assert "research.fetch" not in names_a
    assert not any(n.startswith("_") for n in names_a)


def test_confirm_hook_installs_pack(two_tenants):
    tools.load_all()
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        field = add_capability_suggestion(conn, "media")
        assert packs.installed(conn) == {"core"}
        confirm_field(conn, a, field["id"])
        assert "media" in packs.installed(conn)
    with db.tenant_conn(b) as conn:
        assert packs.installed(conn) == {"core"}


def test_confirm_hook_respects_declined_edit(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        field = add_capability_suggestion(conn, "research")
        row = db.query_one(conn, "SELECT * FROM facet_fields WHERE id = %s", (field["id"],))
        packs.on_capability_confirmed(
            conn, a, {**row, "facet": "capabilities"}, value={"suggested": False}
        )
        assert "research" not in packs.installed(conn)
        packs.on_capability_confirmed(conn, a, {**row, "field": "pack.unknown"}, value=True)


def test_get_packs_api_with_suggestion(client, two_tenants):
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        field = add_capability_suggestion(conn, "media")
    body = client.get("/api/packs").json()
    by_key = {p["key"]: p for p in body["packs"]}
    assert list(by_key)[0] == "core" and by_key["core"]["installed"] is True
    media = by_key["media"]
    assert media["installed"] is False and media["suggested"] is True
    assert media["suggestion_field_id"] == str(field["id"])
    assert {t["name"] for t in media["tools"]} == {
        "media.videos",
        "media.pictures",
        "media.probe",
        "media.transcode",
        "media.thumbnail",
    }
    assert {d["name"] for d in media["system_deps"]} == {"ffmpeg", "ffprobe"}
    assert set(media) >= {"key", "name", "description", "version", "installed", "suggested",
                          "suggestion_field_id", "tools", "system_deps"}  # fmt: skip
    assert by_key["research"]["suggested"] is False
    assert by_key["research"]["suggestion_field_id"] is None

    r = client.post("/api/packs/media/install")
    assert r.status_code == 200 and r.json()["pack"]["installed"] is True
    assert client.post("/api/packs/nope/install").status_code == 404

    # Tenant B sees none of A's state.
    other = client_for(b).get("/api/packs").json()["packs"]
    m = next(p for p in other if p["key"] == "media")
    assert m["installed"] is False and m["suggested"] is False


def test_forgotten_suggestion_not_shown(client, two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        field = add_capability_suggestion(conn, "media")
        db.execute(
            conn, "UPDATE facet_fields SET forgotten_at = now() WHERE id = %s", (field["id"],)
        )
    media = next(p for p in client.get("/api/packs").json()["packs"] if p["key"] == "media")
    assert media["suggested"] is False and media["suggestion_field_id"] is None


def test_tools_and_tool_calls_api(client, two_tenants):
    a, b = two_tenants
    client.post("/api/packs/media/install")
    tl = client.get("/api/tools").json()["tools"]
    names = {t["name"] for t in tl}
    assert "media.probe" in names and "research.fetch" not in names
    t = next(t for t in tl if t["name"] == "notes.create")
    assert (
        t["effect"] == "write"
        and t["pack"] == "core"
        and "title" in t["input_schema"]["properties"]
    )

    with db.tenant_conn(a) as conn:
        tools.call("notes.create", {"title": "First", "body": "x"}, conn=conn, session=a)
        tools.call("notes.create", {"title": "Second", "body": "y"}, conn=conn, session=a)
    with db.tenant_conn(b) as conn:
        tools.call("notes.create", {"title": "B note", "body": "z"}, conn=conn, session=b)
    calls = client.get("/api/tool-calls?limit=10").json()["tool_calls"]
    assert [c["input"]["title"] for c in calls] == ["Second", "First"]
    assert calls[0]["status"] == "ok" and calls[0]["created_at"]
    assert len(client.get("/api/tool-calls?limit=1").json()["tool_calls"]) == 1


def test_core_notes_and_files(two_tenants):
    tools.load_all()
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        note = tools.call(
            "notes.create", {"title": "Idea", "body": "Ship it"}, conn=conn, session=a
        )
        saved = tools.call("files.save", {"name": "../../evil name.md", "content": "# Hi"},
                           conn=conn, session=a)  # fmt: skip
        notes = tools.call("notes.list", {}, conn=conn, session=a)
        files = tools.call("files.list", {}, conn=conn, session=a)
    assert saved.path == "inbox/results/evil-name.md"  # no task: the inbox's results
    assert saved.mime == "text/markdown" and saved.bytes == 4
    assert [n.title for n in notes.items] == ["Idea"] and notes.items[0].content == "Ship it"
    assert files.items[0].id == saved.artifact_id and files.items[0].url.endswith("/download")
    assert note.artifact_id
    with db.tenant_conn(b) as conn:
        assert tools.call("notes.list", {}, conn=conn, session=b).items == []


def test_artifact_download_and_cross_tenant_404(client, two_tenants):
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        saved = tools.call("files.save", {"name": "report.csv", "content": "a,b\n1,2\n"},
                           conn=conn, session=a)  # fmt: skip
        note = tools.call("notes.create", {"title": "N", "body": "text"}, conn=conn, session=a)
    meta = client.get(f"/api/artifacts/{saved.artifact_id}").json()
    assert meta["kind"] == "file" and meta["mime"] == "text/csv" and meta["bytes"] == 8
    assert meta["url"] == f"/api/artifacts/{saved.artifact_id}/download"
    saved_as = client.get(meta["url"]).headers["content-disposition"]
    shown_as = client.get(meta["url"], params={"inline": 1}).headers["content-disposition"]
    assert saved_as.startswith("attachment") and shown_as.startswith("inline")
    r = client.get(meta["url"])
    assert r.status_code == 200 and r.content == b"a,b\n1,2\n"
    assert r.headers["content-type"].startswith("text/csv")
    nmeta = client.get(f"/api/artifacts/{note.artifact_id}").json()
    assert nmeta["url"] is None and nmeta["content"] == "text"
    assert client.get(f"/api/artifacts/{note.artifact_id}/download").status_code == 404

    cb = client_for(b)
    assert cb.get(f"/api/artifacts/{saved.artifact_id}").status_code == 404
    assert cb.get(f"/api/artifacts/{saved.artifact_id}/download").status_code == 404
    assert client.get("/api/artifacts/not-a-uuid").status_code == 404


def test_artifact_download_refuses_escaping_path(client, two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        row = db.query_one(
            conn,
            "INSERT INTO artifacts (tenant_id, kind, title, path, mime) "
            "VALUES (%s, 'file', 'x', '../../../etc/passwd', 'text/plain') RETURNING id",
            (a.tenant_id,),
        )
    assert client.get(f"/api/artifacts/{row['id']}/download").status_code == 404


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("page.html", "<script>fetch('/api/auth/me')</script>"),
        ("logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"),
    ],
)
def test_an_uploaded_page_is_never_opened_on_this_origin(client, two_tenants, name, content):
    """An HTML or SVG file (anyone's upload) run in place would act as the
    signed-in person: it is only ever saved, sandboxed, never sniffed."""
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        saved = tools.call("files.save", {"name": name, "content": content}, conn=conn, session=a)
    url = f"/api/artifacts/{saved.artifact_id}/download"
    for params in ({}, {"inline": 1}):
        r = client.get(url, params=params)
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("attachment"), (name, params)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-security-policy"] == "sandbox"


def test_a_safe_file_still_opens_in_place_sandboxed(client, two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        saved = tools.call("files.save", {"name": "notes.txt", "content": "hello"}, conn=conn, session=a)
    r = client.get(f"/api/artifacts/{saved.artifact_id}/download", params={"inline": 1})
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox"


def test_which_types_open_in_place():
    from backend.routers.artifacts import inline_safe  # noqa: PLC0415

    for ok in ("image/png", "image/JPEG", "video/mp4", "audio/mpeg", "application/pdf",
               "text/plain; charset=utf-8", "text/csv", "application/json"):  # fmt: skip
        assert inline_safe(ok), ok
    for bad in ("text/html", "image/svg+xml", "application/xhtml+xml", "text/xml",
                "application/xml", "text/javascript", "application/octet-stream", "", None,
                "text/plainx", "image/png;x=1, text/html"):  # fmt: skip
        assert not inline_safe(bad), bad
