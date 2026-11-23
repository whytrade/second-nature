# OWNER: PACKS
"""Packs: local, vetted bundles of tools.

A pack is a folder ``packs/<key>/`` at the repository root::

    packs/<key>/pack.toml   metadata (key, name, version, description,
                            capabilities, needs, system_deps, tools)
    packs/<key>/SKILL.md    skill file: YAML frontmatter (name, description),
                            then when/how to use the tools
    packs/<key>/tools.py    @tool functions registered with pack="<key>"

There is deliberately **no remote registry**: only packs that ship in this
repository (reviewed like any other code) can be installed. ``install`` refuses
any key that is not a local pack folder; nothing is ever downloaded.

``core`` is always on. Other packs are enabled per tenant by a row in
``packs_installed`` (``install``), either from the Packs screen or by
confirming a ``capabilities`` / ``pack.<key>`` prior (the confirm hook below).

Nothing needs a restart: the folder is looked at again when it is asked
about, and a pack whose ``pack.toml``, ``tools.py`` or ``views.toml``
changed has its ``tools.py`` loaded again (``load_tools``). Change times are
compared on request; no clock runs. A pack file that does not load keeps the
tools it last loaded and says why (``load_error``); the rest keep working.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import shutil
import sys
import threading
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import db

PACKS_DIR = Path(__file__).resolve().parent.parent.parent / "packs"
FILES = ("pack.toml", "tools.py", "views.toml")  # a change to any loads its tools again
log = logging.getLogger(__name__)
_lock = threading.RLock()
CORE = "core"
CAPABILITIES_FACET = "capabilities"
_KEY = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


@dataclass
class PackInfo:
    key: str
    name: str
    version: str = "0.0.0"
    description: str = ""
    capabilities: list[str] = field(default_factory=list)
    # What its tools take as input, as file kinds ("video", "audio", …) or
    # "links" (web addresses): the only file evidence a suggestion may cite.
    works_on: list[str] = field(default_factory=list)
    system_deps: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)
    skill_md: Path | None = None
    path: Path | None = None

    @property
    def always_on(self) -> bool:
        return self.key == CORE

    def deps_status(self) -> list[dict[str, Any]]:
        """Each system binary and whether it is on PATH (``shutil.which``)."""
        return [{"name": d, "ok": shutil.which(d) is not None} for d in self.system_deps]


class UnknownPack(LookupError):
    """No local pack with that key."""


# --- Discovery --------------------------------------------------------------


def _read_pack(folder: Path) -> PackInfo | None:
    toml_path = folder / "pack.toml"
    if not toml_path.is_file():
        return None
    meta = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    key = str(meta.get("key") or folder.name)
    if key != folder.name or not _KEY.match(key):
        raise ValueError(f"pack folder {folder.name!r}: key {key!r} must match the folder name")
    skill = folder / "SKILL.md"
    return PackInfo(
        key=key,
        name=str(meta.get("name") or key),
        version=str(meta.get("version") or "0.0.0"),
        description=str(meta.get("description") or ""),
        capabilities=[str(c) for c in meta.get("capabilities", [])],
        works_on=[str(c) for c in meta.get("works_on", [])],
        needs=[str(n) for n in meta.get("needs", [])],
        system_deps=[str(d) for d in meta.get("system_deps", [])],
        tools=[str(t) for t in meta.get("tools", [])],
        skill_md=skill if skill.is_file() else None,
        path=folder,
    )


def file_stamp(path: Path) -> tuple[int, int] | None:
    """When a file last changed and its size (None when it is not there)."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _folders() -> tuple[str, tuple[tuple[str, tuple[int, int]], ...]]:
    """The pack folders and when each ``pack.toml`` last changed."""
    if not PACKS_DIR.is_dir():
        return (str(PACKS_DIR), ())
    found = []
    for folder in sorted(PACKS_DIR.iterdir()):
        if folder.name.startswith((".", "_")):
            continue
        stamp = file_stamp(folder / "pack.toml")
        if stamp is not None:
            found.append((folder.name, stamp))
    return (str(PACKS_DIR), tuple(found))


_seen: tuple[Any, tuple[PackInfo, ...]] | None = None
_pack_errors: dict[str, str] = {}  # folder → why its pack.toml does not read


