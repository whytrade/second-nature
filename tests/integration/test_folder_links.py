"""Linked folders: a folder on another computer linked once and kept in step.

A person links a folder (token shown once); the client's token opens only the
three link calls. A manifest says what to send; files come in as ordinary file
artifacts through the audited ``folder_links.receive``; a changed file replaces
the stored content; a removed one is marked gone (kept), never mid-run;
results a person accepted in review are offered back, nothing else; unlink
kills the token. The last test runs the real client (``scripts/link.py``) as a
subprocess against the app over HTTP, both directions."""

from __future__ import annotations

import hashlib
import io
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from backend import auth, db, engine, tools
from backend.config import settings
from backend.engine import gates
from backend.engine import tasks as task_ops
from backend.main import app
from backend.packs.artifacts import store_file, tenant_dir
from backend.session import Role, Session

from .test_packs_api import client_for

REPO = Path(__file__).resolve().parents[2]
CLIENT = REPO / "scripts" / "link.py"
RESULTS = "second-self results"


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


@pytest.fixture(autouse=True)
def _link_state(monkeypatch, tmp_path_factory):
    """The client keeps its state in this computer's own place for it: a
    temporary one here, never the home folder."""
    monkeypatch.setenv("LINK_STATE_DIR", str(tmp_path_factory.mktemp("link-state")))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def link(session, name="Studio", project_id=None) -> tuple[dict, str]:
    body = {"name": name, **({"project_id": str(project_id)} if project_id else {})}
    r = client_for(session).post("/api/folder-links", json=body)
    assert r.status_code == 200, r.text
    return r.json()["link"], r.json()["token"]


def door(token: str) -> TestClient:
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def manifest(c: TestClient, files: dict[str, bytes], delivered=(), device="studio-mac"):
    entries = [{"path": p, "sha256": sha(b), "bytes": len(b)} for p, b in files.items()]
    r = c.post("/api/folder-links/manifest",
               json={"device": device, "files": entries, "delivered": list(delivered)})  # fmt: skip
    return r


def put(c: TestClient, path: str, body: bytes, declared: str | None = None):
    return c.put(
        "/api/folder-links/file",
        content=body,
        headers={"X-Path": quote(path, safe=""), "X-Sha256": declared or sha(body)},
    )


def sync(c: TestClient, files: dict[str, bytes]) -> dict:
    """One full pass the way the client does it: manifest, send, manifest."""
    r = manifest(c, files)
    assert r.status_code == 200, r.text
    for p in r.json()["upload"]:
        assert put(c, p, files[p]).status_code == 200
    r = manifest(c, files)
    assert r.status_code == 200, r.text
    return r.json()


def linked_rows(session) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn, "SELECT * FROM artifacts WHERE origin = 'linked' ORDER BY path"
        )


def project(session, key="CLP", name="Client work") -> dict:
    with db.tenant_conn(session) as conn:
        return db.query_one(
            conn,
            "INSERT INTO projects (tenant_id, key, name) VALUES (%s, %s, %s) RETURNING *",
            (session.tenant_id, key, name),
        )


def produced(session, project_id, name: str, body: bytes) -> tuple[dict, dict]:
    """A task of ``project_id`` that produced ``name`` and waits at its review gate."""
    with db.tenant_conn(session) as conn:
        task = engine.create_task(conn, project_id=project_id, title=f"Make {name}", kind="ops")
        run = db.query_one(
            conn,
            "INSERT INTO runs (tenant_id, task_id, status) VALUES (%s, %s, 'succeeded') "
            "RETURNING id",
            (session.tenant_id, task["id"]),
        )
        art = store_file(conn, name=name, origin="produced", src=io.BytesIO(body),
                         task_id=task["id"], run_id=run["id"])  # fmt: skip
        task = task_ops.require_task(conn, task["id"])
        review = gates.park(conn, task, "review", kind="change", title=f"Review {name}",
                            run_id=run["id"], category="review_gate")  # fmt: skip
    return art, review


def accept(session, proposal_id) -> None:
    r = client_for(session).post(f"/api/proposals/{proposal_id}/resolve",
                                 json={"decision": "accept"})  # fmt: skip
    assert r.status_code == 200, r.text


# --- a person links, lists, unlinks ---------------------------------------------------


