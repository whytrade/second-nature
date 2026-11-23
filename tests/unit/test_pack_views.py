"""Pack views as data: the shipped one loads; a malformed one says what is wrong (no DB)."""

from __future__ import annotations

import pytest

from backend import packs, tools
from backend.packs import views

GOOD = """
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
  facts = ["project", "height", "length"]
  details = ["frame", "size"]
  video = "url"

    [view.section.verb]
    label = "Resize"
    tool = "media.transcode"
    from_row = { input = "path" }
    input = { height = 720 }
    ask = ["height", "format"]
"""


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


def test_the_media_pack_ships_two_checked_views():
    v, p = views.views_of("media")
    assert (v.pack, v.key, v.name, v.mark) == ("media", "videos", "Videos", "video")
    [s] = v.sections
    assert s.read == "media.videos" and tools.get(s.read).effect == "read"
    assert s.verb is not None and s.verb.tool == "media.transcode"
    assert (p.key, p.name, p.mark) == ("pictures", "Pictures", "image")
    [s] = p.sections
    assert (s.read, s.image, s.verb) == ("media.pictures", "url", None)
    assert tools.get(s.read).effect == "read"
    assert views.failures_of("media") == ()
    assert views.views_of("research") == ()


def test_a_verb_form_comes_from_the_tools_input_model():
    reg = tools.get("media.transcode")
    height = views.form_field(reg.input_model, "height", 720)
    assert height | {"kind": "number", "value": 720, "minimum": 72, "maximum": 4320} == height
    fmt = views.form_field(reg.input_model, "format")
    assert (fmt["kind"], fmt["options"], fmt["value"]) == ("pick", ["mp4", "webm"], "mp4")


def _swap(old: str, new: str) -> str:
    assert old in GOOD
    return GOOD.replace(old, new, 1)


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("key = [", "not valid TOML"),
        ('[[page]]\nkey = "x"', "unknown key"),
        (_swap('title = "name"', 'titel = "name"'), "unknown key ['titel']"),
        (_swap('key = "videos"', 'key = "My Videos"'), "'key' must be"),
        (_swap('mark = "video"', 'mark = "<svg>"'), "'mark' must be"),
        (_swap('read = "media.videos"', 'read = "media.nothing"'), "no tool named 'media.nothing'"),
        (_swap('read = "media.videos"', 'read = "research.fetch"'), "belongs to pack 'research'"),
        (_swap('read = "media.videos"', 'read = "media.probe"'), "(input: Field required)"),
        (_swap('read = "media.videos"', 'read = "media.probe"\n  input = { input = "sample" }'),
         "no list of rows named 'items'"),
        (_swap('read = "media.videos"', 'read = "media.thumbnail"'), "has effect 'write'"),
        (_swap('rows = "items"', 'rows = "limit"'), "no list of rows named 'limit'"),
        (_swap('title = "name"', 'title = "headline"'), "no field 'headline'"),
        (_swap('"project", "height", "length"]', '"project", "height", "length", "size"]'), "at most 3"),
        (_swap('video = "url"', 'video = "poster"'), "no field 'poster'"),
        (_swap('tool = "media.transcode"', 'tool = "notes.create"'), "belongs to pack 'core'"),
        (_swap('ask = ["height", "format"]', 'ask = ["height", "speed"]'), "no input field 'speed'"),
        (_swap('ask = ["height", "format"]', 'ask = ["input"]'), "cannot also be asked"),
        (_swap('from_row = { input = "path" }', 'from_row = { input = "where" }'), "no field 'where'"),
        (_swap('from_row = { input = "path" }', ""), "needs ['input']"),
        (_swap('label = "Resize"', 'label = "Resize this video to a smaller size"'), "longer than 24"),
        (_swap("[view.section.verb]", "[view.section.control]"), "unknown key ['from_row']"),
        (_swap('input = { height = 720 }', 'input = { height = 7 }'), None),  # a prefill is checked when it runs
    ],
)
def test_a_malformed_view_says_what_is_wrong(text, says):
    if says is None:
        assert views.load("media", text)
        return
    with pytest.raises(views.ViewError) as e:
        views.load("media", text)
    assert says in str(e.value)
    assert str(e.value).startswith("media/views.toml")


def test_a_section_input_is_checked_against_the_read_tool():
    bad = _swap('rows = "items"', 'rows = "items"\n  input = { limit = 0 }')
    with pytest.raises(views.ViewError, match="input for 'media.videos' is not valid"):
        views.load("media", bad)


def test_unknown_pack_has_no_views():
    with pytest.raises(packs.UnknownPack):
        views.views_of("nope")
