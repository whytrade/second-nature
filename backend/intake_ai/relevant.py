"""Pieces of work, and the person's word that one is not relevant.

What a person brought falls into pieces they can name:

* **work** — a project their agent sessions ran in (grouped by working
  directory, ``history.summarise``), a folder they dropped, a repository they
  added, a folder on the server. One identity for all of them, so the same
  work is one piece wherever it comes from and on whichever computer:
  ``norm`` (its folder's name, lower-cased, runs of anything but letters and
  digits made one ``-``), ``repo`` (a short hash of its repository's address,
  when one is known; never the address itself) and ``alt`` (the norm of the
  repository's own name, when it differs from the folder's). Two pieces are
  the same work when both know their repository and it is the same one, or
  else when they share a name.
* **topic** — a recurring request in a chat export (``history.topics``): the
  export keeps no grouping finer than that.

``answers["not_relevant"]`` holds the person's statements, ``[{id, kind, name,
norm?, repo?, alt?, phrase?, by, at}]``: theirs, written from their press
alone (never from a model's output), switched back by removing it. Code
leaves out what matches one before anything is read (``left_out``); the model
is never told to ignore anything. Nothing here touches the database.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any

KEY = "not_relevant"
NAME_CHARS = 60
MAX_STATEMENTS = 500
_NOT_WORD = re.compile(r"[^0-9a-z]+")


def norm(name: Any) -> str:
    """A folder's name as an identity: ``Dice_Sim`` and ``dice-sim`` are one."""
    return _NOT_WORD.sub("-", str(name or "").casefold()).strip("-")[:80]


def remote_key(url: Any) -> str:
    """One repository whatever form its address takes (https or ssh, with or
    without ``.git`` or a sign-in, any case): ``host/path``; '' for none."""
    s = str(url or "").strip()
    if not s or "\\" in s or any(c.isspace() for c in s):
        return ""
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://", s)
    if m:
        where, _, path = s[m.end():].partition("/")
        host = where.rpartition("@")[2].split(":")[0]
    else:
        where, colon, path = s.partition(":")
        if not colon:
            return ""
        host = where.rpartition("@")[2]
    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    if len(host) < 2 or not path or "/" in host:  # a drive letter is no host
        return ""
    return f"{host.lower()}/{path.rstrip('/').lower()}"


def repo_id(url: Any) -> str:
    """A short hash of a repository's address (``remote_key``): enough to know
    the same repository again, nothing that names it. '' for none."""
    key = remote_key(url)
    return hashlib.sha1(key.encode()).hexdigest()[:12] if key else ""


def repo_name(url: Any) -> str:
    """A repository's own name, from its address (``…/dice-sim.git`` → ``dice-sim``)."""
    return remote_key(url).rsplit("/", 1)[-1]


def work(name: str, *, repo: str = "", alt: str = "") -> dict[str, Any] | None:
    """A piece of work, or None when nothing identifies it (no name)."""
    n = norm(name)
    if not n and not repo:
        return None
    out: dict[str, Any] = {"id": f"r:{repo}" if repo else f"n:{n}", "kind": "work",
                           "name": str(name)[:NAME_CHARS] or "Unnamed", "norm": n}  # fmt: skip
    if repo:
        out["repo"] = repo
    if alt and alt != n:
        out["alt"] = alt
    return out


def topic(phrase: str, source: str = "chat_export") -> dict[str, Any]:
    return {"id": f"t:{phrase}", "kind": "topic", "name": f"“{phrase}”", "phrase": phrase,
            "source": source}  # fmt: skip


def _names(p: dict[str, Any]) -> set[str]:
    return {x for x in (p.get("norm"), p.get("alt")) if x}


def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two pieces are the same piece of work (or the same topic)."""
    if a.get("kind") != b.get("kind"):
        return False
    if a.get("kind") == "topic":
        return (str(a.get("phrase") or "").casefold() == str(b.get("phrase") or "").casefold()
                and a.get("source") == b.get("source"))  # fmt: skip
    if a.get("repo") and b.get("repo"):
        return a["repo"] == b["repo"]
    return bool(_names(a) & _names(b))


def statements(answers: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = (answers or {}).get(KEY)
    return [s for s in raw if isinstance(s, dict) and s.get("id")] if isinstance(raw, list) else []


def left_out(piece: dict[str, Any] | None, said: list[dict[str, Any]]) -> bool:
    """Whether the person said this piece is not relevant."""
    return piece is not None and any(same(piece, s) for s in said)


def any_left_out(pieces: list[dict[str, Any]] | None, said: list[dict[str, Any]]) -> bool:
    return bool(said) and any(left_out(p, said) for p in pieces or [])


def say(said: list[dict[str, Any]], piece: dict[str, Any], *, relevant: bool,
        by: Any) -> list[dict[str, Any]]:  # fmt: skip
    """The statements with this one made (``relevant=False``) or taken back:
    every statement about the same work goes, so switching back restores it
    wherever it came from."""
    kept = [s for s in said if not same(piece, s)]
    if relevant:
        return kept
    keep = ("id", "kind", "name", "norm", "repo", "alt", "phrase", "source")
    entry = {k: piece[k] for k in keep if k in piece}
    entry.update(by=str(by) if by else None, at=datetime.now(UTC).isoformat())
    return [*kept, entry][-MAX_STATEMENTS:]


def brief(piece: dict[str, Any]) -> dict[str, str]:
    """What a screen needs of a piece: its id and name."""
    return {"id": str(piece["id"]), "name": str(piece.get("name") or "")}