def test_link_shows_the_token_once_and_lists_without_it(client, two_tenants):
    a, _ = two_tenants
    row, token = link(a)
    assert token.startswith("snf_") and row["name"] == "Studio" and row["state"] == "new"
    listed = client.get("/api/folder-links").json()
    assert [x["id"] for x in listed["links"]] == [row["id"]]
    assert token not in str(listed) and listed["host"] == settings.public_url.rstrip("/")
    with db.tenant_conn(a) as conn:
        stored = db.query_one(conn, "SELECT * FROM folder_links WHERE id = %s", (row["id"],))
    assert stored["token_hash"] == sha(token.encode()) and token not in str(stored)
    # a second link with the same name keeps its own folder here
    row2, _ = link(a)
    with db.tenant_conn(a) as conn:
        folders = [r["folder"] for r in db.query(conn, "SELECT folder FROM folder_links ORDER BY created_at")]
    assert folders == ["Studio", "Studio 2"] and row2["id"] != row["id"]


def test_another_workspace_neither_sees_nor_unlinks_it(two_tenants):
    a, b = two_tenants
    row, token = link(a)
    cb = client_for(b)
    assert cb.get("/api/folder-links").json()["links"] == []
    assert cb.post(f"/api/folder-links/{row['id']}/unlink").status_code == 404
    assert manifest(door(token), {}).status_code == 200  # still live
    # a project of another workspace cannot be fed
    other = project(b, key="GLX", name="Globex work")
    r = client_for(a).post("/api/folder-links", json={"name": "X", "project_id": str(other["id"])})
    assert r.status_code == 404


def test_member_links_and_only_they_or_the_owner_unlink(two_tenants):
    a, _ = two_tenants
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo",
                 email="mo@acme.test")  # fmt: skip
    mine, _ = link(mo, name="Mo laptop")
    owners, _ = link(a, name="Owner desk")
    listed = client_for(mo).get("/api/folder-links").json()["links"]
    assert {x["name"]: x["can_unlink"] for x in listed} == {"Mo laptop": True, "Owner desk": False}
    assert client_for(mo).post(f"/api/folder-links/{owners['id']}/unlink").status_code == 404
    assert client_for(a).post(f"/api/folder-links/{mine['id']}/unlink").status_code == 200


# --- files in --------------------------------------------------------------------------


def test_manifest_upload_and_a_change_replaces_the_content(two_tenants):
    a, _ = two_tenants
    row, token = link(a)
    c = door(token)
    files = {
        "brief.md": b"# Brief\nShoot Friday.\n",
        "cuts/day 1/notes.txt": b"take 3 is the one",
        "page.html": b"<script>alert(1)</script>",
        ".DS_Store": b"junk",
        "node_modules/x.js": b"junk",
        f"{RESULTS}/old.pdf": b"theirs",
    }
    r = manifest(c, files)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["upload"] == ["brief.md", "cuts/day 1/notes.txt", "page.html"]
    assert sorted(body["skipped"]) == sorted([".DS_Store", "node_modules/x.js", f"{RESULTS}/old.pdf"])
    assert body["in_step"] is False and body["results_folder"] == RESULTS
    for p in body["upload"]:
        r = put(c, p, files[p])
        assert r.status_code == 200, r.text
    again = manifest(c, files).json()
    assert again["upload"] == [] and again["in_step"] is True

    rows = linked_rows(a)
    assert [x["path"] for x in rows] == [
        "inbox/sources/Studio/brief.md", "inbox/sources/Studio/cuts/day 1/notes.txt",
        "inbox/sources/Studio/page.html",
    ]  # fmt: skip
    for x in rows:
        stored = tenant_dir(a.tenant_id) / x["path"]
        assert stored.read_bytes() == files[x["meta"]["relative_path"]]
        assert x["sha256"] == sha(stored.read_bytes()) and x["meta"]["link"] == "Studio"
    assert {x["title"]: x["mime"] for x in rows}["page.html"] == "text/plain"  # never active
    # ordinary files to the rest of the system: listed with their origin, downloadable
    cl = client_for(a)
    listed = cl.get("/api/files?prefix=inbox/sources/Studio").json()
    assert {f["name"] for f in listed["files"]} == {"brief.md", "notes.txt", "page.html"}
    assert all(f["origin"] == "linked" and f["gone"] is False for f in listed["files"])
    brief = next(x for x in rows if x["title"] == "brief.md")
    assert cl.get(f"/api/artifacts/{brief['id']}/download").content == files["brief.md"]
    with db.tenant_conn(a) as conn:
        log = db.query(conn, "SELECT tool, status, user_id FROM tool_call_log ORDER BY created_at")
        state = db.query_one(conn, "SELECT * FROM folder_links WHERE id = %s", (row["id"],))
    assert [(x["tool"], x["status"]) for x in log] == [("folder_links.receive", "ok")] * 3
    assert all(x["user_id"] == a.user_id for x in log)  # acts as the person who linked it
    assert state["device"] == "studio-mac" and state["files"] == 3 and state["in_step"]

    # the person edits a file: same artifact, same key, new content and fingerprint
    files["brief.md"] = b"# Brief\nShoot Saturday instead.\n"
    r = manifest(c, files).json()
    assert r["upload"] == ["brief.md"]
    out = put(c, "brief.md", files["brief.md"]).json()
    assert out["artifact_id"] == str(brief["id"]) and out["replaced"] is True
    after = next(x for x in linked_rows(a) if x["title"] == "brief.md")
    assert after["path"] == brief["path"] and after["sha256"] == sha(files["brief.md"])
    assert (tenant_dir(a.tenant_id) / brief["path"]).read_bytes() == files["brief.md"]
    assert cl.get(f"/api/artifacts/{brief['id']}/download").content == files["brief.md"]
    assert len(linked_rows(a)) == 3


