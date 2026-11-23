"""A dropped zip comes in as the files inside it, as if its folder had been
dropped: same rules, same paths, each file's own modified time; and a zip that
cannot be opened safely is refused in plain words, never a traceback. No
database: zips are built in memory."""

from __future__ import annotations

import io
import stat
import struct
import zipfile
from datetime import UTC, datetime

import pytest

from backend.intake_ai import ignore, profile, unzip

MB = 1024 * 1024
BIG = 10_000 * MB
JAN = (2026, 1, 5, 9, 30, 0)
MAR = (2026, 3, 9, 16, 45, 10)


def make(entries, *, compression=zipfile.ZIP_DEFLATED) -> io.BytesIO:
    """``entries``: ``(name, bytes)`` or a ready ``ZipInfo`` with its bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for name, data in entries:
            if isinstance(name, zipfile.ZipInfo):
                z.writestr(name, data)
            else:
                info = zipfile.ZipInfo(name, date_time=JAN)
                info.compress_type = compression
                z.writestr(info, data)
    buf.seek(0)
    return buf


def info(name, *, when=JAN, mode=None, exact=None) -> zipfile.ZipInfo:
    i = zipfile.ZipInfo(name, date_time=when)
    i.compress_type = zipfile.ZIP_DEFLATED
    if mode is not None:
        i.external_attr = mode << 16
    if exact is not None:  # the extended timestamp: exact modified time, UTC
        i.extra = struct.pack("<HHBi", 0x5455, 5, 1, exact)
    return i


def opened(buf, name="Drop.zip", max_unpacked=BIG) -> unzip.Zip:
    return unzip.Zip(buf, name, max_unpacked=max_unpacked)


def paths(z: unzip.Zip) -> list[str]:
    return sorted(e.path for e in z.entries)


def refused(buf, name="Drop.zip", **kw) -> str:
    with pytest.raises(unzip.Refused) as e:
        opened(buf, name, **kw)
    return str(e.value)


def test_only_a_zip_dropped_on_its_own_is_unpacked():
    assert unzip.unpacks("Work-20261126T000000Z-001.zip") and unzip.unpacks("NOTES.ZIP")
    assert not unzip.unpacks("Work/old.zip") and not unzip.unpacks("a.zip.txt")
    assert not unzip.unpacks("a.tar.gz")


def test_a_drive_download_is_its_folder_dropped():
    exact = int(datetime(2026, 2, 1, 12, 0, tzinfo=UTC).timestamp())
    buf = make([
        (info("Northlight/"), b""),
        (info("Northlight/notes/plan.md", when=MAR), b"# Plan\nShip on Friday.\n"),
        (info("Northlight/data/q1.csv", exact=exact), b"name,amount\nAna,10\n"),
        (info("Northlight/archive/old.zip"), make([("x.txt", b"inner")]).getvalue()),
    ])  # fmt: skip
    with opened(buf) as z:
        got = {e.path: e for e in z.entries}
        assert sorted(got) == ["Northlight/archive/old.zip", "Northlight/data/q1.csv",
                               "Northlight/notes/plan.md"]  # fmt: skip
        # each file's own time: the zip's date and time (no zone: UTC), or the exact one it carries
        assert got["Northlight/notes/plan.md"].modified == datetime(*MAR, tzinfo=UTC)
        assert got["Northlight/data/q1.csv"].modified == datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
        with z.open(got["Northlight/notes/plan.md"]) as fh:
            assert fh.read() == b"# Plan\nShip on Friday.\n"
        # a zip inside is a file like any other: kept whole, never unpacked
        with z.open(got["Northlight/archive/old.zip"]) as fh:
            assert zipfile.is_zipfile(io.BytesIO(fh.read()))
        assert got["Northlight/notes/plan.md"].bytes == len(b"# Plan\nShip on Friday.\n")
    # the one top folder is the drop's root, as a dropped folder of that name is
    prof = profile.build([{"relative_path": p, "bytes": 1} for p in got])
    assert prof["root"] == "Northlight" and prof["kinds"]["archive"] == 1


def test_files_loose_in_a_zip_are_files_dropped_loose():
    with opened(make([("plan.md", b"a"), ("sheets/q1.csv", b"b")])) as z:
        assert paths(z) == ["plan.md", "sheets/q1.csv"]


def test_a_project_zip_leaves_out_what_a_dropped_folder_does():
    buf = make([
        ("shop/package.json", b'{"name": "shop"}'), ("shop/src/app.ts", b"export {}"),
        ("shop/node_modules/left-pad/index.js", b"module.exports = 1"),
        ("shop/dist/app.js", b"built"), ("shop/.env", b"KEY=1"),
        ("shop/.github/workflows/ci.yml", b"name: CI"),
        ("shop/.gitignore", b"*.log\nsecret/\n"), ("shop/debug.log", b"noise"),
        ("shop/secret/key.txt", b"x"), ("shop/src/.gitignore", b"gen/\n"), ("shop/src/gen/x.ts", b"x"),
        ("shop/venv-x/pyvenv.cfg", b"home = /usr"), ("shop/venv-x/lib.py", b"x"),
        ("__MACOSX/shop/._package.json", b"\x00\x05"), ("shop/.DS_Store", b"\x00"),
    ])  # fmt: skip
    with opened(buf) as z:
        assert paths(z) == ["shop/.github/workflows/ci.yml", "shop/package.json", "shop/src/app.ts"]


def test_the_same_rules_as_a_walk_of_that_folder(tmp_path):
    rels = ["package.json", "a.log", "src/app.ts", "src/gen/x.ts", "venv-x/pyvenv.cfg",
            "venv-x/lib.py", "dist/app.js", ".env", "docs/build/plan.pdf"]  # fmt: skip
    ignores = {".gitignore": "*.log\n", "src/.gitignore": "gen/\n"}
    for rel in rels + list(ignores):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(ignores.get(rel, "x"))
    walked = sorted(rel for rel, _ in ignore.walk(str(tmp_path)))
    with opened(make([(r, (tmp_path / r).read_bytes()) for r in rels + list(ignores)])) as z:
        assert paths(z) == walked == ["docs/build/plan.pdf", "package.json", "src/app.ts"]


@pytest.mark.parametrize("name", [
    "/etc/passwd", "../escape.txt", "a/../../b.txt", "a/b/../c.txt", "C:/Windows/x.dll",
    "C:x.txt", "..\\evil.txt", "a\\..\\..\\evil.txt", "\\\\server\\share\\x.txt", "\\abs.txt",
    "ok/ ../x.txt",
])  # fmt: skip
def test_a_path_out_of_the_zip_refuses_it(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    buf = make([("fine.txt", b"ok"), (name, b"pwned")])
    assert refused(buf) == "Drop.zip has paths that point outside it"
    assert list(tmp_path.iterdir()) == []  # nothing written anywhere


def test_backslashes_are_folders_and_nothing_is_written_while_opening(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with opened(make([("Work\\notes\\plan.md", b"a"), ("./Work/./b.txt", b"b")])) as z:
        assert paths(z) == ["Work/b.txt", "Work/notes/plan.md"]
        for e in z.entries:
            with z.open(e) as fh:
                fh.read()
    assert list(tmp_path.iterdir()) == []


def test_links_folders_and_other_non_files_are_passed_over():
    buf = make([
        (info("w/link-to-passwd", mode=stat.S_IFLNK | 0o777), b"/etc/passwd"),
        (info("w/pipe", mode=stat.S_IFIFO | 0o644), b""),
        (info("w/device", mode=stat.S_IFCHR | 0o644), b""),
        (info("w/folder/", mode=stat.S_IFDIR | 0o755), b""),
        (info("w/plain.txt", mode=stat.S_IFREG | 0o644), b"kept"),
        (info("w/no-type.txt"), b"kept too"),  # a zip made where files carry no type
    ])  # fmt: skip
    with opened(buf) as z:
        assert paths(z) == ["w/no-type.txt", "w/plain.txt"]


def test_too_many_entries_refuses_it(monkeypatch):
    monkeypatch.setattr(unzip, "MAX_ENTRIES", 3)
    assert refused(make([(f"f{i}.txt", b"x") for i in range(4)])) == "Drop.zip holds more than 3 files"
    with opened(make([(f"f{i}.txt", b"x") for i in range(3)])) as z:
        assert len(z.entries) == 3


def test_the_count_is_checked_before_the_directory_is_read(monkeypatch):
    monkeypatch.setattr(unzip, "MAX_ENTRIES", 10)
    raw = bytearray(make([("a.txt", b"x")]).getvalue())
    end = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", raw, end + 8, 60000, 60000)  # the end record claims 60000 entries
    assert refused(io.BytesIO(bytes(raw))) == "Drop.zip holds more than 10 files"
    # a 64-bit end record is read too
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
    buf = make([(f"f{i}.txt", b"x") for i in range(11)])
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 0xFFFF)
    assert b"PK\x06\x06" in buf.getvalue()
    assert unzip._directory(buf)[0] == 11
    assert refused(buf) == "Drop.zip holds more than 10 files"


def test_unpacking_past_the_cap_refuses_it():
    buf = make([("a.csv", b"1," * 3000), ("b.csv", b"2," * 3000)])
    assert refused(buf, max_unpacked=10_000) == "Drop.zip unpacks to over 0 MB"
    assert refused(make([("a.bin", b"\x01" * MB)]), max_unpacked=MB // 2) == "Drop.zip unpacks to over 0 MB"
    with opened(make([("a.csv", b"1," * 3000)]), max_unpacked=10_000) as z:
        assert len(z.entries) == 1
    big = make([("a.bin", bytes(range(256)) * 8192)], compression=zipfile.ZIP_STORED)
    assert refused(big, max_unpacked=MB) == "Drop.zip unpacks to over 1 MB"


def test_a_file_packed_too_tightly_refuses_it():
    bomb = make([("notes.txt", b"hi"), ("zeros.bin", b"\0" * (4 * MB))])
    assert refused(bomb) == "Drop.zip holds a file that unpacks to over 100 times its size"
    # small files are never a bomb, however well they pack
    with opened(make([("blank.txt", b" " * 100_000)])) as z:
        assert len(z.entries) == 1


def _patch_flags(raw: bytearray, *, flag: int | None = None, method: int | None = None) -> bytes:
    """Set the flag bits or the packing method of every entry, in the local
    headers and the directory alike."""
    for sig, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = raw.find(sig)
        while i >= 0:
            if flag is not None:
                struct.pack_into("<H", raw, i + at, struct.unpack_from("<H", raw, i + at)[0] | flag)
            if method is not None:
                struct.pack_into("<H", raw, i + at + 2, method)
            i = raw.find(sig, i + 4)
    return bytes(raw)


def test_a_zip_locked_with_a_password_is_said_so():
    raw = bytearray(make([("Folder/plan.md", b"secret plan")]).getvalue())
    assert refused(io.BytesIO(_patch_flags(raw, flag=0x1)), "Folder.zip") == "Folder.zip is locked with a password"


def test_damaged_zips_are_said_so_never_a_traceback():
    words = "Drop.zip is damaged or is not a zip"
    assert refused(io.BytesIO(b"")) == words
    assert refused(io.BytesIO(b"not a zip at all, just words" * 10)) == words
    good = make([("a.txt", b"hello " * 50), ("b.txt", b"world " * 50)]).getvalue()
    assert refused(io.BytesIO(good[: len(good) // 2])) == words  # cut off
    # the directory says a file is there; its bytes are garbage: said when it is read
    raw = bytearray(good)
    start = raw.find(b"PK\x03\x04") + 30 + len("a.txt")
    raw[start : start + 8] = b"\xff" * 8
    with opened(io.BytesIO(bytes(raw))) as z:
        with pytest.raises(unzip.Refused) as e:
            with z.open(z.entries[0]) as fh:
                while fh.read(1024):
                    pass
        assert str(e.value) == words


def test_a_packing_that_cannot_be_read_here_is_said_so():
    raw = bytearray(make([("a.txt", b"hello")]).getvalue())
    with opened(io.BytesIO(_patch_flags(raw, method=9))) as z:  # an unsupported method
        with pytest.raises(unzip.Refused) as e:
            z.open(z.entries[0])
    assert str(e.value) == "Drop.zip is packed in a way that cannot be read here"


def test_a_newer_download_supersedes_the_older_one():
    """Same folder, downloaded twice: the same paths, the newer times, so the
    newer copy of each file is the one a task reads (``engine.inputs.index``
    keeps the newest of a name; through the endpoint in the integration tests)."""
    old = make([(info("Northlight/notes/plan.md", when=JAN), b"v1"),
                (info("Northlight/data.csv", when=JAN), b"a\n1\n")])  # fmt: skip
    new = make([(info("Northlight/notes/plan.md", when=MAR), b"v2"),
                (info("Northlight/data.csv", when=JAN), b"a\n1\n")])  # fmt: skip
    with opened(old, "Northlight-20260105.zip") as a, opened(new, "Northlight-20260309.zip") as b:
        before = {e.path: e.modified for e in a.entries}
        after = {e.path: e.modified for e in b.entries}
    assert set(before) == set(after)
    assert after["Northlight/notes/plan.md"] > before["Northlight/notes/plan.md"]
    assert after["Northlight/data.csv"] == before["Northlight/data.csv"]


def test_a_time_the_zip_does_not_know_is_none():
    with opened(make([(info("a.txt", when=(1980, 1, 1, 0, 0, 0)), b"x")])) as z:
        assert z.entries[0].modified is None


def test_past_the_drop_limits_the_most_relevant_come_in():
    items = [("clip.mp4", 5, 9.0), ("old.md", 5, 1.0), ("new.py", 5, 5.0), ("huge.txt", 50, 7.0),
             ("mid.txt", 5, 3.0)]  # fmt: skip
    keep, left = ignore.choose_drop(items, files=3, file_bytes=20, total_bytes=100,
                                    path=lambda x: x[0], size=lambda x: x[1],
                                    modified=lambda x: x[2])  # fmt: skip
    assert [x[0] for x in keep] == ["new.py", "mid.txt", "old.md"] and left == 2
    keep, left = ignore.choose_drop(items, files=10, file_bytes=100, total_bytes=12,
                                    path=lambda x: x[0], size=lambda x: x[1],
                                    modified=lambda x: x[2])  # fmt: skip
    assert [x[0] for x in keep] == ["new.py", "mid.txt"] and left == 3
