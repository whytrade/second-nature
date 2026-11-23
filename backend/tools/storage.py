"""Storage tools: see, move, check and tidy a workspace's stored files.

Files are ``file`` artifacts whose ``path`` is a key in the tenant's store
(``backend/storage.py``; layout in ``docs/storage.md``). These tools are how an
agent operates the storage; the Files screen only reads (``listing`` / ``tree``
below are shared with ``GET /api/files``).

* ``storage.list``   read   files under a prefix, sorted and paged
* ``storage.move``   write  one file to another project / folder; same artifact id
* ``storage.verify`` read   recompute fingerprints; missing, changed, unrecorded
* ``storage.adopt``  write  bring old files into the layout; fill fingerprints and
  origin. Idempotent: a second run changes nothing.

There is deliberately no delete, export or sync here.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from .. import db, storage
from ..intake_ai.profile import kind_of
from ..packs.artifacts import PathRejected, store_for
from .registry import tool

Sort = Literal["name", "date", "size", "kind"]
_NAME = "lower(regexp_replace(a.path, '^.*/', ''))"
_ORDER = {
    "name": _NAME,
    # the file's own last change (its computer's modified time, else when it arrived)
    "date": "coalesce((a.meta ->> 'modified_at')::timestamptz, a.created_at)",
    "size": "coalesce(a.bytes, 0)",
    "kind": "coalesce(a.meta->>'kind', 'other')",
}
# The order the API owns when none is asked for: what was made (results) before what was
# brought (sources); within each, newest first; files of one kind together where the
# minute ties (a batch brought at once), then by name.
_MADE = "(a.origin = 'produced' OR split_part(a.path, '/', 2) = 'results')"
_DEFAULT_ORDER = (
    f"{_MADE} DESC, date_trunc('minute', {_ORDER['date']}) DESC, {_ORDER['kind']} ASC, "
    f"{_ORDER['date']} DESC"
)
_HEX_TAIL = re.compile(r"^(?P<stem>.+)-[0-9a-f]{8}(?P<ext>\.[A-Za-z0-9]+)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# a file brought into the inbox (inbox/<day>/<what was brought>), and the folder it
# was brought in: the first folder of what was brought, '' for a file brought alone
_DROPPED = r"^inbox/[0-9]{4}-[0-9]{2}-[0-9]{2}/"
_GROUP = "CASE WHEN split_part(path, '/', 4) <> '' THEN split_part(path, '/', 3) ELSE '' END"
REPORT_CAP = 500


# --- shared reads (tool + GET /api/files) -------------------------------------


def _prefix(raw: str) -> str:
    """A listing prefix as a key prefix ending in ``/`` ('' = everything)."""
    raw = (raw or "").strip()
    if not raw or raw == "/":
        return ""
    return storage.clean_key(raw) + "/"


def listing(
    conn,
    *,
    prefix: str = "",
    sort: str | None = None,
    descending: bool | None = None,
    limit: int = 100,
    offset: int = 0,
    group: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """``(rows, total)`` of stored files under ``prefix``. With no ``sort``, the
    API's own order (``_DEFAULT_ORDER``: made before brought, newest first). Newest /
    largest first by default for date and size; A→Z for name and kind. ``group``:
    only the inbox's files brought in that folder ('' = brought loose)."""
    pre = _prefix(prefix)
    if sort is None:
        order = f"{_DEFAULT_ORDER}, {_NAME} ASC, a.id ASC"
    else:
        if descending is None:
            descending = sort in ("date", "size")
        direction = "DESC" if descending else "ASC"
        order = f"{_ORDER[sort]} {direction}, {_NAME} ASC, a.id ASC"
    where = "a.kind = 'file' AND a.path IS NOT NULL AND starts_with(a.path, %s)"
    args: tuple = (pre,)
    if group is not None:  # the inbox's files by the folder they were brought in ('' = loose)
        where += f" AND a.path ~ '{_DROPPED}' AND {_GROUP.replace('path', 'a.path')} = %s"
        args = (pre, group)
    total = db.query_one(conn, f"SELECT count(*) AS n FROM artifacts a WHERE {where}", args)["n"]
    rows = db.query(
        conn,
        f"""
        SELECT a.id, a.title, a.path, a.mime, a.bytes, a.sha256, a.origin, a.created_at,
               a.updated_at, a.meta, a.project_id, a.task_id, a.derived_from,
               tp.key || '-' || t.seq AS task_ref, t.title AS task_title,
               s.path AS source_path
        FROM artifacts a
        LEFT JOIN tasks t ON t.id = a.task_id
        LEFT JOIN projects tp ON tp.id = t.project_id
        LEFT JOIN artifacts s ON s.id = a.derived_from
        WHERE {where}
        ORDER BY {order}
        LIMIT %s OFFSET %s
        """,
        (*args, limit, offset),
    )
    return [_row(r) for r in rows], total