def test_a_project_link_files_under_that_project(two_tenants):
    a, _ = two_tenants
    p = project(a)
    _, token = link(a, name="Shoot", project_id=p["id"])
    c = door(token)
    sync(c, {"plan.md": b"Shoot the intro first."})
    rows = linked_rows(a)
    assert [x["path"] for x in rows] == ["CLP/sources/Shoot/plan.md"]
    assert rows[0]["project_id"] == p["id"]
    # a run that names it reads it as one of the person's own files, while it is still there
    from backend.engine import inputs  # noqa: PLC0415

    with db.tenant_conn(a) as conn:
        t = engine.create_task(conn, project_id=p["id"], title="Follow plan.md", kind="ops")
        assert inputs.named_in(conn, t) == [str(rows[0]["id"])]
        fenced = "\n".join(inputs.read_sources(conn, t).blocks("n0"))
        assert fenced.startswith("<<<UNTRUSTED id=n0") and "Shoot the intro first." in fenced
    sync(c, {})
    with db.tenant_conn(a) as conn:
        assert inputs.named_in(conn, t) == []


def test_a_removed_file_is_marked_not_deleted_and_never_mid_run(two_tenants):
    a, _ = two_tenants
    _, token = link(a)
    c = door(token)
    files = {"keep.txt": b"keep", "drop.txt": b"drop"}
    sync(c, files)
    drop = next(x for x in linked_rows(a) if x["title"] == "drop.txt")
    del files["drop.txt"]
    # a run is in progress: the removal waits
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        t = engine.create_task(conn, project_id=inbox["id"], title="Busy", kind="ops")
        db.execute(conn, "UPDATE tasks SET status = 'running' WHERE id = %s", (t["id"],))
    r = manifest(c, files).json()
    assert r["removed"] == [] and r["in_step"] is False
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT meta FROM artifacts WHERE id = %s", (drop["id"],))[
            "meta"
        ].get("gone_at") is None
        db.execute(conn, "UPDATE tasks SET status = 'done' WHERE id = %s", (t["id"],))
    r = manifest(c, files).json()
    assert r["removed"] == ["drop.txt"] and r["in_step"] is True
    gone = next(x for x in linked_rows(a) if x["title"] == "drop.txt")
    assert gone["meta"]["gone_at"] and (tenant_dir(a.tenant_id) / gone["path"]).is_file()
    listed = client_for(a).get("/api/files").json()["files"]
    assert {f["name"]: f["gone"] for f in listed} == {"keep.txt": False, "drop.txt": True}
    with db.tenant_conn(a) as conn:
        log = [x["tool"] for x in db.query(conn, "SELECT tool FROM tool_call_log")]
    assert log.count("folder_links.mark_gone") == 1  # the held pass did not call it
    # it comes back: brought in again, no longer gone, same artifact
    files["drop.txt"] = b"drop"
    sync(c, files)
    back = next(x for x in linked_rows(a) if x["title"] == "drop.txt")
    assert back["id"] == drop["id"] and "gone_at" not in back["meta"]


# --- results back ----------------------------------------------------------------------


