"""Git sources: a repository brought in by its address, pulled by the host itself.

Never the network: each test builds a throwaway repository in ``tmp_path`` and
pulls it through the test seam (``Address.local_repository``, and
``git_sources._address`` for the stored address); the public validator still
refuses every local path. The tracked files come in by the linked-folder path:
the same ignore rules, the audited ``folder_links.receive`` / ``mark_gone``."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import pytest

from backend import auth, db, folder_links, git_sources, tools, worker
from backend.config import settings
from backend.git_sources import Address
from backend.packs.artifacts import tenant_dir
from backend.session import Role, Session

from .test_packs_api import client_for

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


@pytest.fixture(autouse=True)
def _local_seam(monkeypatch):
    """A stored file:// address is a repository in tmp_path (tests only)."""
    def local(stored: str) -> Address:
        assert stored.startswith("file://")
        return Address(url=stored, name="x", local=True)

    monkeypatch.setattr(git_sources, "_address", local)


def git(repo: Path, *args: str) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": str(repo.parent), "GIT_CONFIG_NOSYSTEM": "1",
           "LC_ALL": "C"}  # fmt: skip
    cfg = ["-c", "user.name=Test", "-c", "user.email=test@example.test", "-c",
           "init.defaultBranch=main", "-c", "commit.gpgsign=false"]  # fmt: skip
    out = subprocess.run(["git", *cfg, "-C", str(repo), *args], env=env, check=True,
                         capture_output=True, text=True)  # fmt: skip
    return out.stdout


def write(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "notes"
    r.mkdir()
    git(r, "init", "-q")
    write(r, "README.md", "# Notes\nFirst.\n")
    write(r, "src/app.py", "print('hi')\n")
    write(r, ".gitignore", "secret.env\nout/\n")
    write(r, "secret.env", "TOKEN=nope\n")  # ignored: never committed
    write(r, "out/build.txt", "made\n")  # ignored folder
    write(r, "node_modules/dep/index.js", "dep\n")  # a dependency folder, even when committed
    (tmp_path / "outside.txt").write_text("OUTSIDE SECRET\n")
    os.symlink(tmp_path / "outside.txt", r / "link.txt")  # never followed
    git(r, "add", ".")
    git(r, "add", "-f", "node_modules/dep/index.js")
    git(r, "commit", "-qm", "one")
    return r


def add(session, repo: Path, project_id=None) -> dict:
    link, token = folder_links.create(session, address=Address.local_repository(repo),
                                      project_id=project_id)  # fmt: skip
    assert token is None and link["kind"] == "git" and link["state"] == "catching_up"
    return link


def due(session, link_id) -> None:
    with db.tenant_conn(session) as conn:
        db.execute(conn, "UPDATE folder_links SET next_pull_at = now() WHERE id = %s", (link_id,))


def pull(session, link: dict) -> bool:
    return git_sources.pull(session.tenant_id, UUID(link["id"]))


def kept(session) -> dict[str, dict]:
    with db.tenant_conn(session) as conn:
        rows = db.query(conn, "SELECT * FROM artifacts WHERE origin = 'linked' ORDER BY path")
    return {r["meta"]["relative_path"]: r for r in rows}


def row(session, link: dict) -> dict:
    with db.tenant_conn(session) as conn:
        return db.query_one(conn, "SELECT * FROM folder_links WHERE id = %s", (link["id"],))


def listed(session, link: dict) -> dict:
    return next(x for x in folder_links.list_for(session) if x["id"] == link["id"])


def test_first_pull_brings_the_tracked_files_and_leaves_out_the_rest(two_tenants, repo):
    a, b = two_tenants
    link = add(a, repo)
    assert pull(a, link) is True
    files = kept(a)
    assert sorted(files) == ["README.md", "link.txt", "src/app.py"]
    assert all(f["path"].startswith("inbox/sources/notes/") for f in files.values())
    stored = tenant_dir(a.tenant_id) / files["README.md"]["path"]
    assert stored.read_text() == "# Notes\nFirst.\n"
    # a link in the repository comes in as the plain text git keeps, never what it points at
    assert "OUTSIDE SECRET" not in (tenant_dir(a.tenant_id) / files["link.txt"]["path"]).read_text()
    shown = listed(a, link)
    assert shown["state"] == "in_step" and shown["files"] == 3 and shown["failure"] is None
    assert shown["in_step_at"] and shown["address"] == Address.local_repository(repo).url
    r = row(a, link)
    assert r["head"] == git(repo, "rev-parse", "HEAD").strip() and r["token_hash"] is None
    clone = git_sources.clone_dir(a.tenant_id, UUID(link["id"]))
    assert (clone / ".git").is_dir() and Path(settings.data_dir) in clone.parents
    assert not str(clone).startswith(str(tenant_dir(a.tenant_id)))  # not among stored files
    with db.tenant_conn(a) as conn:
        log = db.query(conn, "SELECT tool, status, user_id FROM tool_call_log")
    assert [(x["tool"], x["status"]) for x in log] == [("folder_links.receive", "ok")] * 3
    assert all(x["user_id"] == a.user_id for x in log)  # acts as the person who added it
    # another workspace sees none of it
    assert folder_links.list_for(b) == [] and kept(b) == {}


def test_a_new_commit_updates_the_copy_and_a_removed_file_is_marked_gone(two_tenants, repo):
    a, _ = two_tenants
    link = add(a, repo)
    pull(a, link)
    before = kept(a)
    write(repo, "README.md", "# Notes\nSecond.\n")
    write(repo, "docs/plan.md", "Plan.\n")
    git(repo, "rm", "-q", "src/app.py")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "two")
    assert pull(a, link) is False  # not due yet
    due(a, link["id"])
    assert pull(a, link) is True
    after = kept(a)
    assert after["README.md"]["id"] == before["README.md"]["id"]  # same artifact, new content
    assert (tenant_dir(a.tenant_id) / after["README.md"]["path"]).read_text() == "# Notes\nSecond.\n"
    assert after["README.md"]["sha256"] != before["README.md"]["sha256"]
    assert "docs/plan.md" in after
    gone = after["src/app.py"]
    assert gone["meta"]["gone_at"] and (tenant_dir(a.tenant_id) / gone["path"]).is_file()
    assert row(a, link)["head"] == git(repo, "rev-parse", "HEAD").strip()
    assert listed(a, link)["state"] == "in_step" and listed(a, link)["files"] == 3


