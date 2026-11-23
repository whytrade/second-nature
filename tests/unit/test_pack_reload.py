"""Plugging into a running app: a pack's files change and its tools and views
follow on the next ask, through the real loader (no restart, no re-import, no DB).
Each test works in a temporary packs folder holding one pack, ``scratch``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend import packs, tools
from backend.packs import views

HEAD = '''from __future__ import annotations

from pydantic import BaseModel

from backend.tools import tool


class In(BaseModel):
    limit: int = 10


class Item(BaseModel):
    name: str
    url: str


class Out(BaseModel):
    items: list[Item]
'''

PACK_TOML = 'key = "scratch"\nname = "Scratch"\nversion = "0.1.0"\ndescription = "test pack"\n'


def tool_src(name: str, what: str = "list") -> str:
    return f'''

@tool(name="scratch.{name}", description="test: {what} {name}", effect="read", pack="scratch")
def {name}(inp: In) -> Out:
    return Out(items=[Item(name="{name} one", url="/api/x")])
'''


def view_src(key: str, read: str, title: str = "name") -> str:
    return f'''
[[view]]
key = "{key}"
name = "{key.title()}"
mark = "list"

  [[view.section]]
  key = "all"
  name = "All"
  read = "{read}"
  rows = "items"
  title = "{title}"
'''


def write(path: Path, text: str) -> None:
    """Write, and make sure the change time moves even within one clock tick."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text, encoding="utf-8")
    if path.stat().st_mtime_ns <= before:
        os.utime(path, ns=(before + 1_000_000, before + 1_000_000))


def make_scratch(root: Path, monkeypatch) -> Path:
    """Point the loader at ``root`` holding one pack, after the real packs loaded."""
    tools.load_all()
    monkeypatch.setattr(packs, "PACKS_DIR", root)
    folder = root / "scratch"
    folder.mkdir()
    write(folder / "pack.toml", PACK_TOML)
    write(folder / "tools.py", HEAD + tool_src("notes"))
    (folder / "SKILL.md").write_text("---\nname: scratch\ndescription: test\n---\n")
    return folder


def put_back(monkeypatch) -> None:
    monkeypatch.undo()
    packs.load_tools()  # the real packs load again; scratch's tools go with its folder
    assert "scratch.notes" not in {t.name for t in tools.list_tools()}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    yield make_scratch(tmp_path, monkeypatch)
    put_back(monkeypatch)


def names(pack: str = "scratch") -> set[str]:
    return {t.name for t in tools.list_tools(pack=pack)}


def test_a_tool_and_view_added_after_first_load_show_on_the_next_ask(scratch):
    write(scratch / "views.toml", view_src("notes", "scratch.notes"))
    assert [v.key for v in views.views_of("scratch")] == ["notes"]

    # what a person's agent does next: one more tool, one more view; nothing restarts
    write(scratch / "tools.py", HEAD + tool_src("notes") + tool_src("pins"))
    write(scratch / "views.toml", view_src("notes", "scratch.notes") + view_src("pins", "scratch.pins"))
    assert [v.key for v in views.views_of("scratch")] == ["notes", "pins"]
    assert views.failures_of("scratch") == ()
    assert tools.get("scratch.pins").pack == "scratch" and names() == {"scratch.notes", "scratch.pins"}


def test_a_new_tool_is_found_by_name_without_listing_first(scratch):
    tools.load_all()
    write(scratch / "tools.py", HEAD + tool_src("notes") + tool_src("pins"))
    assert tools.get("scratch.pins").effect == "read"  # a miss loads changed packs again


def test_an_edited_tool_replaces_the_old_and_a_removed_one_goes_away(scratch):
    write(scratch / "tools.py", HEAD + tool_src("notes") + tool_src("pins"))
    tools.load_all()
    old = tools.get("scratch.notes")
    write(scratch / "tools.py", HEAD + tool_src("notes", "show"))
    tools.load_all()
    assert tools.get("scratch.notes") is not old
    assert tools.get("scratch.notes").description == "test: show notes"
    assert names() == {"scratch.notes"}
    with pytest.raises(tools.ToolNotFound):
        tools.get("scratch.pins")

    (scratch / "tools.py").unlink()
    packs.load_tools()
    assert names() == set()


def test_a_view_that_does_not_check_hides_only_itself_and_says_why(scratch):
    write(scratch / "views.toml", view_src("notes", "scratch.notes")
          + view_src("broken", "scratch.notes", title="headline"))  # fmt: skip
    assert [v.key for v in views.views_of("scratch")] == ["notes"]
    [f] = views.failures_of("scratch")
    assert f.key == "broken"
    assert f.reason == ("Rows of 'scratch.notes' have no field 'headline' "
                        "(scratch/views.toml view 'broken' section 'all').")  # fmt: skip


def test_a_tools_file_that_does_not_load_keeps_what_it_had_and_says_why(scratch):
    tools.load_all()
    kept = tools.get("scratch.notes")
    write(scratch / "tools.py", HEAD + tool_src("notes") + tool_src("pins") + "\nboom(\n")
    write(scratch / "views.toml", view_src("notes", "scratch.notes") + view_src("pins", "scratch.pins"))
    assert [v.key for v in views.views_of("scratch")] == ["notes"]
    assert tools.get("scratch.notes") is kept and names() == {"scratch.notes"}
    whole, pins = views.failures_of("scratch")
    assert whole.key is None and whole.reason.startswith("scratch/tools.py does not load (line ")
    assert "SyntaxError" in whole.reason
    assert pins.key == "pins" and "no tool named 'scratch.pins'" in pins.reason.lower()

    write(scratch / "tools.py", HEAD + tool_src("notes") + tool_src("pins"))  # fixed
    assert [v.key for v in views.views_of("scratch")] == ["notes", "pins"]
    assert packs.load_error("scratch") is None and views.failures_of("scratch") == ()


@pytest.mark.parametrize(
    ("src", "says"),
    [
        (tool_src("x").replace('pack="scratch"', 'pack="core"'), "it must be pack='scratch'"),
        (tool_src("x").replace('name="scratch.x"', 'name="tasks.create"'), "already registered"),
        (tool_src("notes"), "registered twice"),
    ],
)
def test_a_pack_cannot_register_for_another_or_take_a_name(scratch, src, says):
    tools.load_all()
    kept = tools.get("tasks.create")
    write(scratch / "tools.py", HEAD + tool_src("notes") + src)
    packs.load_tools()
    assert says in (packs.load_error("scratch") or "")
    assert tools.get("tasks.create") is kept and kept.pack == "core"
    assert names() == {"scratch.notes"} and names("core") >= {"tasks.create"}


def test_only_the_packs_own_tools_file_is_run(scratch, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "tools.py"
    outside.write_text(HEAD + tool_src("outside"), encoding="utf-8")
    tools.load_all()
    (scratch / "tools.py").unlink()
    (scratch / "tools.py").symlink_to(outside)
    packs.load_tools()
    assert "leads outside packs/scratch/" in (packs.load_error("scratch") or "")
    with pytest.raises(tools.ToolNotFound):
        tools.get("scratch.outside")


def test_a_pack_folder_added_later_is_found(scratch):
    other = scratch.parent / "later"
    other.mkdir()
    write(other / "pack.toml", PACK_TOML.replace("scratch", "later"))
    assert "later" in {p.key for p in packs.available()}
    write(other / "pack.toml", "key = [")  # mid-edit: it keeps what it last read and says why
    assert "later" in {p.key for p in packs.available()}
    assert "later/pack.toml does not read" in (packs.load_error("later") or "")
