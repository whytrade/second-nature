"""Where a workspace's files live: one interface, one implementation.

Every stored file is addressed by a RELATIVE KEY (``NL/sources/shoot/intro.mp4``),
never by an absolute path. ``artifacts.path`` holds that key. Because keys are
relative, moving a workspace to another machine is "copy the files, copy the
database": nothing is rewritten.

Layout (``docs/storage.md``)::

    <PROJECT KEY>/sources/<relative path>   dropped or filed into a project
    <PROJECT KEY>/results/<file name>       produced by a task of that project
    inbox/<YYYY-MM-DD>/<relative path>      not tied to a project yet
    inbox/results/<file name>               produced by a one-off (Inbox) task
    .staging/…, .previews/…                 internal; never listed

``Store`` is the whole contract. ``LocalStore`` (a tenant's folder under
``DATA_DIR``) is the only implementation; ``STORAGE=local`` selects it. Callers
get one with ``get_store(tenant_id)`` — the tenant comes from the session or
the tenant connection, never from a parameter a model can set.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import UUID, uuid4

from .config import settings

CHUNK = 1024 * 1024
STAGING = ".staging"
PREVIEWS = ".previews"
INBOX = "inbox"
SOURCES = "sources"
RESULTS = "results"
ORIGINS = ("dropped", "linked", "produced", "seeded")

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_PROJECT_KEY = re.compile(r"^[A-Z]{2,5}$")
_IN_LAYOUT = re.compile(
    r"^(?:[A-Z]{2,5}/(?:sources|results)|inbox/(?:sources|results|\d{4}-\d{2}-\d{2}))/[^/]"
)


class PathRejected(ValueError):
    """A key that is empty, absolute, or climbs out of the workspace's files."""


@dataclass(frozen=True)
class Stat:
    key: str
    bytes: int
    modified: datetime
    sha256: str | None = None  # set by writes (hashed while writing); None from stat/list


# --- keys -------------------------------------------------------------------


def clean_key(raw: str) -> str:
    """A safe relative key: ``/`` separators, no empty / ``.`` / ``..``
    segments, not absolute, no control characters. Raises PathRejected."""
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise PathRejected("empty or invalid path")
    text = raw.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise PathRejected(f"path {raw!r} is outside this workspace's files")
    parts = []
    for seg in text.split("/"):
        if seg in ("", "."):
            continue
        if seg == ".." or _CTRL.search(seg):
            raise PathRejected(f"path {raw!r} is outside this workspace's files")
        parts.append(seg)
    if not parts:
        raise PathRejected("empty or invalid path")
    return "/".join(parts)


def is_hidden(key: str) -> bool:
    """Internal areas (``.staging``, ``.previews``) and dotfiles are never listed."""
    return any(seg.startswith(".") for seg in key.split("/"))


def in_layout(key: str) -> bool:
    return bool(_IN_LAYOUT.match(key))


def project_folder(project_key: str | None, *, is_inbox: bool = False) -> str:
    """The top-level folder of a project: its key. The Inbox project (one-offs)
    shares the lowercase ``inbox`` folder, so two folders never differ by case
    alone (that would not survive a copy between file systems)."""
    if project_key is None or is_inbox:
        return INBOX
    if not _PROJECT_KEY.match(project_key):
        raise PathRejected(f"{project_key!r} is not a project key")
    return project_key


def source_key(folder: str | None, relative_path: str, *, day: date | None = None) -> str:
    """Where a dropped/filed file goes: ``<KEY>/sources/<rel>``, or
    ``inbox/<day>/<rel>`` while it belongs to no project."""
    rel = clean_key(relative_path)
    if folder is None or folder == INBOX:
        return f"{INBOX}/{(day or date.today()).isoformat()}/{rel}"
    return f"{folder}/{SOURCES}/{rel}"


def result_key(folder: str | None, name: str) -> str:
    """Where a produced file goes: ``<KEY>/results/<name>`` (``inbox/results/``
    for a one-off task or no task at all)."""
    return f"{folder or INBOX}/{RESULTS}/{clean_key(name)}"


