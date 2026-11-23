"""Pack discovery, metadata, skill files and the suggestion heuristic (no DB)."""

from __future__ import annotations

import pytest

from backend import packs, tools


def test_available_packs_core_first():
    keys = [p.key for p in packs.available()]
    assert keys[0] == "core"
    assert {"core", "media", "research"} <= set(keys)


def test_pack_metadata_and_skill_files():
    media = packs.get("media")
    assert media.version and media.description
    assert media.system_deps == ["ffmpeg", "ffprobe"]
    assert "video transcode" in media.needs
    assert set(media.tools) == {"media.videos", "media.pictures", "media.probe", "media.transcode",
                               "media.thumbnail"}
    for p in packs.available():
        assert p.skill_md is not None and p.skill_md.is_file()
        head = p.skill_md.read_text().split("---")
        assert head[0] == "" and f"name: {p.key}" in head[1] and "description:" in head[1]


def test_load_tools_registers_with_pack_and_is_idempotent():
    packs.load_tools()
    packs.load_tools()
    for p in packs.available():
        registered = {t.name for t in tools.list_tools(pack=p.key)}
        assert set(p.tools) <= registered, p.key
    assert tools.get("media.transcode").effect == "write"
    assert tools.get("research.fetch").effect == "read"


def test_unknown_pack():
    with pytest.raises(packs.UnknownPack):
        packs.get("nope")


def test_deps_status_uses_which(monkeypatch):
    monkeypatch.setattr(packs.shutil, "which", lambda name: None)
    assert packs.get("media").deps_status() == [
        {"name": "ffmpeg", "ok": False},
        {"name": "ffprobe", "ok": False},
    ]


def test_match_capabilities():
    out = packs.match_capabilities("We edit wedding videos and run a small podcast.")
    assert out[0]["key"] == "media"
    assert "video transcode" in out[0]["needs"] and out[0]["why"]
    assert packs.match_capabilities("market research for startups")[0]["key"] == "research"
    assert packs.match_capabilities("we bake bread") == []
    assert packs.match_capabilities("videography") == []


def test_match_files_reads_counts_not_words():
    """A pack is suggested for what its tools take: videos for the video pack,
    web links for the page-fetching one. Documents and sheets suggest nothing."""
    assert packs.match_files({"doc": 6, "data": 2, "image": 4}) == []
    media = packs.match_files({"video": 5, "edit": 1, "doc": 2})
    assert [m["key"] for m in media] == ["media"] and media[0]["found"] == {"video": 5, "edit": 1}
    both = packs.match_files({"audio": 1}, links=3)
    assert {m["key"]: m["found"] for m in both} == {"research": {"links": 3}, "media": {"audio": 1}}
