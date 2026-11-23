"""A dropped zip comes in as the files inside it, as if its folder had been dropped.

People who keep their work in a drive they use through the browser bring it in
by downloading it, which gives a zip. ``POST /api/files/upload`` hands each zip
dropped on its own (not one inside a dropped folder) to ``Zip``, which lists
what would come in:

* each file under its path inside the zip, so a single top folder (what a
  drive's download holds) is a dropped folder of that name, and files loose
  in the zip are files dropped loose;
* what a dropped folder leaves out is left out (``ignore.keep_paths``: hidden,
  dependency and build folders, its own ``.gitignore`` files, read from the
  zip);
* each file's modified time is the zip's own for it (exact where the zip
  carries it, else its date and time read as UTC), so a newer download
  supersedes the older copy as a newer file does;
* a zip inside it is a file like any other: kept, never unpacked.

Nothing is ever extracted to a path: each chosen file is read from the zip
straight into staging (``open``), its path only a name the store keeps
traversal-safe. Folder entries, links and anything that is not a regular file
are passed over. A zip is not opened at all, with plain words naming it
(``Refused``), when it is damaged or not a zip, locked with a password, packed
in a way that cannot be read here, names a path outside itself (absolute, a
drive letter, ``..``, with backslashes read as separators), holds more than
``MAX_ENTRIES`` files, unpacks to more than the caller's ``max_unpacked``, or
holds a file that unpacks to more than ``MAX_RATIO`` times its packed size.
Standard library only.
"""

from __future__ import annotations

import os
import re
import stat
import struct
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO

from . import ignore

MAX_ENTRIES = 100_000
UNPACKED_DROPS = 10  # unpacked, a zip may come to this many times what one drop takes
DIRECTORY_BYTES = 256  # per entry, on average, at most: the directory is read whole on opening
MAX_RATIO = 100  # unpacked bytes per packed byte, for one file
RATIO_FLOOR = 1024 * 1024  # a file smaller than this unpacked is never a bomb
# deeper or longer than a dropped path may be (``tools.files``): left out
MAX_DEPTH = 32
MAX_PATH = 2000

_END = b"PK\x05\x06"
_END64 = b"PK\x06\x06"
_LOCATOR = b"PK\x06\x07"
_DRIVE = re.compile(r"^[A-Za-z]:")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_ZERO = (1980, 1, 1, 0, 0, 0)  # the format's "no time"
_TIMESTAMP = 0x5455  # the extended timestamp extra field: exact modified time, UTC


class Refused(ValueError):
    """A zip that is not opened: plain words naming it."""


class _Unsafe(Exception):
    pass


def unpacks(rel: str) -> bool:
    """A zip dropped on its own (not inside a dropped folder): its files come in."""
    return "/" not in rel and ignore.ext_of(rel) == "zip"


@dataclass(frozen=True)
class Entry:
    path: str
    bytes: int
    modified: datetime | None
    info: zipfile.ZipInfo


def entry_path(name: str) -> str:
    """An entry's name as a relative path ('' for none). Raises ``_Unsafe``
    for one that would land anywhere but inside: absolute, a drive letter or
    a ``..``; backslashes count as separators, so ``..\\x`` climbs too."""
    raw = name.replace("\\", "/")
    if raw.startswith("/") or _DRIVE.match(raw):
        raise _Unsafe
    parts: list[str] = []
    for seg in raw.split("/"):
        seg = _CTRL.sub("", seg).strip()
        if seg in ("", "."):
            continue
        if seg == ".." or (not parts and _DRIVE.match(seg)):
            raise _Unsafe
        parts.append(seg[:200])
    return "/".join(parts)


def _regular(info: zipfile.ZipInfo) -> bool:
    """A regular file: not a folder, a link, a device or a pipe. A zip made
    where files have no type bits says nothing: a file unless a folder."""
    if info.is_dir():
        return False
    kind = stat.S_IFMT(info.external_attr >> 16)
    return kind in (0, stat.S_IFREG)


def _modified(info: zipfile.ZipInfo) -> datetime | None:
    """When the file was last changed, as the zip keeps it: the extended
    timestamp where there is one, else its date and time, read as UTC (a zip
    keeps no zone)."""
    extra, i = info.extra, 0
    while i + 4 <= len(extra):
        hid, size = struct.unpack_from("<HH", extra, i)
        body = extra[i + 4 : i + 4 + size]
        if hid == _TIMESTAMP and len(body) >= 5 and body[0] & 1:
            try:
                return datetime.fromtimestamp(struct.unpack_from("<i", body, 1)[0], UTC)
            except (OverflowError, OSError, ValueError):
                break
        i += 4 + size
    if tuple(info.date_time) == _ZERO:
        return None
    try:
        return datetime(*info.date_time, tzinfo=UTC)
    except ValueError:
        return None