def test_an_unmoved_head_is_only_looked_at(two_tenants, repo, monkeypatch):
    a, _ = two_tenants
    link = add(a, repo)
    pull(a, link)
    first = row(a, link)["in_step_at"]

    def no_fetch(*_a, **_k):
        raise AssertionError("fetched although the head did not move")

    monkeypatch.setattr(git_sources, "fetch", no_fetch)
    monkeypatch.setattr(folder_links, "take_in", no_fetch)
    due(a, link["id"])
    assert worker.pull_sources() == 1  # the worker's find-work picks it up
    again = row(a, link)
    assert again["in_step_at"] > first and again["failure"] is None
    assert again["next_pull_at"] is None and worker._find_pulls() == []  # no clock


def test_a_failure_is_one_plain_line(two_tenants, tmp_path, monkeypatch):
    a, _ = two_tenants
    link = add(a, tmp_path / "missing")
    pull(a, link)
    shown = listed(a, link)
    assert shown["state"] == "failed" and shown["failure"] == git_sources.NOT_FOUND
    # past the size ceiling: cut off, nothing kept
    r = tmp_path / "big"
    r.mkdir()
    git(r, "init", "-q")
    write(r, "a.txt", "x" * 4096)
    git(r, "add", ".")
    git(r, "commit", "-qm", "one")
    monkeypatch.setattr(settings, "git_max_mb", 0)
    big = add(a, r)
    pull(a, big)
    assert listed(a, big)["failure"] == git_sources.too_large() and kept(a) == {}
    assert not git_sources.clone_dir(a.tenant_id, UUID(big["id"])).exists()


def test_only_the_owner_adds_a_repository_and_the_answer_comes_at_once(two_tenants, monkeypatch):
    a, _ = two_tenants
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo",
                 email="mo@acme.test")  # fmt: skip
    pulled: list[tuple] = []
    monkeypatch.setattr(git_sources, "pull", lambda t, i: pulled.append((t, i)))
    address = "https://example.test/team/notes.git"
    r = client_for(mo).post("/api/folder-links", json={"address": address})
    assert r.status_code == 403
    assert client_for(mo).get("/api/folder-links").json()["can_pull"] is False
    with pytest.raises(PermissionError):
        folder_links.create(mo, address=git_sources.parse_address(address))
    assert pulled == [] and folder_links.list_for(a) == []

    owner = client_for(a)
    assert owner.get("/api/folder-links").json()["can_pull"] is True
    r = owner.post("/api/folder-links", json={"address": address})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token"] is None and body["link"]["name"] == "notes"
    assert body["link"]["state"] == "catching_up" and body["link"]["kind"] == "git"
    assert pulled == [(a.tenant_id, UUID(body["link"]["id"]))]  # after the answer
    again = owner.post("/api/folder-links", json={"address": address})
    assert again.status_code == 422 and again.json()["detail"] == "Already added"
    for bad in ("file:///etc", "/srv/repo", "ext::sh -c x", "--upload-pack=x", "https://u:p@h/a/b"):
        assert owner.post("/api/folder-links", json={"address": bad}).status_code == 422
    assert len(pulled) == 1