def _modified_iso(r: dict[str, Any]) -> str | None:
    """When the file itself last changed: its computer's modified time where it
    said (kept on upload, and each time a linked file's content changes), else
    when it arrived."""
    raw = (r.get("meta") or {}).get("modified_at")
    if isinstance(raw, str) and raw:
        return raw
    at = r.get("created_at")
    return at.isoformat() if at else None


def _row(r: dict[str, Any]) -> dict[str, Any]:
    path = r["path"]
    name = path.rsplit("/", 1)[-1]
    folder, area, _ = storage.split_key(path)
    source = r.get("source_path")
    return {
        "artifact_id": str(r["id"]),
        "name": name,
        "path": path,
        "folder": folder,
        "area": area,
        "kind": (r.get("meta") or {}).get("kind") or kind_of(name),
        "mime": r.get("mime"),
        "bytes": r.get("bytes"),
        "sha256": r.get("sha256"),
        "origin": r.get("origin"),
        "task_id": str(r["task_id"]) if r.get("task_id") else None,
        "task_ref": r.get("task_ref"),
        "derived_from": str(r["derived_from"]) if r.get("derived_from") else None,
        "derived_from_name": source.rsplit("/", 1)[-1] if source else None,
        "derived_from_path": source,
        "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
        "modified_at": _modified_iso(r),
        # a linked folder's file that left the person's folder (kept here, marked)
        "gone": bool((r.get("meta") or {}).get("gone_at")),
    }


def tree(conn) -> dict[str, Any]:
    """Folders that hold files: one node per project (``sources`` / ``results``),
    one for the inbox, and any folder not in the layout yet (before adopt)."""
    groups = db.query(
        conn,
        """
        SELECT CASE WHEN position('/' in path) > 0 THEN split_part(path, '/', 1) ELSE '' END
                   AS folder,
               CASE WHEN split_part(path, '/', 3) <> '' THEN split_part(path, '/', 2) ELSE '' END
                   AS area,
               count(*) AS files, coalesce(sum(bytes), 0) AS bytes
        FROM artifacts WHERE kind = 'file' AND path IS NOT NULL
        GROUP BY 1, 2
        """,
    )
    projects = {
        r["key"]: r
        for r in db.query(conn, "SELECT id, key, name, is_inbox FROM projects ORDER BY created_at")
    }
    nodes: dict[str, dict[str, Any]] = {}
    for g in groups:
        folder, area = g["folder"], g["area"]
        project = projects.get(folder)
        filed = storage.in_layout(f"{folder}/{area}/x")
        if folder == storage.INBOX and filed:
            kind, name, pid = "inbox", "Inbox", None
        elif project is not None and not project["is_inbox"] and filed:
            kind, name, pid = "project", project["name"], str(project["id"])
        else:
            kind, name, pid, area = "unfiled", folder, None, ""
        node = nodes.setdefault(
            f"{kind}:{folder}",
            {"folder": folder, "name": name, "kind": kind, "project_id": pid,
             "prefix": f"{folder}/" if folder else "", "files": 0, "bytes": 0, "children": {}},
        )  # fmt: skip
        node["files"] += g["files"]
        node["bytes"] += int(g["bytes"])
        if area:
            child = node["children"].setdefault(
                area, {"area": area, "prefix": f"{folder}/{area}/", "files": 0, "bytes": 0}
            )
            child["files"] += g["files"]
            child["bytes"] += int(g["bytes"])
    rank = {"project": 0, "inbox": 1, "unfiled": 2}
    order = {k: i for i, k in enumerate(projects)}

    def child_order(c: dict[str, Any]) -> tuple:
        a = c["area"]
        if _DATE.match(a):  # inbox drops: newest day first, after sources / results
            return (2, -int(a.replace("-", "")))
        return (0 if a == storage.SOURCES else 1, 0)

    # the inbox by what was brought (each folder, newest first; files brought alone
    # last), rather than by the day it came in: where a person looks for it
    inbox = nodes.get(f"inbox:{storage.INBOX}")
    if inbox is not None:
        inbox["children"] = {a: c for a, c in inbox["children"].items() if not _DATE.match(a)}
        brought = db.query(
            conn,
            f"""
            SELECT {_GROUP} AS grp, count(*) AS files, coalesce(sum(bytes), 0) AS bytes,
                   max(created_at) AS last
            FROM artifacts WHERE kind = 'file' AND path ~ '{_DROPPED}'
            GROUP BY 1 ORDER BY (({_GROUP}) = ''), max(created_at) DESC, 1
            """,
        )
        groups_in = [{"area": "brought", "group": b["grp"], "prefix": f"{storage.INBOX}/",
                      "files": b["files"], "bytes": int(b["bytes"])} for b in brought]  # fmt: skip
    out = []
    for node in sorted(
        nodes.values(), key=lambda n: (rank[n["kind"]], order.get(n["folder"], 0), n["folder"])
    ):
        kids = sorted(node["children"].values(), key=child_order)
        if node is inbox:
            kids = groups_in + kids
        out.append({**node, "children": kids})
    total_files = sum(n["files"] for n in out)
    total_bytes = sum(n["bytes"] for n in out)
    return {"tree": out, "total_files": total_files, "total_bytes": total_bytes}