def test_only_accepted_results_are_offered_and_fetched(two_tenants):
    a, _ = two_tenants
    p = project(a)
    _, token = link(a, name="Shoot", project_id=p["id"])
    _, ws_token = link(a, name="Everything")
    c = door(token)
    ok, ok_review = produced(a, p["id"], "cut-720p.mp4", b"accepted bytes")
    waiting, _ = produced(a, p["id"], "cut-1080p.mp4", b"not reviewed yet")
    rejected, rejected_review = produced(a, p["id"], "cut-4k.mp4", b"sent back")
    accept(a, ok_review["id"])
    r = client_for(a).post(f"/api/proposals/{rejected_review['id']}/resolve",
                           json={"decision": "reject", "note": "too big"})  # fmt: skip
    assert r.status_code == 200, r.text

    body = manifest(c, {}).json()
    assert body["download"] == [{"artifact_id": str(ok["id"]), "path": f"{RESULTS}/cut-720p.mp4",
                                 "sha256": sha(b"accepted bytes"), "bytes": 14}]  # fmt: skip
    assert body["in_step"] is False
    got = c.get(f"/api/folder-links/result/{ok['id']}")
    assert got.status_code == 200 and got.content == b"accepted bytes"
    for other in (waiting, rejected):
        assert c.get(f"/api/folder-links/result/{other['id']}").status_code == 404
    # a workspace link files results under the project's name
    ws = manifest(door(ws_token), {}).json()
    assert [d["path"] for d in ws["download"]] == [f"{RESULTS}/Client work/cut-720p.mp4"]

    # the client says where it wrote it: not offered again
    acked = manifest(c, {}, delivered=[{"artifact_id": str(ok["id"]),
                                        "path": f"{RESULTS}/cut-720p.mp4"}]).json()  # fmt: skip
    assert acked["download"] == [] and acked["in_step"] is True
    with db.tenant_conn(a) as conn:
        out = db.query(conn, "SELECT path, artifact_id FROM folder_link_files WHERE direction = 'out'")
        counts = db.query_one(conn, "SELECT results FROM folder_links WHERE name = 'Shoot'")
    assert [(x["path"], x["artifact_id"]) for x in out] == [(f"{RESULTS}/cut-720p.mp4", ok["id"])]
    assert counts["results"] == 1
    # an ack for something never offered, or outside the results folder, is ignored
    manifest(c, {}, delivered=[{"artifact_id": str(waiting["id"]), "path": f"{RESULTS}/x.mp4"},
                               {"artifact_id": str(ok["id"]), "path": "brief.md"}])  # fmt: skip
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM folder_link_files WHERE direction = 'out'")["n"] == 1


# --- what a token can reach --------------------------------------------------------------


def test_a_token_opens_the_link_calls_and_nothing_else(two_tenants):
    a, b = two_tenants
    _, token = link(a)
    c = door(token)
    sync(c, {"a.txt": b"a"})
    art = linked_rows(a)[0]
    for method, path in [
        ("GET", "/api/auth/me"), ("GET", "/api/files"), ("GET", "/api/folder-links"),
        ("POST", "/api/folder-links"), ("GET", f"/api/artifacts/{art['id']}/download"),
        ("GET", "/api/agent/tools"), ("POST", "/api/mcp"), ("GET", "/api/home"),
        ("POST", "/api/files/upload"), ("GET", "/api/access-keys"),
    ]:  # fmt: skip
        r = c.request(method, path, json={})
        assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
    # never another workspace: B's accepted result is not A's to fetch
    pb = project(b, key="GLX", name="Globex work")
    theirs, review = produced(b, pb["id"], "theirs.pdf", b"b only")
    accept(b, review["id"])
    assert c.get(f"/api/folder-links/result/{theirs['id']}").status_code == 404
    assert all(d["artifact_id"] != str(theirs["id"]) for d in manifest(c, {"a.txt": b"a"}).json()["download"])
    # a session (cookie) or an access key is not a link token
    cookie = client_for(a)
    assert cookie.post("/api/folder-links/manifest", json={}).status_code == 401
    key = client_for(a).post("/api/access-keys", json={"name": "k", "scope": "read_write"}).json()
    assert door(key["secret"]).post("/api/folder-links/manifest", json={}).status_code == 401
    # the link tools refuse every caller but the link's own client
    with db.tenant_conn(a) as conn:
        with pytest.raises(tools.GateDenied):
            tools.call("folder_links.mark_gone", {"paths": ["a.txt"]}, conn=conn, session=a)
    agent = door(key["secret"])
    listed = agent.get("/api/agent/tools").json()["tools"]
    assert not [t for t in listed if t["name"].startswith("folder_links.")]
    r = agent.post("/api/agent/tools/call", json={"tool": "folder_links.mark_gone",
                                                  "input": {"paths": ["a.txt"]}})  # fmt: skip
    assert r.status_code == 403
    assert linked_rows(a)[0]["meta"].get("gone_at") is None