def test_smart_drop_adds_each_address_once_and_a_folders_remote_without_its_sign_in(
    two_tenants, monkeypatch
):
    """``POST /folder-links/found``: pasted text with several addresses among other
    words, then the same repositories in other forms, then a dropped repository
    folder's git config. Nothing to choose; nothing pulled twice."""
    a, b = two_tenants
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo",
                 email="mo@acme.test")  # fmt: skip
    pulled: list[tuple] = []
    monkeypatch.setattr(git_sources, "pull", lambda t, i: pulled.append((t, i)))
    owner = client_for(a)

    # words alone: nothing found, for anyone; nothing added
    for who in (owner, client_for(mo)):
        r = who.post("/api/folder-links/found", json={"text": "We make short courses: one a week"})
        assert r.status_code == 200 and r.json() == {"found": 0, "links": [], "added": [], "refused": []}

    text = ("Our repos: https://example.test/team/site/tree/main,\n"
            "git@example.test:team/api.git and the docs (https://example.test/team/docs)")  # fmt: skip
    assert client_for(mo).post("/api/folder-links/found", json={"text": text}).status_code == 403
    r = owner.post("/api/folder-links/found", json={"text": text})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] == 3 and [x["name"] for x in body["links"]] == ["site", "api", "docs"]
    assert [x["address"] for x in body["links"]] == [
        "https://example.test/team/site", "git@example.test:team/api.git", "https://example.test/team/docs"]
    assert body["added"] == [x["id"] for x in body["links"]] and len(pulled) == 3

    # the same repositories in other forms come back as they are; one new one is added
    again = owner.post("/api/folder-links/found", json={
        "text": "https://example.test/team/api https://example.test/team/site.git https://example.test/team/blog"})
    got = again.json()
    assert [x["name"] for x in got["links"]] == ["api", "site", "blog"]
    assert got["links"][0]["id"] == body["links"][1]["id"] and len(got["added"]) == 1
    assert len(pulled) == 4

    # a dropped repository folder: its origin, never the sign-in in it
    config = '[remote "origin"]\n\turl = https://me:s3cret@example.test/me/notes.git\n'
    r = owner.post("/api/folder-links/found", json={"config": config})
    link = r.json()["links"][0]
    assert link["address"] == "https://example.test/me/notes.git" and r.json()["added"] == [link["id"]]
    with db.tenant_conn(a) as conn:
        stored = db.query(conn, "SELECT address FROM folder_links")
    assert all("s3cret" not in (x["address"] or "") for x in stored)
    # dropped again after a pull that did not work: tried again, not added twice
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE folder_links SET failure = 'Can''t reach it', next_pull_at = NULL "
                   "WHERE id = %s", (link["id"],))  # fmt: skip
    r = owner.post("/api/folder-links/found", json={"config": config}).json()
    assert r["added"] == [] and r["links"][0]["id"] == link["id"]
    assert r["links"][0]["state"] == "catching_up" and len(pulled) == 6
    # no remote this host can pull: nothing found (the folder's files come in instead)
    local = '[remote "origin"]\n\turl = /srv/git/notes.git\n'
    assert owner.post("/api/folder-links/found", json={"config": local}).json()["found"] == 0
    assert folder_links.list_for(b) == []  # the other workspace sees none of it


def test_unlink_stops_pulling_and_removes_the_clone(two_tenants, repo):
    a, _ = two_tenants
    link = add(a, repo)
    pull(a, link)
    clone = git_sources.clone_dir(a.tenant_id, UUID(link["id"]))
    assert clone.is_dir()
    r = client_for(a).post(f"/api/folder-links/{link['id']}/unlink")
    assert r.status_code == 200 and r.json()["links"] == []
    assert not clone.exists()
    due(a, link["id"])
    assert worker._find_pulls() == [] and pull(a, link) is False
    assert sorted(kept(a)) == ["README.md", "link.txt", "src/app.py"]  # files brought in stay


