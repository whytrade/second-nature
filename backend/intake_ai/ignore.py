"""What is left out when a folder comes in, and what comes first when it is too big.

Left out, wherever a folder is walked:

* hidden files and folders (``.env``, ``.git``, ``.venv``…), except where CI
  is configured (``.github/workflows/``, ``.circleci/``, ``.gitlab-ci.yml``,
  ``.travis.yml``): that is a fact about a code project worth reading;
* dependency and cache folders by name (``node_modules``, ``__pycache__``,
  ``venv``, ``site-packages``…) and any folder holding ``pyvenv.cfg``;
* build output (``dist``, ``build``, ``out``, ``target``, ``coverage``,
  ``vendor``…) only beside a project file (``package.json``,
  ``pyproject.toml``, ``Cargo.toml``…): a folder named "build" elsewhere may
  be a person's own work;
* what the folder's own ``.gitignore`` files say, root and nested (patterns,
  ``!`` to keep, a trailing ``/`` for folders, ``/`` to anchor, ``*``, ``?``,
  ``[…]`` and ``**``; later and deeper lines win, as in git).

The same rules run in four places: a linked folder's client
(``scripts/link.py`` carries a copy, as it is one standard-library file), a
server folder (``tools.workspace.walk``), a browser drop
(``web/src/lib/ignore.ts``) and a dropped zip (``unzip``, over the zip's list:
``keep_paths``). What else arrives at the host is checked again by path alone
(``prune``): the host never sees a dropped folder's ``.gitignore``.

When there is still more than a limit takes, the most relevant come in
(``most_relevant``; ``choose_drop`` with a drop's byte limits too): text before
other files, newest first.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection, Iterable
from pathlib import PurePosixPath
from typing import Any, TypeVar

T = TypeVar("T")

ALWAYS = frozenset(
    "node_modules bower_components jspm_packages __pycache__ site-packages venv "
    "thumbs.db desktop.ini".split()
)
ALWAYS_SUFFIXES = (".egg-info", ".pyc", ".pyo")
BUILD = frozenset("dist build out target coverage htmlcov vendor pods".split())
MANIFESTS = frozenset(
    "package.json pyproject.toml setup.py setup.cfg cargo.toml go.mod pom.xml build.gradle "
    "build.gradle.kts settings.gradle composer.json gemfile mix.exs podfile package.swift "
    "cmakelists.txt makefile foundry.toml hardhat.config.js hardhat.config.ts deno.json "
    "pubspec.yaml build.sbt".split()
)
MANIFEST_SUFFIXES = (".csproj", ".fsproj", ".sln")
CI_FILES = frozenset({".gitlab-ci.yml", ".travis.yml"})
CI_DIRS = frozenset({".circleci"})
VENV_MARK = "pyvenv.cfg"
GITIGNORE = ".gitignore"
GITIGNORE_BYTES = 256 * 1024

# Formats that are never text: what comes in last when a limit is reached
# (``evidence`` and the run inputs decide what is text by content).
BINARY_EXTS = frozenset(
    "mp4 mov m4v mkv webm avi wmv mts m2ts mxf 3gp mpg mpeg mp3 wav aac m4a flac ogg oga opus aif "
    "aiff wma jpg jpeg png gif webp heic heif tif tiff bmp ico icns raw cr2 cr3 nef arw dng psd "
    "pdf doc docx odt pages epub xls xlsx ods numbers ppt pptx key odp parquet sqlite sqlite3 db "
    "zip tar gz tgz bz2 xz 7z rar jar war whl egg dmg iso exe dll so dylib a o obj lib bin class "
    "pyc pyo wasm woff woff2 ttf otf eot prproj aep fcpbundle drp veg".split()
)


def ext_of(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower().lstrip(".")
    return suffix if suffix.isalnum() and len(suffix) <= 12 else ""


def likely_text(name: str) -> bool:
    """By name only: not a format that is never text."""
    return ext_of(name) not in BINARY_EXTS


# --- hidden ---------------------------------------------------------------------------


def _hidden_ok(parts: list[str], i: int) -> bool:
    seg = parts[i]
    if seg in CI_DIRS:
        return True
    if seg in CI_FILES:
        return i == len(parts) - 1
    if seg == ".github":
        return i == len(parts) - 1 or parts[i + 1] == "workflows"
    return False


def hidden(parts: list[str]) -> bool:
    """A hidden segment anywhere in the path, other than where CI is configured."""
    return any(p.startswith(".") and not _hidden_ok(parts, i) for i, p in enumerate(parts))


def by_name(name: str) -> bool:
    """A dependency or cache folder (or file) by its name alone."""
    low = name.lower()
    return low in ALWAYS or low.endswith(ALWAYS_SUFFIXES)


def is_manifest(name: str) -> bool:
    low = name.lower()
    return low in MANIFESTS or low.endswith(MANIFEST_SUFFIXES)


def has_manifest(names: Iterable[str]) -> bool:
    return any(is_manifest(n) for n in names)


# --- .gitignore -------------------------------------------------------------------------


def _glob(pat: str) -> str:
    out: list[str] = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if pat.startswith("**", i):
                j = i + 2
                if j < n and pat[j] == "/":  # "**/": any folders, or none
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                out.append(".*")
                i = j
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in "!^":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
            else:
                body = pat[i + 1 : j]
                if body[:1] in ("!", "^"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
            continue
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


class GitIgnore:
    """The ``.gitignore`` lines met so far in one walk, each kept with the
    folder it was found in (``base``, '' for the top)."""

    def __init__(self) -> None:
        self.rules: list[tuple[str, re.Pattern[str], bool, bool]] = []

    def add(self, base: str, text: str) -> None:
        base = base.strip("/")
        for raw in text.splitlines():
            line = raw.rstrip("\r")
            if not line.strip() or line.startswith("#"):
                continue
            line = re.sub(r"(?<!\\)\s+$", "", line)
            neg = line.startswith("!")
            if neg:
                line = line[1:]
            elif line.startswith("\\"):
                line = line[1:]
            dir_only = line.endswith("/")
            line = line.rstrip("/")
            if not line:
                continue
            anchored = "/" in line
            line = line.lstrip("/")
            try:
                rx = re.compile(("^" if anchored else "^(?:.*/)?") + _glob(line) + "$")
            except re.error:
                continue
            self.rules.append((base, rx, neg, dir_only))

    def ignored(self, rel: str, is_dir: bool) -> bool:
        """``rel`` itself (its folders are the walk's to check first)."""
        hit = False
        for base, rx, neg, dir_only in self.rules:
            if base:
                if not rel.startswith(base + "/"):
                    continue
                sub = rel[len(base) + 1 :]
            else:
                sub = rel
            if dir_only and not is_dir:
                continue
            if rx.match(sub):
                hit = not neg
        return hit


def leave_out(rel: str, *, is_dir: bool, siblings: Collection[str] = (),
              git: GitIgnore | None = None) -> bool:  # fmt: skip
    """Whether one entry of a walk is left out. ``siblings``: the names next
    to it (a project file beside a "build" folder makes it build output)."""
    parts = [p for p in rel.split("/") if p]
    if not parts or hidden(parts) or by_name(parts[-1]):
        return True
    if is_dir and parts[-1].lower() in BUILD and has_manifest(siblings):
        return True
    return bool(git and git.ignored("/".join(parts), is_dir))


def read_gitignore(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read(GITIGNORE_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


def keep_paths(paths: Iterable[str], gitignores: dict[str, str]) -> set[str]:
    """Of a flat list of file paths (a folder that arrives as a list, as a
    zip's does), the ones that come in, as a walk of that folder would decide:
    every folder of a path is checked first. ``gitignores``: the text of each
    ``.gitignore`` among them, by its path (``keepPaths`` in the browser)."""
    paths = list(paths)
    git = GitIgnore()
    for p in sorted(gitignores, key=lambda p: (p.count("/"), p)):
        git.add(p.rpartition("/")[0], gitignores[p])
    names: dict[str, set[str]] = {}
    for p in paths:
        parts = p.split("/")
        for i in range(len(parts)):
            names.setdefault("/".join(parts[:i]), set()).add(parts[i])
    dir_out: dict[str, bool] = {}

    def dir_left(d: str) -> bool:  # from the top down, each folder once
        parts = d.split("/")
        for i in range(1, len(parts) + 1):
            sub, parent = "/".join(parts[:i]), "/".join(parts[: i - 1])
            if sub not in dir_out:
                dir_out[sub] = leave_out(
                    sub, is_dir=True, siblings=names.get(parent, ()), git=git
                ) or VENV_MARK in names.get(sub, ())
            if dir_out[sub]:
                return True
        return False

    kept = set()
    for p in paths:
        parent = p.rpartition("/")[0]
        if parent and dir_left(parent):
            continue
        if not leave_out(p, is_dir=False, siblings=names.get(parent, ()), git=git):
            kept.add(p)
    return kept


def walk(root: str, *, max_depth: int | None = None,
         keep_dir: Callable[[str], bool] | None = None) -> Iterable[tuple[str, str]]:  # fmt: skip
    """``(relative path, full path)`` of every regular file under ``root`` that
    comes in: symlinks are never followed, and what ``leave_out`` says (with
    the ``.gitignore`` files on the way down) is skipped. ``keep_dir``: a last
    word on a folder (the relative path) before it is entered."""
    git = GitIgnore()
    base_depth = root.rstrip(os.sep).count(os.sep)
    for folder, dirs, names in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(folder, root).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir
        if GITIGNORE in names:
            git.add(rel_dir, read_gitignore(os.path.join(folder, GITIGNORE)))
        here = set(dirs) | set(names)
        depth = folder.rstrip(os.sep).count(os.sep) - base_depth
        kept = []
        for d in sorted(dirs):
            rel = f"{rel_dir}/{d}" if rel_dir else d
            full = os.path.join(folder, d)
            if os.path.islink(full) or (max_depth is not None and depth >= max_depth):
                continue
            if leave_out(rel, is_dir=True, siblings=here, git=git):
                continue
            if os.path.isfile(os.path.join(full, VENV_MARK)):
                continue  # a virtual environment, whatever its name
            if keep_dir is not None and not keep_dir(rel):
                continue
            kept.append(d)
        dirs[:] = kept
        for name in sorted(names):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if not leave_out(rel, is_dir=False, siblings=here, git=git):
                yield rel, os.path.join(folder, name)


# --- at the host: paths alone -------------------------------------------------------------


def prune(paths: Iterable[str]) -> tuple[list[str], list[str]]:
    """``(kept, left out)`` of a list of relative paths, by what the paths
    alone show: hidden, dependency folders, build output beside a project
    file among them, and virtual environments among them."""
    paths = list(paths)
    by_dir: dict[str, set[str]] = {}
    for p in paths:
        parts = p.split("/")
        for i in range(len(parts)):
            by_dir.setdefault("/".join(parts[:i]), set()).add(parts[i])
    venvs = {d for d, names in by_dir.items() if VENV_MARK in names and d}
    kept, left = [], []
    for p in paths:
        parts = p.split("/")
        out = hidden(parts) or any(by_name(x) for x in parts)
        for i in range(len(parts) - 1):
            parent, d = "/".join(parts[:i]), "/".join(parts[: i + 1])
            if d in venvs or (parts[i].lower() in BUILD and has_manifest(by_dir.get(parent, ()))):
                out = True
                break
        (left if out else kept).append(p)
    return kept, left


# --- too many ---------------------------------------------------------------------------------


def relevance(path: str, modified: float | None) -> tuple:
    """Text before other files, newest first, then by path."""
    return (0 if likely_text(path) else 1, -(modified or 0.0), path)


def most_relevant(items: list[T], limit: int, *, path: Callable[[T], str],
                  modified: Callable[[T], Any]) -> tuple[list[T], int]:  # fmt: skip
    """At most ``limit`` of ``items``, the most relevant first; and how many
    were left out."""
    ranked = sorted(items, key=lambda x: relevance(path(x), modified(x)))
    return ranked[:limit], max(0, len(ranked) - limit)


def choose_drop(items: list[T], *, files: int, file_bytes: int, total_bytes: int,
                path: Callable[[T], str], size: Callable[[T], int],
                modified: Callable[[T], Any]) -> tuple[list[T], int]:  # fmt: skip
    """The most relevant of ``items`` up to a drop's limits: at most ``files``
    of them, none over ``file_bytes``, ``total_bytes`` in all (one that does
    not fit is passed over for the next); and how many were left out. The
    browser's ``chooseDrop``, for a drop unpacked at the host."""
    keep: list[T] = []
    total = 0
    for x in sorted(items, key=lambda x: relevance(path(x), modified(x))):
        if len(keep) >= files:
            break
        n = size(x)
        if n > file_bytes or total + n > total_bytes:
            continue
        keep.append(x)
        total += n
    return keep, len(items) - len(keep)
