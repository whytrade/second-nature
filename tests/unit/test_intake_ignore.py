"""What a folder leaves out when it comes in, and what comes first past a limit.
The host's rules and the linked folder's client (one standard-library file
with its own copy) must agree, case by case. No database."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from backend.intake_ai import ignore

CLIENT = Path(__file__).resolve().parents[2] / "scripts" / "link.py"
GITIGNORE = """# build
*.log
!keep.log
/dist
build/
docs/**/*.tmp
**/cache
foo/bar
\\#hash
"""
CASES = [
    ("a.log", False, True), ("x/a.log", False, True), ("keep.log", False, False),
    ("dist", True, True), ("x/dist", True, False), ("build", True, True), ("x/build", True, True),
    ("build", False, False), ("docs/a/b/c.tmp", False, True), ("docs/c.tmp", False, True),
    ("a/b/cache", True, True), ("foo/bar", False, True), ("x/foo/bar", False, False),
    ("#hash", False, True), ("sub/local.txt", False, True), ("sub/z.log", False, False),
    ("local.txt", False, False),
]  # fmt: skip


def _client():
    spec = importlib.util.spec_from_file_location("link_client", CLIENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("rules", ["host", "client"])
def test_gitignore_lines_mean_what_they_mean_in_git(rules):
    git = (ignore.GitIgnore if rules == "host" else _client().GitIgnore)()
    git.add("", GITIGNORE)
    git.add("sub", "local.txt\n!*.log\n")  # deeper lines win
    got = [(p, d, git.ignored(p, d)) for p, d, _ in CASES]
    assert got == CASES


def test_hidden_dependency_and_build_folders():
    leave = ignore.leave_out
    assert leave(".env", is_dir=False) and leave("a/.git", is_dir=True)
    assert leave("web/node_modules", is_dir=True) and leave("x/__pycache__", is_dir=True)
    assert leave("pkg.egg-info", is_dir=True) and leave("a/b.pyc", is_dir=False)
    # CI config is the one hidden place that comes in
    assert not leave(".github", is_dir=True) and not leave(".github/workflows/ci.yml", is_dir=False)
    assert leave(".github/FUNDING.yml", is_dir=False) and leave(".github/ISSUE_TEMPLATE", is_dir=True)
    assert not leave(".gitlab-ci.yml", is_dir=False) and not leave(".circleci/config.yml", is_dir=False)
    # build output only beside a project file: a "build" folder elsewhere is someone's work
    assert leave("dist", is_dir=True, siblings={"package.json", "dist"})
    assert leave("target", is_dir=True, siblings={"Cargo.toml"})
    assert not leave("build", is_dir=True, siblings={"plans.pdf", "build"})
    assert not leave("dist", is_dir=False, siblings={"package.json"})


def test_paths_alone_at_the_host():
    kept, left = ignore.prune([
        "r/package.json", "r/dist/a.js", "r/src/a.ts", "r/.env", "r/.github/workflows/ci.yml",
        "r/.github/FUNDING.yml", "x/build/plan.pdf", "v/pyvenv.cfg", "v/lib/x.py", "node_modules/a.js",
    ])  # fmt: skip
    assert kept == ["r/package.json", "r/src/a.ts", "r/.github/workflows/ci.yml", "x/build/plan.pdf"]
    assert left == ["r/dist/a.js", "r/.env", "r/.github/FUNDING.yml", "v/pyvenv.cfg", "v/lib/x.py",
                    "node_modules/a.js"]  # fmt: skip


def test_past_a_limit_text_first_newest_first():
    items = [("clip.mp4", 9.0), ("old.md", 1.0), ("new.py", 5.0), ("photo.jpg", 8.0), ("mid.txt", 3.0)]
    kept, left = ignore.most_relevant(items, 3, path=lambda x: x[0], modified=lambda x: x[1])
    assert [x[0] for x in kept] == ["new.py", "mid.txt", "old.md"] and left == 2
    client = _client()
    ranked = sorted(items, key=lambda x: client.relevance(x[0], x[1]))
    assert [x[0] for x in ranked[:3]] == ["new.py", "mid.txt", "old.md"]


def test_a_walk_follows_the_folders_own_gitignore_files(tmp_path):
    (tmp_path / "src" / "gen").mkdir(parents=True)
    (tmp_path / "venv-x").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / ".gitignore").write_text("*.log\n")
    (tmp_path / "src" / ".gitignore").write_text("gen/\n")
    for rel in ("package.json", "a.log", "src/app.ts", "src/gen/x.ts", "venv-x/pyvenv.cfg",
                "venv-x/lib.py", "dist/app.js", ".env"):  # fmt: skip
        (tmp_path / rel).write_text("x")
    host = sorted(rel for rel, _ in ignore.walk(str(tmp_path)))
    assert host == ["package.json", "src/app.ts"]
    client = _client()
    assert sorted(client.scan(str(tmp_path), set(), client.RESULTS)) == host