def test_unlink_kills_the_token_and_keeps_the_files(client, two_tenants):
    a, _ = two_tenants
    row, token = link(a)
    c = door(token)
    sync(c, {"a.txt": b"a"})
    assert client.post(f"/api/folder-links/{row['id']}/unlink").status_code == 200
    assert manifest(c, {"a.txt": b"a"}).status_code == 401
    assert put(c, "b.txt", b"b").status_code == 401
    assert client.get("/api/folder-links").json()["links"] == []
    rows = linked_rows(a)
    assert [x["title"] for x in rows] == ["a.txt"] and (tenant_dir(a.tenant_id) / rows[0]["path"]).is_file()
    with db.tenant_conn(a) as conn:
        dead = db.query_one(conn, "SELECT token_hash, unlinked_at FROM folder_links WHERE id = %s",
                            (row["id"],))  # fmt: skip
    assert dead["token_hash"] is None and dead["unlinked_at"] is not None


def test_traversal_oversize_and_limits_are_refused(two_tenants, monkeypatch):
    a, _ = two_tenants
    _, token = link(a)
    c = door(token)
    for bad in ("../outside.txt", "a/../../x.txt", ".env", "node_modules/x.js",
                f"{RESULTS}/mine.pdf", "", "a/\x00/b"):  # fmt: skip
        r = put(c, bad, b"x")
        assert r.status_code in (400, 422), (bad, r.status_code, r.text)
    assert put(c, "ok.txt", b"real", declared=sha(b"other")).status_code == 409  # changed while sent
    assert put(c, "ok.txt", b"real", declared="nope").status_code == 422
    monkeypatch.setattr(settings, "upload_max_file_mb", 1)
    big = b"x" * (1024 * 1024 + 1)
    assert put(c, "big.bin", big).status_code == 413
    r = manifest(c, {"big.bin": big}).json()
    assert r["too_large"] == ["big.bin"] and r["upload"] == []
    monkeypatch.setattr(settings, "link_max_files", 2)
    over = manifest(c, {"1": b"1", "2": b"2", "3": b"3"})
    assert over.status_code == 200 and over.json()["left_out"] == 1  # never refused whole
    assert len(over.json()["upload"]) == 2
    assert linked_rows(a) == []
    with db.tenant_conn(a) as conn:
        staged = tenant_dir(a.tenant_id) / ".staging"
        assert not staged.exists() or not [p for p in staged.iterdir() if not p.name.startswith("tmp-")]
        assert db.query(conn, "SELECT 1 FROM folder_link_files") == []
    # a link may hold at most link_max_files files
    sync(c, {"1": b"1", "2": b"2"})
    r = manifest(c, {"1": b"1", "2": b"2"}).json()
    assert r["in_step"] is True
    assert put(c, "3", b"3").status_code == 413


def test_past_the_limit_the_most_relevant_come_in_and_the_rest_is_counted(two_tenants, monkeypatch):
    a, _ = two_tenants
    _, token = link(a)
    c = door(token)
    monkeypatch.setattr(settings, "link_max_files", 3)
    files = {"old.md": (b"old", 1_700_000_000.0), "new.md": (b"new", 1_800_000_000.0),
             "mid.py": (b"mid", 1_750_000_000.0), "clip.mp4": (b"\x00mp4", 1_900_000_000.0),
             "older.txt": (b"older", 1_600_000_000.0)}  # fmt: skip
    entries = [{"path": p, "sha256": sha(b), "bytes": len(b), "modified": t} for p, (b, t) in files.items()]
    r = c.post("/api/folder-links/manifest", json={"files": entries, "delivered": []}).json()
    # text before other files, newest first
    assert r["upload"] == ["new.md", "mid.py", "old.md"] and r["left_out"] == 2
    for p in r["upload"]:
        assert put(c, p, files[p][0]).status_code == 200
    again = c.post("/api/folder-links/manifest", json={"files": entries, "delivered": []}).json()
    assert again["in_step"] is True and again["removed"] == []  # left out is not gone
    listed = client_for(a).get("/api/folder-links").json()["links"]
    assert listed[0]["left_out"] == 2 and listed[0]["files"] == 3
    # build output beside a project file is left out by path alone, with the rest of the skipped
    more = {"package.json": b"{}", "dist/app.js": b"x", "src/app.ts": b"y"}
    r = manifest(c, more).json()
    assert "dist/app.js" in r["skipped"] and "dist/app.js" not in r["upload"]