def _directory(fh: BinaryIO) -> tuple[int, int]:
    """(entries, bytes) of the zip's directory as its end record says, read
    before the directory itself, which opening the zip holds in memory: the
    larger of the plain record and a 64-bit one wherever it may sit."""
    size = fh.seek(0, os.SEEK_END)
    if size < 22:
        raise zipfile.BadZipFile
    fh.seek(size - 22)
    rec = fh.read(22)
    at = size - 22
    if rec[:4] != _END or rec[-2:] != b"\0\0":  # a comment follows: look back for the record
        start = max(0, size - 22 - 0xFFFF)
        fh.seek(start)
        tail = fh.read()
        found = tail.rfind(_END)
        if found < 0 or len(tail) - found < 22:
            raise zipfile.BadZipFile
        at, rec = start + found, tail[found : found + 22]
    entries, nbytes = struct.unpack("<4s4H2LH", rec)[4:6]
    if at >= 20:
        fh.seek(at - 20)
        loc = fh.read(20)
        if loc[:4] == _LOCATOR:
            where = struct.unpack("<4sLQL", loc)[2]
            for pos in (at - 20 - 56, where):
                if 0 <= pos <= size - 56:
                    fh.seek(pos)
                    big = fh.read(56)
                    if big[:4] == _END64:
                        n, b = struct.unpack("<4sQ2H2L4Q", big)[7:9]
                        entries, nbytes = max(entries, n), max(nbytes, b)
    fh.seek(0)
    return entries, nbytes


class Zip:
    """One dropped zip, opened: ``entries`` are the files that come in, each
    read with ``open``. ``name``: the zip's own name, for plain words."""

    def __init__(self, fh: BinaryIO, name: str, *, max_unpacked: int) -> None:
        self.name = name
        too_many = Refused(f"{name} holds more than {MAX_ENTRIES} files")
        try:
            entries, nbytes = _directory(fh)
            if entries > MAX_ENTRIES or nbytes > MAX_ENTRIES * DIRECTORY_BYTES:
                raise too_many
            self.zf = zipfile.ZipFile(fh)
        except Refused:
            raise
        except Exception:  # whatever the reader says of a broken zip: never shown
            raise self.damaged() from None
        try:
            self.entries = self._list(max_unpacked, too_many)
        except BaseException:
            self.zf.close()
            raise

    def damaged(self) -> Refused:
        return Refused(f"{self.name} is damaged or is not a zip")

    def _list(self, max_unpacked: int, too_many: Refused) -> list[Entry]:
        infos = self.zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise too_many
        files: dict[str, list[zipfile.ZipInfo]] = {}
        unpacked = 0
        for info in infos:
            try:
                rel = entry_path(info.filename)
            except _Unsafe:
                raise Refused(f"{self.name} has paths that point outside it") from None
            if not rel or not _regular(info) or rel.count("/") >= MAX_DEPTH or len(rel) > MAX_PATH:
                continue
            if info.flag_bits & 0x1:
                raise Refused(f"{self.name} is locked with a password")
            if info.file_size > RATIO_FLOOR and info.file_size > MAX_RATIO * max(info.compress_size, 1):
                raise Refused(f"{self.name} holds a file that unpacks to over {MAX_RATIO} times its size")
            unpacked += info.file_size
            if unpacked > max_unpacked:
                raise Refused(f"{self.name} unpacks to over {max_unpacked // (1024 * 1024)} MB")
            files.setdefault(rel, []).append(info)
        gitignores = {rel: self._text(found[-1], ignore.GITIGNORE_BYTES) for rel, found in files.items()
                      if rel.rsplit("/", 1)[-1] == ignore.GITIGNORE}  # fmt: skip
        kept = ignore.keep_paths(list(files), gitignores)
        return [
            Entry(rel, info.file_size, _modified(info), info)
            for rel, found in files.items()
            if rel in kept
            for info in found
        ]

    def _text(self, info: zipfile.ZipInfo, limit: int) -> str:
        with self.open(info) as fh:
            return fh.read(limit).decode("utf-8", errors="replace")

    def open(self, entry: Entry | zipfile.ZipInfo) -> _Reader:
        """One file's bytes, read from the zip as they are asked for (no more
        than the zip says it holds); a fault in the zip is ``Refused``."""
        info = entry.info if isinstance(entry, Entry) else entry
        try:
            return _Reader(self.zf.open(info), self)
        except NotImplementedError:
            raise Refused(f"{self.name} is packed in a way that cannot be read here") from None
        except Exception:
            raise self.damaged() from None

    def close(self) -> None:
        self.zf.close()

    def __enter__(self) -> Zip:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class _Reader:
    """A file inside a zip, read in chunks; any fault in the zip (a bad
    checksum, a cut-off stream) is the zip's plain words, never a traceback."""

    def __init__(self, src: BinaryIO, owner: Zip) -> None:
        self.src, self.owner = src, owner

    def read(self, size: int = -1) -> bytes:
        try:
            return self.src.read(size)
        except Exception:
            raise self.owner.damaged() from None

    def close(self) -> None:
        self.src.close()

    def __enter__(self) -> _Reader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