# --- storage.list -----------------------------------------------------------


class ListIn(BaseModel):
    prefix: str = Field(
        default="",
        max_length=1000,
        description=(
            'Folder to list, e.g. "NL" (a project key), "NL/results", "inbox", '
            '"inbox/2026-11-24". Empty lists everything.'
        ),
    )
    sort: Sort | None = Field(
        default=None, description="Default: what was made before what was brought, newest first"
    )
    descending: bool | None = Field(
        default=None, description="Default: newest / largest first; A to Z for name and kind"
    )
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=1_000_000)


class StoredFile(BaseModel):
    artifact_id: str
    name: str
    path: str
    folder: str = ""
    area: str = ""
    kind: str = "other"
    mime: str | None = None
    bytes: int | None = None
    sha256: str | None = None
    origin: str | None = None
    task_id: str | None = None
    task_ref: str | None = None
    derived_from: str | None = None
    derived_from_name: str | None = None
    derived_from_path: str | None = None
    created_at: str | None = None
    gone: bool = False


class ListOut(BaseModel):
    files: list[StoredFile]
    total: int
    offset: int
    more: bool


@tool(
    name="storage.list",
    description=(
        "List this workspace's stored files under a folder (project key, project/sources, "
        "project/results or inbox), sorted by name, date, size or kind, with paging."
    ),
    effect="read",
    pack="core",
)
def storage_list(inp: ListIn, *, conn: db.TenantConn) -> ListOut:
    rows, total = listing(
        conn, prefix=inp.prefix, sort=inp.sort, descending=inp.descending,
        limit=inp.limit, offset=inp.offset,
    )  # fmt: skip
    return ListOut(
        files=[StoredFile(**r) for r in rows],
        total=total,
        offset=inp.offset,
        more=inp.offset + len(rows) < total,
    )


# --- storage.move -----------------------------------------------------------


class MoveIn(BaseModel):
    artifact_id: UUID
    project_key: str | None = Field(
        default=None,
        pattern=r"^[A-Z]{2,5}$",
        description="Key of the project to move the file into; omit to move it to the inbox",
    )
    area: Literal["sources", "results"] | None = Field(
        default=None,
        description="Default: results for a file a task produced, sources for anything else",
    )
    subfolder: str | None = Field(
        default=None,
        max_length=500,
        description="Folder inside the area, e.g. footage/day-1. Default: keep the current one",
    )