def _discover() -> tuple[PackInfo, ...]:
    """Every pack folder, read again when a folder or a ``pack.toml`` changed.
    A ``pack.toml`` that does not read keeps that pack as it last read (or
    leaves a new one out) and says why in ``load_error``."""
    global _seen
    stamp = _folders()
    seen = _seen
    if seen is not None and seen[0] == stamp:
        return seen[1]
    with _lock:
        before = {p.key: p for p in (seen[1] if seen else ())}
        found = []
        for name, _ in stamp[1]:
            try:
                info = _read_pack(PACKS_DIR / name)
                _pack_errors.pop(name, None)
            except (OSError, ValueError) as e:  # TOMLDecodeError is a ValueError
                _pack_errors[name] = _said(f"{name}/pack.toml does not read: {e}")
                log.warning("pack not read again: %s", _pack_errors[name])
                info = before.get(name)
            if info is not None:
                found.append(info)
        for name in set(_pack_errors) - {n for n, _ in stamp[1]}:
            _pack_errors.pop(name, None)
        # core first, then alphabetical
        out = tuple(sorted(found, key=lambda p: (p.key != CORE, p.key)))
        _seen = (stamp, out)
        return out


def available() -> list[PackInfo]:
    """Every local, vetted pack (core first)."""
    return list(_discover())


def get(key: str) -> PackInfo:
    for p in _discover():
        if p.key == key:
            return p
    raise UnknownPack(key)


# Per pack key: its files' change times when its tools.py was last loaded, the
# tool names that load registered, why the latest load failed, and a count that
# moves each time its registered tools change (``views`` checks again then).
_file_stamps: dict[str, tuple] = {}
_tool_names: dict[str, frozenset[str]] = {}
_load_errors: dict[str, str] = {}
_versions: dict[str, int] = {}


def _said(line: str) -> str:
    return line if line.endswith(".") else f"{line}."


def _why(key: str, path: Path, e: BaseException) -> str:
    """One line saying where ``tools.py`` stopped and why."""
    if isinstance(e, SyntaxError):
        line, said = e.lineno, e.msg
    else:
        line = next((f.lineno for f in reversed(traceback.extract_tb(e.__traceback__))
                     if f.filename == str(path)), None)  # fmt: skip
        said = str(e)
    at = f" (line {line})" if line else ""
    return _said(f"{key}/tools.py does not load{at}: {type(e).__name__}: {said}"[:400])


def _load_one(key: str) -> None:
    """Load ``packs/<key>/tools.py`` and swap its tools in for the ones it had.
    Only that exact file is run (a link that leads out of the folder is
    refused); a file that fails changes nothing and is remembered as why."""
    from ..tools import registry  # noqa: PLC0415 — the tools import packs

    old = _tool_names.get(key, frozenset())
    folder = PACKS_DIR / key
    path = folder / "tools.py"
    mod_name = f"second_nature_packs.{key}.tools"
    if not path.is_file():
        registry.replace(old, {})
        sys.modules.pop(mod_name, None)
        _tool_names.pop(key, None)
        _load_errors.pop(key, None)
        _versions[key] = _versions.get(key, 0) + 1
        return
    real = path.resolve()
    if real != PACKS_DIR.resolve() / key / "tools.py":
        _load_errors[key] = f"{key}/tools.py does not load: it leads outside packs/{key}/."
        log.warning("pack tools not loaded: %s", _load_errors[key])
        return
    spec = importlib.util.spec_from_file_location(mod_name, real)
    if spec is None:  # pragma: no cover
        _load_errors[key] = f"{key}/tools.py does not load."
        return
    module = importlib.util.module_from_spec(spec)
    before = sys.modules.get(mod_name)
    sys.modules[mod_name] = module  # its models resolve their names in this module
    try:
        # compiled from the text each time: a cached build of an earlier edit
        # (same second, same size) is never run instead
        code = compile(real.read_bytes(), str(real), "exec")
        with registry.collecting(key, old) as found:
            exec(code, module.__dict__)  # noqa: S102 — a local, vetted pack file
    except BaseException as e:
        if before is None:
            sys.modules.pop(mod_name, None)
        else:
            sys.modules[mod_name] = before
        if not isinstance(e, Exception):
            raise
        _load_errors[key] = _why(key, real, e)
        log.warning("pack tools not loaded again: %s", _load_errors[key])
        return
    registry.replace(old, found)
    _tool_names[key] = frozenset(found)
    _load_errors.pop(key, None)
    _versions[key] = _versions.get(key, 0) + 1