def split_key(key: str) -> tuple[str, str, str]:
    """``(folder, area, rest)`` of a key in the layout; area is ``sources``,
    ``results`` or (inbox drops) the date. Anything else → ``("", "", key)``."""
    if not in_layout(key):
        return "", "", key
    folder, area, rest = key.split("/", 2)
    return folder, area, rest


def numbered(key: str, n: int) -> str:
    """``a/clip.mp4`` → ``a/clip-2.mp4`` (collision handling)."""
    head, _, name = key.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    name = f"{stem}-{n}.{ext}" if dot and stem else f"{name}-{n}"
    return f"{head}/{name}" if head else name


# --- the interface ----------------------------------------------------------


class Store(Protocol):
    """A tenant's files, addressed by relative key. All a caller may rely on."""

    def put(self, key: str, src: BinaryIO, *, overwrite: bool = False) -> Stat:
        """Write a stream at ``key``, hashing as it goes. ``FileExistsError``
        unless ``overwrite``. A failed write leaves nothing behind."""

    def put_path(self, key: str, path: Path, *, overwrite: bool = False) -> Stat:
        """Take over a local file (from ``temp_path``) as ``key``; the local
        file is gone afterwards."""

    def open(self, key: str) -> BinaryIO: ...

    def stat(self, key: str) -> Stat | None:
        """Size and modified time, or None when nothing is stored there."""

    def exists(self, key: str) -> bool: ...

    def move(self, src: str, dest: str) -> None:
        """Rename. ``FileNotFoundError`` / ``FileExistsError``; never overwrites."""

    def delete(self, key: str) -> None:
        """Remove ``key`` if present."""

    def list(self, prefix: str = "") -> Iterator[Stat]:
        """Every file under ``prefix`` (hidden areas excluded), any order."""

    def local_path(self, key: str) -> AbstractContextManager[Path]:
        """A real file-system path holding ``key``'s bytes for the duration of
        the block (for tools that need a file, e.g. ffmpeg). Read-only use."""

    def temp_path(self, suffix: str = "") -> AbstractContextManager[Path]:
        """A scratch local path to write to, then hand to ``put_path``.
        Removed at the end of the block if it is still there."""


# --- local folder -----------------------------------------------------------