class MoveOut(BaseModel):
    artifact_id: str
    from_path: str
    path: str
    moved: bool


def _project_by_key(conn, key: str) -> dict[str, Any]:
    row = db.query_one(conn, "SELECT id, key, is_inbox FROM projects WHERE key = %s", (key,))
    if row is None:
        raise LookupError(f"no project with key {key}")
    return row


@tool(
    name="storage.move",
    description=(
        "Move one stored file to another project (its sources or results) or to the inbox. "
        "The file keeps its artifact id; the record and the bytes move together."
    ),
    effect="write",
    pack="core",
)
def storage_move(inp: MoveIn, *, conn: db.TenantConn) -> MoveOut:
    art = db.query_one(
        conn,
        "SELECT * FROM artifacts WHERE id = %s AND kind = 'file' AND path IS NOT NULL FOR UPDATE",
        (inp.artifact_id,),
    )
    if art is None:
        raise LookupError("no stored file with that id")
    store = store_for(conn)
    old = art["path"]
    if not store.exists(old):
        raise FileNotFoundError(f"{old} is recorded but not in storage (run storage.verify)")
    project = _project_by_key(conn, inp.project_key) if inp.project_key else None
    folder = (
        storage.project_folder(project["key"], is_inbox=project["is_inbox"])
        if project
        else storage.INBOX
    )
    area = inp.area or (storage.RESULTS if art["origin"] == "produced" else storage.SOURCES)
    name = old.rsplit("/", 1)[-1]
    cur_folder, cur_area, cur_rest = storage.split_key(old)
    if inp.subfolder is not None:
        sub = storage.clean_key(inp.subfolder) if inp.subfolder.strip("/ ") else ""
    elif cur_area and "/" in cur_rest:
        sub = cur_rest.rsplit("/", 1)[0]
    else:
        sub = ""
    rel = f"{sub}/{name}" if sub else name
    if area == storage.RESULTS:
        dest = storage.result_key(folder, rel)
    else:
        day = (
            date.fromisoformat(cur_area)
            if cur_folder == storage.INBOX and _DATE.match(cur_area)
            else None
        )
        dest = storage.source_key(folder, rel, day=day)
    if storage.is_hidden(dest):
        raise PathRejected("files cannot be moved into a hidden folder")
    project_id = project["id"] if project else None
    if dest == old:
        if art["project_id"] != project_id:
            db.execute(
                conn, "UPDATE artifacts SET project_id = %s WHERE id = %s", (project_id, art["id"])
            )
        return MoveOut(artifact_id=str(art["id"]), from_path=old, path=old, moved=False)
    dest = storage.free_key(store, dest)
    db.execute(
        conn,
        "UPDATE artifacts SET path = %s, project_id = %s WHERE id = %s",
        (dest, project_id, art["id"]),
    )
    # Last step: if the bytes cannot move, the raise rolls the record back.
    store.move(old, dest)
    return MoveOut(artifact_id=str(art["id"]), from_path=old, path=dest, moved=True)


# --- storage.verify ---------------------------------------------------------


class VerifyIn(BaseModel):
    prefix: str = Field(default="", max_length=1000, description="Folder to check; empty = all")
    limit: int = Field(default=200, ge=1, le=REPORT_CAP, description="Most entries per list")


class Finding(BaseModel):
    path: str
    artifact_id: str | None = None
    detail: str = ""


class VerifyOut(BaseModel):
    checked: int
    intact: int
    missing: list[Finding]
    changed: list[Finding]
    unrecorded: list[Finding]
    without_fingerprint: int
    outside_layout: int
    truncated: bool