def load_tools() -> None:
    """Load every pack's ``tools.py`` so its @tool functions register, and
    load one again whenever its ``pack.toml``, ``tools.py`` or ``views.toml``
    changed since (a re-registered tool replaces the old one; a tool gone
    from the file goes away; a pack folder gone takes its tools with it).
    Cheap when nothing changed: a few file change times are compared."""
    with _lock:
        found = {p.key: p for p in _discover()}
        for key in set(_file_stamps) - set(found):
            _file_stamps.pop(key)
            sys.modules.pop(f"second_nature_packs.{key}.tools", None)
            from ..tools import registry  # noqa: PLC0415

            registry.replace(_tool_names.pop(key, frozenset()), {})
            _load_errors.pop(key, None)
            _versions[key] = _versions.get(key, 0) + 1
        for key in found:
            stamp = tuple(file_stamp(PACKS_DIR / key / f) for f in FILES)
            if _file_stamps.get(key) == stamp:
                continue
            _file_stamps[key] = stamp
            _load_one(key)


def refresh_tools() -> bool:
    """``load_tools`` once the packs have loaded at least once (before that
    there is nothing to load again); True when any pack's tools changed."""
    if not _file_stamps:
        return False
    before = dict(_versions)
    load_tools()
    return _versions != before


def tools_version(key: str) -> tuple[int, str | None]:
    """How many times this pack's tools changed, and why its latest load failed."""
    return (_versions.get(key, 0), load_error(key))


def load_error(key: str) -> str | None:
    """Why this pack's ``pack.toml`` or ``tools.py`` did not load, or None."""
    return _pack_errors.get(key) or _load_errors.get(key)


# --- Per-tenant state -------------------------------------------------------


def installed(conn) -> set[str]:
    """Pack keys enabled for this tenant (core always included)."""
    rows = db.query(conn, "SELECT pack_key FROM packs_installed")
    known = {p.key for p in _discover()}
    return {CORE} | {r["pack_key"] for r in rows if r["pack_key"] in known}


def is_enabled(conn, key: str) -> bool:
    return key == CORE or key in installed(conn)


def require_enabled(conn, key: str, tool_name: str) -> None:
    """Called at the top of every non-core pack tool body: a tenant that has
    not installed the pack gets ``gate_denied`` (audited), never a run."""
    if not is_enabled(conn, key):
        from ..tools import GateDenied  # noqa: PLC0415

        raise GateDenied(tool_name, f"pack {key!r} is not installed for this workspace")


def install(conn, session, key: str) -> None:
    """Enable a local pack for the session's tenant. Idempotent. Refuses keys
    that are not local pack folders (there is no remote registry: nothing is
    fetched, only vetted packs shipped in this repository can be enabled)."""
    info = get(key)  # raises UnknownPack
    if info.always_on:
        return
    db.execute(
        conn,
        """
        INSERT INTO packs_installed (tenant_id, pack_key, version, installed_by_user_id)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (tenant_id, pack_key) DO NOTHING
        """,
        (conn.tenant_id, info.key, info.version, session.user_id),
    )


def tools_for(conn) -> list[str]:
    """Tool names usable by this tenant: core pack + built-in backend tools
    (pack ``core``) + tools of the tenant's installed packs."""
    from .. import tools  # noqa: PLC0415

    tools.load_all()
    enabled = installed(conn)
    return [t.name for t in tools.list_tools() if (t.pack or CORE) in enabled]


def all_tools_for(conn) -> list[str]:
    """``tools_for`` plus the tools of the servers the workspace linked
    (``backend/linked_tools.py``). Resolve those with ``tools.get(name, conn)``."""
    from .. import tools  # noqa: PLC0415

    return tools_for(conn) + [t.name for t in tools.tenant_tools(conn)]


def pack_tools(key: str) -> list[Any]:
    """Registered tools of one pack (``RegisteredTool``)."""
    from .. import tools  # noqa: PLC0415

    tools.load_all()
    return tools.list_tools(pack=key)


# --- Suggestion heuristic (used by the priors compiler) ---------------------