def test_rate_limit_answers_429(two_tenants, monkeypatch):
    from backend import folder_links  # noqa: PLC0415

    a, _ = two_tenants
    _, token = link(a)
    c = door(token)
    monkeypatch.setitem(folder_links.RATE, "manifest", 2)
    assert [manifest(c, {}).status_code for _ in range(3)] == [200, 200, 429]


# --- the real client, over HTTP -------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Host:
    """The app on a real port (no lifespan: the test pool is already open)."""

    def __init__(self, port: int | None = None):
        import uvicorn  # noqa: PLC0415

        self.port = port or _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=self.port, lifespan="off",
                           log_level="warning")  # fmt: skip
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            assert time.time() < deadline, "server did not start"
            time.sleep(0.05)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


@pytest.fixture
def live_host(db_ready):
    host = Host()
    yield host.url
    host.stop()


def _env() -> dict:
    return {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}


def run_client(host: str, token: str, folder: Path, script: Path = CLIENT) -> subprocess.CompletedProcess:
    return subprocess.run(
        # LINK_CLIENT_PYTHON: run the client on another Python (it supports 3.8+)
        [os.environ.get("LINK_CLIENT_PYTHON", sys.executable), str(script), host, token,
         str(folder), "--once"],
        capture_output=True, text=True, timeout=60, env=_env(),
    )  # fmt: skip


def test_the_client_keeps_a_folder_in_step_both_ways(two_tenants, live_host, tmp_path):
    a, _ = two_tenants
    p = project(a)
    _, token = link(a, name="Shoot", project_id=p["id"])

    # the host serves this exact client
    import httpx  # noqa: PLC0415

    served = httpx.get(f"{live_host}/api/folder-links/client.py")
    assert served.status_code == 200 and served.content == CLIENT.read_bytes()
    there = tmp_path / "other computer"
    there.mkdir()
    script = there / "link.py"
    script.write_bytes(served.content)

    folder = there / "Client work"
    (folder / "footage").mkdir(parents=True)
    (folder / "brief.md").write_text("# Brief\nShoot Friday.\n")
    (folder / "footage" / "take 1.txt").write_text("take one")
    (folder / ".DS_Store").write_bytes(b"junk")
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "x.js").write_text("junk")

    done = run_client(live_host, token, folder, script)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sent brief.md" in done.stdout and "sent footage/take 1.txt" in done.stdout
    assert "in step · 2 files" in done.stdout
    rows = linked_rows(a)
    assert [x["path"] for x in rows] == ["CLP/sources/Shoot/brief.md",
                                         "CLP/sources/Shoot/footage/take 1.txt"]  # fmt: skip
    brief_id = next(x["id"] for x in rows if x["title"] == "brief.md")

    # results come back: the accepted one only, into the results folder, never over theirs
    ok, review = produced(a, p["id"], "cut.mp4", b"the accepted cut")
    produced(a, p["id"], "draft.mp4", b"not reviewed")
    accept(a, review["id"])
    (folder / RESULTS).mkdir()
    (folder / RESULTS / "cut.mp4").write_bytes(b"their own file of the same name")
    # meanwhile they edit one file and remove another
    (folder / "brief.md").write_text("# Brief\nShoot Saturday.\n")
    (folder / "footage" / "take 1.txt").unlink()

    done = run_client(live_host, token, folder, script)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"got {RESULTS}/cut-2.mp4" in done.stdout
    assert "sent brief.md" in done.stdout and "noted as removed footage/take 1.txt" in done.stdout
    assert (folder / RESULTS / "cut.mp4").read_bytes() == b"their own file of the same name"
    assert (folder / RESULTS / "cut-2.mp4").read_bytes() == b"the accepted cut"
    assert not (folder / RESULTS / "draft.mp4").exists()
    rows = {x["title"]: x for x in linked_rows(a)}
    assert rows["brief.md"]["id"] == brief_id  # replaced in place
    stored = tenant_dir(a.tenant_id) / rows["brief.md"]["path"]
    assert stored.read_text() == "# Brief\nShoot Saturday.\n"
    assert rows["take 1.txt"]["meta"].get("gone_at")  # marked, kept
    assert (tenant_dir(a.tenant_id) / rows["take 1.txt"]["path"]).is_file()
    assert set(rows) == {"brief.md", "take 1.txt"}  # results never travel back as sources

    # a third pass: nothing to do, nothing written twice
    done = run_client(live_host, token, folder, script)
    assert done.returncode == 0 and "got " not in done.stdout and "sent " not in done.stdout
    assert sorted(x.name for x in (folder / RESULTS).iterdir()) == ["cut-2.mp4", "cut.mp4"]
    with db.tenant_conn(a) as conn:
        state = db.query_one(conn, "SELECT * FROM folder_links WHERE name = 'Shoot'")
    assert state["in_step"] and state["files"] == 1 and state["results"] == 1
    assert state["device"] == socket.gethostname().removesuffix(".local")[:80]

    # the host away: the client says so and stops with an error in --once
    away = run_client("http://127.0.0.1:9", token, folder, script)
    assert away.returncode == 1 and "host not reachable" in away.stdout
    # unlinked: the client is told and stops
    lid = state["id"]
    assert client_for(a).post(f"/api/folder-links/{lid}/unlink").status_code == 200
    gone = run_client(live_host, token, folder, script)
    assert gone.returncode == 2 and "no longer linked" in gone.stdout
    assert UUID(str(lid))