def test_a_source_is_pulled_when_its_project_is_used_and_not_otherwise(two_tenants, repo):
    a, _ = two_tenants
    link = add(a, repo)
    pull(a, link)
    write(repo, "README.md", "# Notes\nThird.\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "three")
    assert worker.pull_sources() == 0  # nothing pulls on its own
    assert "Third" not in (tenant_dir(a.tenant_id) / kept(a)["README.md"]["path"]).read_text()
    # looked at a moment ago: a burst of work does not look again
    assert git_sources.refresh(a.tenant_id, None) == 0
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE folder_links SET last_seen_at = now() - interval '5 minutes'")
    assert git_sources.refresh(a.tenant_id, None) == 1  # work is starting: now it pulls
    assert "Third" in (tenant_dir(a.tenant_id) / kept(a)["README.md"]["path"]).read_text()
    assert row(a, link)["next_pull_at"] is None


def test_setup_reads_a_pulled_repository_like_dropped_files(two_tenants, repo):
    from backend import onboarding

    a, b = two_tenants
    link = add(a, repo)
    pull(a, link)
    with db.tenant_conn(a) as conn:
        files = {f["relative_path"]: f for f in onboarding._source_files(conn, [link["id"]])}
    assert sorted(files) == ["notes/README.md", "notes/link.txt", "notes/src/app.py"]
    assert "First." in files["notes/README.md"]["text"]
    with db.tenant_conn(b) as conn:  # another workspace reads none of it
        assert onboarding._source_files(conn, [link["id"]]) == []



# --- what a server's git may reach, and with whose sign-in ------------------------------------


def test_a_server_never_pulls_from_its_own_network(monkeypatch):
    """On a server a workspace's repository address must not reach the server's
    own machine, its private network or a cloud's metadata address; git is
    never started for one."""
    ran: list = []
    monkeypatch.setattr(git_sources, "_run", lambda cmd, **k: ran.append(cmd) or "")
    monkeypatch.setattr(settings, "app_env", "prod")
    for raw in ("https://10.0.0.5/team/x.git", "ssh://git@127.0.0.1/x.git", "git@[0:0:0:0:0:0:0:1]:x.git",
                "https://169.254.169.254/latest", "https://[fd00:ec2:0:0:0:0:0:254]/x"):  # fmt: skip
        addr = git_sources.parse_address(raw)
        with pytest.raises(git_sources.PullFailed) as e:
            git_sources.remote_head(addr)
        assert e.value.said == git_sources.NOT_OPENED, raw
        with pytest.raises(git_sources.PullFailed):
            git_sources.fetch(addr, Path("/nonexistent/clone"))
    # a public name that resolves inside the network is refused the same way
    monkeypatch.setattr("backend.netguard.socket.getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("192.168.1.4", 443))])  # fmt: skip
    with pytest.raises(git_sources.PullFailed) as e:
        git_sources.remote_head(git_sources.parse_address("git@git.example.test:team/x.git"))
    assert e.value.said == git_sources.NOT_OPENED and ran == []
    # a public address is pulled
    monkeypatch.setattr("backend.netguard.socket.getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("140.82.112.3", 443))])  # fmt: skip
    with pytest.raises(git_sources.PullFailed):  # the stub answers no HEAD
        git_sources.remote_head(git_sources.parse_address("https://git.example.test/team/x.git"))
    assert len(ran) == 1 and "http.followRedirects=false" in ran[0]


def test_on_its_own_computer_the_local_network_is_fine(monkeypatch):
    ran: list = []
    monkeypatch.setattr(git_sources, "_run", lambda cmd, **k: ran.append(cmd) or "")
    with pytest.raises(git_sources.PullFailed):  # the stub answers no HEAD
        git_sources.remote_head(git_sources.parse_address("https://192.168.1.4/team/x.git"))
    assert len(ran) == 1 and "http.followRedirects=false" not in ran[0]
    with pytest.raises(git_sources.PullFailed) as e:  # metadata: never
        git_sources.remote_head(git_sources.parse_address("https://169.254.169.254/x"))
    assert e.value.said == git_sources.NOT_OPENED and len(ran) == 1


def test_a_servers_git_uses_none_of_the_operators_sign_ins(tmp_path, monkeypatch):
    """The operator's stored git sign-in (a credential helper in their home)
    and ssh agent are this computer's; on a server they never reach a
    workspace's pull. On a person's own computer they do (that is how a
    private repository works there)."""
    home = tmp_path / "operator"
    home.mkdir()
    (home / ".gitconfig").write_text("[credential]\n\thelper = store\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SSH_AUTH_SOCK", str(tmp_path / "agent.sock"))
    addr = Address.local_repository(tmp_path)
    ask = git_sources._git(addr, "config", "--get", "credential.helper")
    assert git_sources._run(ask, key=None, timeout=30).strip() == "store"  # own computer
    monkeypatch.setattr(settings, "app_env", "prod")
    with pytest.raises(git_sources.PullFailed):  # not set: git exits 1
        git_sources._run(ask, key=None, timeout=30)
    env = git_sources._env()
    assert "SSH_AUTH_SOCK" not in env and env["HOME"] != str(home)
    assert not any(Path(env["HOME"]).iterdir())
    assert "IdentityAgent=none" in env["GIT_SSH_COMMAND"] and "-F /dev/null" in env["GIT_SSH_COMMAND"]