def _norm(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "


def match_capabilities(text: str) -> list[dict[str, Any]]:
    """Which non-core packs a free-text "what do you do" answer points at.

    Deterministic keyword/phrase match against each pack's ``capabilities``.
    Returns ``[{key, name, score, matched:[…], needs:[…], why}]`` sorted by
    score (best first); packs with no match are omitted. The priors compiler
    turns these into ``capabilities`` / ``pack.<key>`` derived fields."""
    hay = _norm(text or "")
    out = []
    for p in _discover():
        if p.always_on:
            continue
        matched = [c for c in p.capabilities if _norm(c) in hay]
        if not matched:
            continue
        shown = ", ".join(f'"{m}"' for m in matched[:3])
        out.append(
            {
                "key": p.key,
                "name": p.name,
                "score": len(matched),
                "matched": matched,
                "needs": list(p.needs),
                "why": f"You mentioned {shown}.",
            }
        )
    return sorted(out, key=lambda m: (-m["score"], m["key"]))


def match_files(kinds: dict[str, int], links: int = 0) -> list[dict[str, Any]]:
    """Which non-core packs have tools that take what was dropped or linked.

    ``kinds`` is the file count per kind, ``links`` the web addresses found in
    the files. A pack matches only through its declared ``works_on``; returns
    ``[{key, name, needs, found: {kind: n}}]`` (most files first). Nothing here
    reads words: a document is not evidence that someone does research."""
    out = []
    have = {**{k: int(n) for k, n in (kinds or {}).items()}, "links": int(links or 0)}
    for p in _discover():
        if p.always_on:
            continue
        found = {k: have[k] for k in p.works_on if have.get(k, 0) > 0}
        if found:
            out.append({"key": p.key, "name": p.name, "needs": list(p.needs), "found": found})
    return sorted(out, key=lambda m: (-sum(m["found"].values()), m["key"]))


# --- Serialisation (SPEC ``Pack``) ------------------------------------------


def suggestions(conn) -> dict[str, dict[str, Any]]:
    """pack key → the derived, not-forgotten ``capabilities``/``pack.<key>``
    field (``{field_id, suggested, why, needs, trust}``)."""
    rows = db.query(
        conn,
        """
        SELECT ff.id, ff.field, ff.derived_value, ff.confirmed_value, ff.trust
        FROM facet_fields ff JOIN facets f ON f.id = ff.facet_id
        WHERE f.key = %s AND ff.field LIKE 'pack.%%'
          AND ff.forgotten_at IS NULL AND ff.derived_value IS NOT NULL
          AND ff.trust <> 'stale'
        ORDER BY ff.created_at
        """,
        (CAPABILITIES_FACET,),
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        dv = r["derived_value"]
        if isinstance(dv, dict):
            suggested = bool(dv.get("suggested", True))
            why, needs = dv.get("why"), dv.get("needs") or []
        else:
            suggested, why, needs = bool(dv), None, []
        out[r["field"].removeprefix("pack.")] = {
            "field_id": str(r["id"]),
            "suggested": suggested,
            "why": why,
            "needs": needs,
            "trust": r["trust"],
        }
    return out


def serialize(info: PackInfo, *, installed_keys: set[str], sugg: dict[str, dict]) -> dict:
    s = sugg.get(info.key)
    return {
        "key": info.key,
        "name": info.name,
        "description": info.description,
        "version": info.version,
        "installed": info.key in installed_keys,
        "always_on": info.always_on,
        # a suggestion is only open while the pack is not installed
        "suggested": bool(s and s["suggested"]) and info.key not in installed_keys,
        "suggestion_field_id": s["field_id"] if s else None,
        "why": s["why"] if s else None,
        "needs": (s["needs"] if s and s["needs"] else info.needs),
        "tools": [
            {"name": t.name, "description": t.description, "effect": t.effect}
            for t in pack_tools(info.key)
        ],
        "system_deps": info.deps_status(),
    }


def pack_list(conn) -> list[dict]:
    inst, sugg = installed(conn), suggestions(conn)
    return [serialize(p, installed_keys=inst, sugg=sugg) for p in _discover()]


# --- Priors hook: confirming a capability suggestion installs the pack ------


def _confirmed_wants_install(value: Any) -> bool:
    """A confirmed ``{"suggested": true, …}`` (or ``true``) means "yes, enable
    it"; an edit-then-confirm to ``false`` / ``{"suggested": false}`` /
    ``{"install": false}`` means "no"."""
    if isinstance(value, dict):
        return value.get("install", value.get("suggested", True)) is not False
    return value is None or bool(value)


def on_capability_confirmed(conn, session, field: dict, value: Any = None, **_: Any) -> None:
    """``@priors.on_confirm("capabilities")`` hook, run by the confirm door in
    the confirm transaction as ``(conn, session, field_row, value=…)``.
    Confirming ``pack.<key>`` installs that pack."""
    name = str(field.get("field") or "")
    if not name.startswith("pack."):
        return
    if value is None:
        value = field.get("value", field.get("confirmed_value"))
    if not _confirmed_wants_install(value):
        return
    try:
        install(conn, session, name.removeprefix("pack."))
    except UnknownPack:
        return  # a suggestion for a pack this install doesn't ship: nothing to enable


def _register_hook() -> None:
    from .. import priors  # noqa: PLC0415

    if on_capability_confirmed not in priors.confirm_hooks(CAPABILITIES_FACET):
        priors.on_confirm(CAPABILITIES_FACET)(on_capability_confirmed)


_register_hook()