class Lines:
    """A running client's output, line by line, with a wait."""

    def __init__(self, proc: subprocess.Popen):
        import queue  # noqa: PLC0415

        self.q: queue.Queue[str] = queue.Queue()
        self.seen: list[str] = []

        def pump() -> None:
            for line in proc.stdout:  # type: ignore[union-attr]
                self.q.put(line.rstrip("\n"))

        threading.Thread(target=pump, daemon=True).start()

    def wait_for(self, text: str, timeout: float = 20) -> None:
        import queue  # noqa: PLC0415

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            self.seen.append(line)
            if text in line:
                return
        raise AssertionError(f"never printed {text!r}; printed: {self.seen}")


def test_the_client_leaves_out_what_the_repository_ignores_and_keeps_it_clean(two_tenants, live_host,
                                                                            tmp_path):  # fmt: skip
    """A code repository linked: .gitignore (root and nested) and build output are left
    out, the client's state lives outside the folder, and what it writes back is kept
    out of git through the local exclude file, never .gitignore: the work tree stays clean."""
    import shutil  # noqa: PLC0415

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    a, _ = two_tenants
    p = project(a)
    _, token = link(a, name="Repo", project_id=p["id"])
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "dist").mkdir()
    (repo / "data").mkdir()
    (repo / "src" / "gen").mkdir()
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".gitignore").write_text("data/\n*.log\n!keep.log\n")
    (repo / "src" / ".gitignore").write_text("gen/\n")
    (repo / "package.json").write_text('{"name": "shop"}')
    (repo / "src" / "app.ts").write_text("// TODO: tidy\nexport const x = 1\n")
    (repo / "src" / "gen" / "out.ts").write_text("generated")
    (repo / "dist" / "app.js").write_text("built")
    (repo / "data" / "big.csv").write_text("a,b\n")
    (repo / "debug.log").write_text("noise")
    (repo / "keep.log").write_text("kept")
    (repo / ".env").write_text("SECRET=1")
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\n")
    git = lambda *args: subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,  # noqa: E731
                                       check=True, env={**_env(), "GIT_CONFIG_GLOBAL": os.devnull})  # fmt: skip
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
    script = repo / ".second-self-link.py"  # as the run lines fetch it: inside the folder
    script.write_bytes(CLIENT.read_bytes())

    ok, review = produced(a, p["id"], "notes.md", b"the accepted notes")
    accept(a, review["id"])
    done = run_client(live_host, token, repo, script)
    assert done.returncode == 0, done.stdout + done.stderr
    sent = sorted(x["meta"]["relative_path"] for x in linked_rows(a))
    assert sent == [".github/workflows/ci.yml", "keep.log", "package.json", "src/app.ts"]
    assert f"got {RESULTS}/notes.md" in done.stdout and "kept out of git" in done.stdout
    assert (repo / RESULTS / "notes.md").read_bytes() == b"the accepted notes"
    # nothing of the client's own in the folder, and the work tree is clean
    assert not [x for x in os.listdir(repo) if x.startswith(".second-self-link-")]
    assert git("status", "--porcelain").stdout == ""
    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert f"/{RESULTS}/" in exclude and "/.second-self-link.py" in exclude
    assert (repo / ".gitignore").read_text() == "data/\n*.log\n!keep.log\n"
    assert os.listdir(os.environ["LINK_STATE_DIR"])  # its state: in its own place
    again = run_client(live_host, token, repo, script)
    assert again.returncode == 0 and "kept out of git" not in again.stdout  # once
    assert exclude == (repo / ".git" / "info" / "exclude").read_text()