class LocalStore:
    """``DATA_DIR/<tenant_id>/`` on this machine's disk."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        key = clean_key(key)
        self.root.mkdir(parents=True, exist_ok=True)
        target = (self.root / key).resolve()  # follows symlinks: they must not escape
        if target == self.root or not target.is_relative_to(self.root):
            raise PathRejected(f"path {key!r} is outside this workspace's files")
        return target

    def _prune(self, folder: Path) -> None:
        """Drop folders a move or delete left empty. Only ever ``rmdir`` (which
        refuses a folder with anything in it), so no file can be lost; the
        internal areas (``.staging``, ``.previews``) are left standing."""
        if not folder.is_relative_to(self.root) or folder == self.root:
            return
        if folder.relative_to(self.root).parts[0].startswith("."):
            return
        for sub, _dirs, _files in os.walk(folder, topdown=False):
            try:
                os.rmdir(sub)
            except OSError:
                pass
        folder = folder.parent
        while folder != self.root:
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            return  # a file lives here: the folder stays
                        try:
                            os.rmdir(entry.path)  # an empty leftover (old staging)
                        except OSError:
                            pass
                os.rmdir(folder)
            except OSError:
                return
            folder = folder.parent

    def _stat(self, key: str, path: Path, sha: str | None = None) -> Stat:
        st = path.stat()
        return Stat(key, st.st_size, datetime.fromtimestamp(st.st_mtime, UTC), sha)

    def put(self, key: str, src: BinaryIO, *, overwrite: bool = False) -> Stat:
        dest = self._path(key)
        if dest.exists() and not overwrite:
            raise FileExistsError(key)
        with self.temp_path() as tmp:
            digest = hashlib.sha256()
            with open(tmp, "wb") as out:
                while chunk := src.read(CHUNK):
                    digest.update(chunk)
                    out.write(chunk)
            self._place(tmp, dest, overwrite)
        return self._stat(clean_key(key), dest, digest.hexdigest())

    def put_path(self, key: str, path: Path, *, overwrite: bool = False) -> Stat:
        dest = self._path(key)
        if dest.exists() and not overwrite:
            raise FileExistsError(key)
        sha = sha256_file(path)
        self._place(Path(path), dest, overwrite)
        return self._stat(clean_key(key), dest, sha)

    def _place(self, tmp: Path, dest: Path, overwrite: bool) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.parent.is_dir():  # pruned by a concurrent move; make it again
            dest.parent.mkdir(parents=True, exist_ok=True)
        if overwrite:
            try:
                os.replace(tmp, dest)
            except OSError:
                shutil.move(tmp, dest)
            return
        try:
            os.link(tmp, dest)  # atomic, and fails if something is already there
            os.unlink(tmp)
        except FileExistsError:
            raise
        except OSError:  # no hard links here (other device, some network disks)
            if dest.exists():
                raise FileExistsError(str(dest)) from None
            shutil.move(tmp, dest)

    def open(self, key: str) -> BinaryIO:
        return open(self._path(key), "rb")

    def stat(self, key: str) -> Stat | None:
        path = self._path(key)
        return self._stat(clean_key(key), path) if path.is_file() else None

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def move(self, src: str, dest: str) -> None:
        a, b = self._path(src), self._path(dest)
        if not a.is_file():
            raise FileNotFoundError(src)
        if a == b:
            return
        self._place(a, b, overwrite=False)
        self._prune(a.parent)

    def delete(self, key: str) -> None:
        path = self._path(key)
        path.unlink(missing_ok=True)
        self._prune(path.parent)

    def list(self, prefix: str = "") -> Iterator[Stat]:
        prefix = prefix.strip("/")
        base = self._path(prefix) if prefix else self.root
        if not base.is_dir():
            return
        for folder, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(files):
                path = Path(folder) / name
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                key = path.relative_to(self.root).as_posix()
                if not is_hidden(key):
                    yield self._stat(key, path)

    @contextmanager
    def local_path(self, key: str) -> Iterator[Path]:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        yield path

    @contextmanager
    def temp_path(self, suffix: str = "") -> Iterator[Path]:
        # Inside the tenant folder, so handing it to put_path is a rename.
        folder = self.root / STAGING
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"tmp-{uuid4().hex}{suffix}"
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)


# --- helpers over any Store -------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(store: Store, key: str) -> str:
    """sha256 of what is stored at ``key`` (reads it once)."""
    digest = hashlib.sha256()
    with store.open(key) as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def free_key(store: Store, key: str, taken: frozenset[str] | set[str] = frozenset()) -> str:
    """``key`` if nothing is stored there, else ``…-2``, ``…-3``, …"""
    if key not in taken and not store.exists(key):
        return key
    for n in range(2, 10_000):
        cand = numbered(key, n)
        if cand not in taken and not store.exists(cand):
            return cand
    return numbered(key, int(uuid4().hex[:8], 16))


def place(store: Store, key: str, *, src: BinaryIO | None = None, path: Path | None = None) -> Stat:
    """Store a stream or a local file at ``key``, numbering the name when it
    is taken. Returns the Stat of where it landed (with its fingerprint)."""
    cand = key
    for _ in range(50):
        cand = free_key(store, cand)
        try:
            if path is not None:
                return store.put_path(cand, path)
            assert src is not None
            return store.put(cand, src)
        except FileExistsError:  # someone took it between the check and the write
            continue
    raise FileExistsError(key)


def tenant_root(tenant_id: UUID | str) -> Path:
    return Path(settings.data_dir).resolve() / str(tenant_id)


def get_store(tenant_id: UUID | str) -> Store:
    """This tenant's store. The backend is chosen by ``STORAGE`` (config)."""
    if settings.storage == "local":
        return LocalStore(tenant_root(tenant_id))
    raise RuntimeError(f"unknown STORAGE backend {settings.storage!r}")
