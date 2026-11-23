"""The store (local folder) and the key layout: pure, no database."""

from __future__ import annotations

import io
from datetime import date

import pytest

from backend import storage
from backend.storage import LocalStore, PathRejected


@pytest.fixture
def store(tmp_path):
    return LocalStore(tmp_path / "tenant")


def test_layout_keys():
    assert storage.source_key("NL", "shoot/intro.mp4") == "NL/sources/shoot/intro.mp4"
    assert storage.result_key("NL", "intro-1080p.mp4") == "NL/results/intro-1080p.mp4"
    day = date(2026, 11, 24)
    assert storage.source_key(None, "a/b.md", day=day) == "inbox/2026-11-24/a/b.md"
    assert storage.source_key("inbox", "b.md", day=day) == "inbox/2026-11-24/b.md"
    assert storage.result_key(None, "notes.md") == "inbox/results/notes.md"
    # the Inbox project never gets a folder that differs from inbox/ by case alone
    assert storage.project_folder("INBOX", is_inbox=True) == "inbox"
    assert storage.project_folder("NL") == "NL"
    with pytest.raises(PathRejected):
        storage.project_folder("../x")


def test_in_layout_and_split():
    for key in ("NL/sources/a.mp4", "NL/results/a.mp4", "inbox/2026-11-24/x/y.md",
                "inbox/results/a.jpg"):  # fmt: skip
        assert storage.in_layout(key), key
    for key in ("intake/0123456789ab/a.mp4", "media/a-720p-1a2b3c4d.mp4", "files/a.md",
                "NL/other/a.md", "nl/sources/a.md", "inbox/a.md", "a.md"):  # fmt: skip
        assert not storage.in_layout(key), key
    assert storage.split_key("NL/sources/shoot/a.mp4") == ("NL", "sources", "shoot/a.mp4")
    assert storage.split_key("media/a.mp4") == ("", "", "media/a.mp4")


@pytest.mark.parametrize(
    "bad", ["", "..", "a/../b", "/etc/passwd", "C:\\x", "a/\x00b", "../x", "a/b\x07c", "./.."]
)
def test_clean_key_refuses(bad):
    with pytest.raises(PathRejected):
        storage.clean_key(bad)


def test_clean_key_normalises():
    assert storage.clean_key("a//./b\\c.txt") == "a/b/c.txt"


def test_numbered():
    assert storage.numbered("a/clip.mp4", 2) == "a/clip-2.mp4"
    assert storage.numbered("a/README", 3) == "a/README-3"
    assert storage.numbered("a/clip.tar.gz", 2) == "a/clip.tar-2.gz"


def test_put_hashes_and_refuses_to_overwrite(store):
    st = store.put("NL/sources/a.txt", io.BytesIO(b"hello"))
    assert (st.key, st.bytes) == ("NL/sources/a.txt", 5)
    assert st.sha256 == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    assert storage.fingerprint(store, "NL/sources/a.txt") == st.sha256
    with pytest.raises(FileExistsError):
        store.put("NL/sources/a.txt", io.BytesIO(b"other"))
    assert store.open("NL/sources/a.txt").read() == b"hello"
    assert store.put("NL/sources/a.txt", io.BytesIO(b"v2"), overwrite=True).bytes == 2


def test_failed_put_leaves_nothing(store):
    class Boom:
        def read(self, n=-1):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        store.put("NL/sources/a.txt", Boom())
    assert not store.exists("NL/sources/a.txt")
    assert not [p for p in store.root.rglob("*") if p.is_file()]


def test_place_numbers_a_taken_name(store):
    a = storage.place(store, "NL/results/clip-720p.mp4", src=io.BytesIO(b"1"))
    b = storage.place(store, "NL/results/clip-720p.mp4", src=io.BytesIO(b"2"))
    c = storage.place(store, "NL/results/clip-720p.mp4", src=io.BytesIO(b"3"))
    assert [a.key, b.key, c.key] == [
        "NL/results/clip-720p.mp4", "NL/results/clip-720p-2.mp4", "NL/results/clip-720p-3.mp4",
    ]  # fmt: skip


def test_temp_path_then_put_path(store):
    with store.temp_path(".jpg") as tmp:
        tmp.write_bytes(b"\xff\xd8\xff")
        st = store.put_path("NL/results/a-thumb.jpg", tmp)
        assert not tmp.exists()
    assert st.bytes == 3 and st.sha256 and store.exists("NL/results/a-thumb.jpg")
    with store.temp_path() as tmp:
        tmp.write_bytes(b"x")
    assert not tmp.exists()  # an unused scratch file is removed


def test_move_never_overwrites_and_prunes_empty_folders(store):
    store.put("intake/abc/shoot/a.mp4", io.BytesIO(b"a"))
    store.put("NL/sources/b.mp4", io.BytesIO(b"b"))
    with pytest.raises(FileExistsError):
        store.move("intake/abc/shoot/a.mp4", "NL/sources/b.mp4")
    with pytest.raises(FileNotFoundError):
        store.move("nope.txt", "NL/sources/c.mp4")
    store.move("intake/abc/shoot/a.mp4", "NL/sources/shoot/a.mp4")
    assert store.open("NL/sources/shoot/a.mp4").read() == b"a"
    assert not (store.root / "intake").exists()
    store.delete("NL/sources/shoot/a.mp4")
    store.delete("NL/sources/shoot/a.mp4")  # absent is fine
    assert not (store.root / "NL" / "sources" / "shoot").exists()


def test_list_skips_hidden_areas(store):
    store.put("NL/sources/a.txt", io.BytesIO(b"a"))
    store.put("inbox/2026-11-24/b.txt", io.BytesIO(b"bb"))
    store.put(".staging/0123", io.BytesIO(b"x"))
    store.put(".previews/p.jpg", io.BytesIO(b"x"))
    store.put("NL/sources/.DS_Store", io.BytesIO(b"x"))
    assert sorted(s.key for s in store.list()) == ["NL/sources/a.txt", "inbox/2026-11-24/b.txt"]
    assert [(s.key, s.bytes) for s in store.list("inbox")] == [("inbox/2026-11-24/b.txt", 2)]
    assert list(store.list("nothing/here")) == []
    assert store.stat("NL/sources/a.txt").bytes == 1 and store.stat("NL/none") is None


def test_keys_cannot_leave_the_tenant_folder(store, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    for bad in ("../outside.txt", str(outside), "a/../../outside.txt"):
        with pytest.raises(PathRejected):
            store.exists(bad)
        with pytest.raises(PathRejected):
            store.put(bad, io.BytesIO(b"x"))
    # a symlink planted inside the folder does not lead out either
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / "link").symlink_to(tmp_path)
    with pytest.raises(PathRejected):
        store.open("link/outside.txt")


def test_local_path_is_a_real_file(store):
    store.put("NL/sources/a.txt", io.BytesIO(b"hello"))
    with store.local_path("NL/sources/a.txt") as p:
        assert p.read_bytes() == b"hello"
    with pytest.raises(FileNotFoundError):
        with store.local_path("NL/sources/missing.txt"):
            pass


def test_get_store_is_per_tenant(tmp_path, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    a, b = storage.get_store("tenant-a"), storage.get_store("tenant-b")
    a.put("NL/sources/a.txt", io.BytesIO(b"a"))
    assert not b.exists("NL/sources/a.txt")
    assert (tmp_path / "tenant-a" / "NL" / "sources" / "a.txt").is_file()
    monkeypatch.setattr(settings, "storage", "bucket")
    with pytest.raises(RuntimeError):
        storage.get_store("tenant-a")
