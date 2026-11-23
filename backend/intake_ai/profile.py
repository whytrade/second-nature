"""Deterministic file profile: what a set of dropped or linked files looks like.

Input is a list of ``{relative_path, bytes}`` (plus an optional ``head`` — the
first lines of a small text file). Output is plain JSON, stored on the
onboarding answer and read by the priors compiler:

* ``kinds`` — file count per kind (video, audio, image, doc, data, slides,
  code, edit, archive, other), from the extension only
* ``exts`` — the most common extensions
* ``folders`` — top-level folder names; ``root`` — the one folder everything
  sits in, when there is exactly one
* ``names`` — a few file stems
* ``links`` — how many web addresses the first lines of small text files
  contain (the lines themselves are not kept: ``evidence.py`` keeps only
  the few lines behind each fact)

Nothing here reads a model. A pack is suggested only for what its tools take
(``packs.match_files`` over ``kinds`` and ``links``); ``found`` says which.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath
from typing import Any

from . import ignore

EXT_KIND: dict[str, str] = {}
for _kind, _exts in {
    "video": "mp4 mov m4v mkv webm avi wmv mts m2ts mxf 3gp mpg mpeg",
    "audio": "mp3 wav aac m4a flac ogg oga opus aif aiff wma",
    "image": "jpg jpeg png gif webp heic heif tif tiff bmp svg raw cr2 cr3 nef arw dng psd",
    "doc": "pdf doc docx odt rtf pages md markdown txt tex epub",
    "data": "csv tsv xls xlsx ods numbers json jsonl parquet sqlite db xml yaml yml toml ini cfg",
    "slides": "ppt pptx key odp",
    "code": "py js mjs cjs ts tsx jsx go rs java rb php c cc cpp h hpp cs swift kt kts sh bash zsh "
            "ps1 sql html css scss sass less vue svelte sol scala lua dart zig ex exs erl hs ml r jl "
            "tf proto graphql gradle ipynb",
    # Editing project files: the strongest "this is a video shop" signal there is.
    "edit": "prproj aep fcpxml fcpbundle drp veg kdenlive mlt otio aaf edl",
    "archive": "zip tar gz tgz 7z rar",
}.items():
    for _e in _exts.split():
        EXT_KIND[_e] = _kind

LINK_RE = re.compile(r"https?://[^\s<>\"')\]]{4,}", re.I)
KIND_NOUN = {
    "video": ("video", "videos"),
    "audio": ("audio file", "audio files"),
    "image": ("image", "images"),
    "doc": ("document", "documents"),
    "data": ("data file", "data files"),
    "slides": ("deck", "decks"),
    "code": ("code file", "code files"),
    "edit": ("edit project", "edit projects"),
    "archive": ("archive", "archives"),
    "other": ("file", "files"),
}
TEXT_EXTS = frozenset("md markdown txt csv tsv json jsonl yaml yml xml html rst org tex".split())
GENERIC_ROOTS = frozenset(
    "desktop downloads documents docs files file folder new folder untitled folder workspace "
    "projects project src data home stuff misc tmp temp work shared dropbox drive export "
    "exports assets media intake upload uploads".split()
)


def ext_of(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower().lstrip(".")
    return suffix if suffix.isalnum() and len(suffix) <= 12 else ""


def kind_of(name: str) -> str:
    return EXT_KIND.get(ext_of(name), "other")


def is_ignored(part: str) -> bool:
    """One name: hidden, or a dependency or cache folder (``ignore.by_name``)."""
    return part.startswith(".") or ignore.by_name(part)


def left_out(rel: str) -> bool:
    """A path that never comes in, by the path alone (``ignore.hidden`` keeps
    where CI is configured)."""
    parts = [p for p in str(rel or "").split("/") if p]
    return not parts or ignore.hidden(parts) or any(ignore.by_name(p) for p in parts)


def is_text(name: str) -> bool:
    return ext_of(name) in TEXT_EXTS


def noun(kind: str, n: int) -> str:
    one, many = KIND_NOUN.get(kind, KIND_NOUN["other"])
    return f"{n} {one if n == 1 else many}"


def pretty_name(folder: str) -> str:
    words = re.sub(r"[_\-.]+", " ", folder).strip()
    if not words or words.lower() in GENERIC_ROOTS or len(words) > 60 or words.isdigit():
        return ""
    return " ".join(w if w.isupper() else w[:1].upper() + w[1:] for w in words.split())


def build(files: list[dict[str, Any]], *, root_names: list[str] | None = None) -> dict[str, Any]:
    """Profile ``files`` (``relative_path``, ``bytes``, optional ``head``).
    ``root_names`` are folder names the files were found under (a linked
    server folder's own name), which the paths themselves do not carry."""
    kinds: Counter[str] = Counter()
    exts: Counter[str] = Counter()
    folders: Counter[str] = Counter()
    names: list[str] = []
    links: set[str] = set()
    total = 0
    for f in files:
        rel = str(f.get("relative_path") or "")
        parts = [p for p in rel.split("/") if p]
        if left_out(rel):
            continue
        name = parts[-1]
        kinds[kind_of(name)] += 1
        if ext_of(name):
            exts[ext_of(name)] += 1
        if len(parts) > 1:
            folders[parts[0]] += 1
        if len(names) < 8:
            names.append(PurePosixPath(name).stem[:60])
        total += int(f.get("bytes") or 0)
        head = f.get("head")
        if head:
            links.update(m.rstrip(".,;") for m in LINK_RE.findall(str(head)))
    n = sum(kinds.values())
    tops = list(folders)
    roots = [r for r in (root_names or []) if r]
    root = ""
    if len(roots) == 1:
        root = roots[0]
    elif not roots and len(tops) == 1 and folders[tops[0]] == n:
        root = tops[0]
    return {
        "files": n,
        "bytes": total,
        "kinds": dict(kinds.most_common()),
        "exts": dict(exts.most_common(12)),
        "folders": [f for f, _ in folders.most_common(12)],
        "root": root,
        "names": names,
        "links": len(links),
    }


def found(counts: dict[str, int]) -> str:
    """Short, checkable reason for a pack suggestion: what was dropped that its
    tools take ("From your files: 5 videos, 1 edit project.")."""
    hits = [
        f"{n} web {'link' if n == 1 else 'links'}" if kind == "links" else noun(kind, n)
        for kind, n in counts.items()
        if n
    ]
    return "From your files: " + ", ".join(hits[:3]) + "."