def test_the_running_client_follows_changes_and_waits_out_the_host(two_tenants, tmp_path):
    a, _ = two_tenants
    _, token = link(a)
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "a.txt").write_text("a")
    host = Host()
    proc = subprocess.Popen(
        [os.environ.get("LINK_CLIENT_PYTHON", sys.executable), str(CLIENT), host.url, token,
         str(folder), "--every", "1"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=_env(),
    )  # fmt: skip
    out = Lines(proc)
    try:
        out.wait_for("in step · 1 file")
        (folder / "b.txt").write_text("b")
        out.wait_for("sent b.txt")
        out.wait_for("in step · 2 files")
        host.stop()  # the host goes away: one line, then quiet retries
        out.wait_for("host not reachable; trying again")
        (folder / "c.txt").write_text("c")
        host = Host(port=host.port)
        out.wait_for("host is back", timeout=30)
        out.wait_for("sent c.txt")
        assert sum("not reachable" in x for x in out.seen) == 1
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        host.stop()
    assert sorted(x["title"] for x in linked_rows(a)) == ["a.txt", "b.txt", "c.txt"]


# --- the work comes back; the file's own time; what changed since -----------------------


def test_an_accepted_result_comes_back_as_a_file_and_says_when_its_notes_changed(two_tenants):
    from backend import worker  # noqa: PLC0415

    a, _ = two_tenants
    p = project(a)
    _, token = link(a, name="Notes", project_id=p["id"])
    c = door(token)
    notes = {"week-07-notes.txt": b"Week 7 notes\nClient A: audit summary sent.\n"}
    r = manifest(c, notes)
    assert r.status_code == 200
    when = 1_763_251_200.0  # the file's own mtime, as its computer says
    up = c.put("/api/folder-links/file", content=notes["week-07-notes.txt"],
               headers={"X-Path": quote("week-07-notes.txt", safe=""),
                        "X-Sha256": sha(notes["week-07-notes.txt"]), "X-Modified": str(when)})  # fmt: skip
    assert up.status_code == 200, up.text
    [row] = linked_rows(a)
    assert row["meta"]["modified_at"].startswith("2025-11-16")
    files = client_for(a).get("/api/files").json()["files"]
    assert [f["modified_at"] for f in files if f["artifact_id"] == str(row["id"])][0].startswith("2025-11-16")

    with db.tenant_conn(a) as conn:
        t = engine.insert_task(conn, project_id=p["id"], title="Write this week's update for Client A",
                               kind="build", stage="run",
                               spec={"instructions": "Write this week's update for Client A"})  # fmt: skip
    worker.tick()
    with db.tenant_conn(a) as conn:
        review = db.query_one(conn, "SELECT * FROM proposals WHERE task_id = %s AND status = 'pending'",
                              (t["id"],))  # fmt: skip
    assert review["payload"]["used"] == "From week-07-notes.txt"
    accept(a, review["id"])

    body = manifest(c, notes).json()
    [d] = body["download"]
    assert d["path"].startswith(f"{RESULTS}/") and d["path"].endswith("Write-this-week-s-update-for-Client-A.md")
    got = c.get(f"/api/folder-links/result/{d['artifact_id']}")
    assert got.status_code == 200 and got.content.startswith(b"# Write this week")  # the work, as accepted
    home = client_for(a).get("/api/home").json()
    assert not home["done_today"][0].get("changed_since")
    assert all(x["kind"] != "file" or x["task"] for x in home["results"])  # what was linked is not "done"

    # the notes change on their computer: the accepted update says so, quietly
    changed = {"week-07-notes.txt": b"Week 7 notes\nClient A: audit summary sent. Cold store next.\n"}
    sync(c, changed)
    home = client_for(a).get("/api/home").json()
    assert home["done_today"][0]["changed_since"] == ["week-07-notes.txt"]
    view = client_for(a).get(f"/api/proposals/{review['id']}").json()
    assert view["changed_since"] == ["week-07-notes.txt"]