@tool(
    name="storage.verify",
    description=(
        "Recompute the fingerprint of every stored file and report what is missing (recorded, "
        "no bytes), changed (bytes differ from the record) and unrecorded (bytes, no record)."
    ),
    effect="read",
    pack="core",
)
def storage_verify(inp: VerifyIn, *, conn: db.TenantConn) -> VerifyOut:
    store = store_for(conn)
    pre = _prefix(inp.prefix)
    rows = db.query(
        conn,
        """
        SELECT id, path, bytes, sha256 FROM artifacts
        WHERE kind = 'file' AND path IS NOT NULL AND starts_with(path, %s) ORDER BY path, id
        """,
        (pre,),
    )
    missing: list[Finding] = []
    changed: list[Finding] = []
    intact = bare = outside = 0
    recorded: set[str] = set()
    for r in rows:
        path, aid = r["path"], str(r["id"])
        recorded.add(path)
        outside += not storage.in_layout(path)
        try:
            st = store.stat(path)
        except PathRejected:
            st = None
        if st is None:
            missing.append(Finding(path=path, artifact_id=aid, detail="recorded, not in storage"))
            continue
        if r["sha256"] is None:
            bare += 1
            if r["bytes"] is not None and int(r["bytes"]) != st.bytes:
                changed.append(Finding(path=path, artifact_id=aid,
                                       detail=f"{st.bytes} bytes stored, {r['bytes']} recorded"))  # fmt: skip
            continue
        if storage.fingerprint(store, path) != r["sha256"]:
            changed.append(Finding(path=path, artifact_id=aid,
                                   detail="fingerprint differs from the record"))  # fmt: skip
        else:
            intact += 1
    unrecorded = [
        Finding(path=s.key, detail=f"{s.bytes} bytes, no record")
        for s in store.list(pre.rstrip("/"))
        if s.key not in recorded
    ]
    cap = inp.limit
    return VerifyOut(
        checked=len(rows),
        intact=intact,
        missing=missing[:cap],
        changed=changed[:cap],
        unrecorded=unrecorded[:cap],
        without_fingerprint=bare,
        outside_layout=outside,
        truncated=max(len(missing), len(changed), len(unrecorded)) > cap,
    )


# --- storage.adopt ----------------------------------------------------------


class AdoptIn(BaseModel):
    dry_run: bool = Field(default=False, description="Report what would change; change nothing")


class Moved(BaseModel):
    artifact_id: str
    from_path: str
    path: str


class AdoptOut(BaseModel):
    files: int
    moved: int
    fingerprinted: int
    origin_set: int
    linked_to_source: int
    relinked: int
    unchanged: int
    missing: list[Finding]
    unrecorded: int
    moves: list[Moved]
    dry_run: bool


def _infer_origin(r: dict[str, Any]) -> str:
    source = str((r.get("meta") or {}).get("source") or "")
    if source == "intake":
        return "dropped"
    if source.startswith("media.") or source == "files.save" or r.get("task_id") or r.get("run_id"):
        return "produced"
    return "seeded"  # recorded without a tool saying how it got here


def _human_name(r: dict[str, Any]) -> str:
    """The file name without the random tail old tool outputs carried."""
    name = r["path"].rsplit("/", 1)[-1]
    source = str((r.get("meta") or {}).get("source") or "")
    m = _HEX_TAIL.match(name)
    if m and (source.startswith("media.") or source == "files.save"):
        return m["stem"] + (m["ext"] or "")
    return name


def _target(r: dict[str, Any], origin: str) -> str:
    folder = (
        storage.project_folder(r["project_key"], is_inbox=r["is_inbox"])
        if r.get("project_key")
        else storage.INBOX
    )
    name = _human_name(r)
    if origin == "produced":
        return storage.result_key(folder, name)
    rel = (r.get("meta") or {}).get("relative_path")
    try:
        rel = storage.clean_key(rel) if isinstance(rel, str) and rel else name
    except PathRejected:
        rel = name
    day = r["created_at"].date() if r.get("created_at") else None
    return storage.source_key(folder, rel, day=day)


@tool(
    name="storage.adopt",
    description=(
        "Bring this workspace's existing files into the storage layout (project/sources, "
        "project/results, inbox/date) and fill in missing fingerprints, origin and source "
        "links. Safe to run again: a second run changes nothing."
    ),
    effect="write",
    pack="core",
)
def storage_adopt(inp: AdoptIn, *, conn: db.TenantConn) -> AdoptOut:
    store = store_for(conn)
    rows = db.query(
        conn,
        """
        SELECT a.*, p.key AS project_key, p.is_inbox
        FROM artifacts a LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.kind = 'file' AND a.path IS NOT NULL
        ORDER BY a.created_at, a.id
        FOR UPDATE OF a
        """,
    )
    by_path = {r["path"]: r["id"] for r in rows}
    loose = {s.key for s in store.list("")} - set(by_path)
    loose_sha: dict[str, str] | None = None  # fingerprint → key, built only if needed
    taken: set[str] = set()
    moves: list[Moved] = []
    missing: list[Finding] = []
    n_sha = n_origin = n_link = n_relink = n_same = 0

    for r in rows:
        aid, old = r["id"], r["path"]
        meta = dict(r.get("meta") or {})
        origin = r["origin"] or _infer_origin(r)
        try:
            key = storage.clean_key(old)
            present = store.exists(key)
        except PathRejected:
            missing.append(Finding(path=old, artifact_id=str(aid), detail="not a storage key"))
            continue
        relinked = False
        if not present:
            # An earlier move whose record was lost: find the bytes again.
            found = None
            if r["sha256"]:
                if loose_sha is None:
                    loose_sha = {storage.fingerprint(store, k): k for k in sorted(loose)}
                found = loose_sha.get(r["sha256"])
            else:
                want = _target(r, origin)
                found = want if want in loose else None
            if found is None or found not in loose:
                missing.append(
                    Finding(path=old, artifact_id=str(aid), detail="recorded, not in storage")
                )
                continue
            loose.discard(found)
            key, relinked = found, True
            n_relink += 1
        if not storage.in_layout(key):
            dest = storage.free_key(store, _target(r, origin), taken)
            taken.add(dest)
            if not inp.dry_run:
                store.move(key, dest)
            moves.append(Moved(artifact_id=str(aid), from_path=old, path=dest))
            live, key = (key if inp.dry_run else dest), dest
        else:
            live = key
        sets: dict[str, Any] = {}
        if key != old:
            sets["path"] = key
            base_old, base_new = old.rsplit("/", 1)[-1], key.rsplit("/", 1)[-1]
            if r["title"] == base_old and base_new != base_old:
                sets["title"] = base_new
        if r["sha256"] is None:
            n_sha += 1
            if not inp.dry_run:
                sets["sha256"] = storage.fingerprint(store, live)
        if r["bytes"] is None and not inp.dry_run:
            st = store.stat(live)
            sets["bytes"] = st.bytes if st else None
        if r["origin"] is None:
            n_origin += 1
            sets["origin"] = origin
        source = by_path.get(meta.get("input")) if isinstance(meta.get("input"), str) else None
        if r["derived_from"] is None and source is not None and source != aid:
            n_link += 1
            sets["derived_from"] = source
        new_meta = dict(meta)
        new_meta.setdefault("kind", kind_of(key))
        poster = meta.get("poster")
        if isinstance(poster, str) and poster and not poster.startswith(f"{storage.PREVIEWS}/"):
            # Old posters sat beside the video; they are previews, not files.
            try:
                if store.exists(poster):
                    hidden = f"{storage.PREVIEWS}/{uuid4().hex}.jpg"
                    if not inp.dry_run:
                        store.move(poster, hidden)
                        new_meta["poster"] = hidden
                    loose.discard(poster)
            except PathRejected:
                pass
        if new_meta != meta and not inp.dry_run:
            sets["meta"] = db.Jsonb(new_meta)
        changed = bool(sets) or relinked or (r["sha256"] is None)
        if not changed:
            n_same += 1
        elif sets and not inp.dry_run:
            cols = ", ".join(f"{c} = %s" for c in sets)
            db.execute(conn, f"UPDATE artifacts SET {cols} WHERE id = %s", (*sets.values(), aid))

    return AdoptOut(
        files=len(rows),
        moved=len(moves),
        fingerprinted=n_sha,
        origin_set=n_origin,
        linked_to_source=n_link,
        relinked=n_relink,
        unchanged=n_same,
        missing=missing[:REPORT_CAP],
        unrecorded=len(loose),
        moves=moves[:REPORT_CAP],
        dry_run=inp.dry_run,
    )
