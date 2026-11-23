"""Onboarding: one start screen, then the workspace (``start`` → ``done``).

The start screen holds a name, the model and what the person brings — files or
a folder, repositories, a chat export or agent sessions from any computer —
in any order; none of it is a gate. Going through (``enter``) depends on
nothing but a name. Bringing more after that (Files, Home) is read the same
way. Code reads what was brought into evidence (``intake_ai.evidence``:
checkable facts with ids); with a model, one call words guesses that cite
that evidence (``intake_ai.read``): what they do, and 2–5 places to start,
best first, each with why, what it needs and a candid limit. Code checks
every guess and drops what fails. The guesses land on Home (``brought``),
where the person corrects them (their words are evidence too), sets one
aside, or starts one: only that asks the planner for a plan (``start_want``),
a proposal that can be dismissed; nothing runs until it is accepted.

No model connected (``intake_ai.model_connected``): no guesses at all; what the
files show is still shown.

No position is stored or derived from answers: ``step`` is ``start`` until
``tenants.onboarded_at`` is set, ``done`` after. The persisted onboarding data
is ``tenants.onboarding = {step, answers}`` plus ``onboarded_at``.

Model work never runs inside the request that asked for it, and never while
the workspace row is held (``_answers_locked``, or any write of the row: a
model call's usage is written on a connection of its own). An answer that
brings something new marks the read as wanted (``read.status = "reading"``,
``read.want`` = what it would read) and commits; ``read_behind`` runs it
after the answer is sent, one at a time per workspace, and writes back only
the read's own fields onto the answers as they are by then (anything brought
meanwhile asks for one more read). A read whose runner died (a restart) is
picked up again by the next poll. The same answer again, with nothing new to
read (the same evidence, words, wording and model: ``_basis``), reads
nothing.

The first project does not take the dropped files: they stay where they were
dropped, together, and a step that rests on one names it (``spec.sources``).

What the system "knows" is not computed here: the priors compiler
(``priors.maybe_compile(reason="onboarding")``) turns the answers into derived
facts (``intake_ai.candidates``). Nothing here writes a confirmed value.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from . import db, packs, priors
from .priors.views import iso as _iso
from .priors.views import prior_fields

log = logging.getLogger(__name__)

MAX_PROFILE_FILES = 5000
WORDS_CHARS = 2000


def _step(onboarded_at: Any) -> str:
    """``start`` until the person goes through to the workspace, ``done`` after:
    nothing they answered, or left out, holds them anywhere."""
    return "done" if onboarded_at is not None else "start"


def _brought_any(answers: dict) -> bool:
    """Something was brought that a read could use: files, earlier assistant
    use, or their own words."""
    return "drop" in answers or "identity" in answers or bool(answers.get("history"))


def _tenant(conn) -> dict:
    return db.query_one(
        conn,
        "SELECT id, name, onboarding, onboarded_at FROM tenants WHERE id = %s",
        (conn.tenant_id,),
    )


def facts(conn) -> list[dict]:
    """Every live (not forgotten, has a value) field as a PriorField. Skills
    (how a kind of job gets done) are learned from finished work, not shown here."""
    return [
        f
        for f in prior_fields(conn)
        if (f["derived_value"] is not None or f["confirmed_value"] is not None)
        and f["facet"] != "how"
    ]


# --- State + beats -----------------------------------------------------------


def state(conn) -> dict:
    t = _tenant(conn)
    ob = t["onboarding"] or {}
    answers = ob.get("answers") or {}
    return {
        "step": _step(t["onboarded_at"]),
        "answers": answers,
        "facts": facts(conn),
        "read": read_state(answers),
        "packs": packs.pack_list(conn),
        "org_name": t["name"],
        "onboarded_at": _iso(t["onboarded_at"]),
        "uploads": uploads(conn, t["onboarded_at"]),
    }


MAX_UPLOADS_SHOWN = 2000


def uploads(conn, onboarded_at: Any = None) -> dict | None:
    """What the drop beat already holds, so a reload shows it again (and a
    second pick adds to it instead of filing the same files twice): the
    newest upload batch whose files are in no project yet, as
    ``{batch, files: [{artifact_id, relative_path, bytes, kind, mime}]}``.
    None once onboarded, or before anything was uploaded."""
    if onboarded_at is not None:
        return None
    row = db.query_one(
        conn,
        """
        SELECT meta->>'batch' AS batch FROM artifacts
        WHERE kind = 'file' AND meta->>'source' = 'intake' AND project_id IS NULL
          AND coalesce(meta->>'batch', '') <> ''
        GROUP BY 1 ORDER BY max(created_at) DESC LIMIT 1
        """,
    )
    if row is None:
        return None
    rows = db.query(
        conn,
        """
        SELECT id, bytes, mime, meta FROM artifacts
        WHERE kind = 'file' AND meta->>'source' = 'intake' AND meta->>'batch' = %s
        ORDER BY created_at, id LIMIT %s
        """,
        (row["batch"], MAX_UPLOADS_SHOWN),
    )
    files = []
    for r in rows:
        meta = r["meta"] or {}
        files.append({"artifact_id": str(r["id"]),
                      "relative_path": str(meta.get("relative_path") or ""),
                      "bytes": int(r["bytes"] or 0), "kind": str(meta.get("kind") or "other"),
                      "mime": r["mime"] or ""})  # fmt: skip
    return {"batch": row["batch"], "files": files}


def _save(conn, answers: dict, onboarded_at: Any = None) -> None:
    """Write the answers back. This holds the workspace row until the
    transaction ends: no model is called after it in the same transaction."""
    step = _step(onboarded_at)
    db.execute(
        conn,
        "UPDATE tenants SET onboarding = %s WHERE id = %s",
        ({"step": step, "answers": answers}, conn.tenant_id),
    )


def _answers(conn) -> tuple[dict, Any]:
    t = _tenant(conn)
    return dict((t["onboarding"] or {}).get("answers") or {}), t["onboarded_at"]


def _answers_locked(conn) -> tuple[dict, Any]:
    """The answers as they are now, the row held until this transaction ends:
    for a change that writes them back (a read that finished meanwhile, or a
    second device's answer, is never written over with an older copy). The
    lock an UPDATE of the row takes. Never followed by a model call in the
    same transaction: model work runs before it, or behind, on its own."""
    t = db.query_one(
        conn, "SELECT onboarding, onboarded_at FROM tenants WHERE id = %s FOR NO KEY UPDATE",
        (conn.tenant_id,),
    )  # fmt: skip
    return dict((t["onboarding"] or {}).get("answers") or {}), t["onboarded_at"]


def answer_identity(conn, session, *, org_name: str, what_you_do: str) -> None:
    """Their own words: a line about what they do (evidence, like a file)."""
    answers, done_at = _answers_locked(conn)
    org_name, what_you_do = org_name.strip(), what_you_do.strip()
    if org_name:
        db.execute(conn, "UPDATE tenants SET name = %s WHERE id = %s", (org_name, conn.tenant_id))
    answers["identity"] = {"org_name": org_name, "what_you_do": what_you_do}
    _read(conn, answers)
    _save(conn, answers, done_at)


def _batch_files(conn, batches: list[str], modified: dict[str, Any] | None = None) -> list[dict]:
    """Uploaded files of these batches: ``{relative_path, bytes, head?, text?,
    modified?}`` (``text`` for files that are text, within the read caps,
    read in ``evidence.read_first`` order; ``modified``: the file's own
    modified time as the person's browser gave it, by relative path — the
    stored copy's is the upload's)."""
    if not batches:
        return []
    rows = db.query(
        conn,
        """
        SELECT path, bytes, meta FROM artifacts
        WHERE kind = 'file' AND meta->>'source' = 'intake' AND meta->>'batch' = ANY(%s)
        ORDER BY created_at, id LIMIT %s
        """,
        (batches, MAX_PROFILE_FILES),
    )
    return _read_rows(conn, rows, modified)


def _source_files(conn, sources: list[str]) -> list[dict]:
    """The files repositories added as sources hold here now (same shape as
    ``_batch_files``), each under its source's name. Only what is still in
    the repository; a source unlinked since is left out."""
    if not sources:
        return []
    rows = db.query(
        conn,
        """
        SELECT a.path, a.bytes, l.name AS piece_name, l.address AS piece_address,
               a.meta || jsonb_build_object('relative_path', l.folder || '/' || f.path) AS meta
        FROM folder_link_files f
        JOIN folder_links l ON l.id = f.link_id
        JOIN artifacts a ON a.id = f.artifact_id
        WHERE f.link_id = ANY(%s::uuid[]) AND f.direction = 'in' AND f.gone_at IS NULL
          AND l.kind = 'git' AND l.unlinked_at IS NULL
        ORDER BY l.created_at, f.path LIMIT %s
        """,
        (sources, MAX_PROFILE_FILES),
    )
    return _read_rows(conn, rows, None)


def _read_rows(conn, rows: list[dict], modified: dict[str, Any] | None) -> list[dict]:
    from .intake_ai import evidence  # noqa: PLC0415
    from .packs.artifacts import PathRejected, store_for  # noqa: PLC0415
    from .tools.workspace import read_head  # noqa: PLC0415

    store = store_for(conn)
    files: list[dict[str, Any]] = []
    for r in rows:
        meta = r["meta"] or {}
        rel = meta.get("relative_path") or ""
        entry: dict[str, Any] = {"relative_path": rel, "bytes": r["bytes"] or 0}
        when = (modified or {}).get(rel) or meta.get("modified_at")
        if when:
            entry["modified"] = when
        piece = _row_piece(r, rel)
        if piece:
            entry["piece"] = piece
        files.append(entry)
    budget = _ReadBudget()
    for i in evidence.read_first([f["relative_path"] for f in files],
                                 {f["relative_path"]: f.get("modified") for f in files}):  # fmt: skip
        entry, path = files[i], rows[i]["path"]
        try:
            with store.local_path(path) as local:
                rel = entry["relative_path"]
                text = (evidence.read_text(local, evidence.cap_for(rel))
                        if budget.take(rel, entry["bytes"]) else None)  # fmt: skip
                head = "\n".join(text.splitlines()[:8]) if text else read_head(local)
        except (PathRejected, FileNotFoundError):
            text = head = None
        if text:
            entry["text"] = text
        if head:
            entry["head"] = head
    return files


def repo_piece(name: str, address: str | None) -> dict | None:
    """A repository added as a source, as a piece of work: its name, and a
    hash of its address (``relevant.work``)."""
    from .intake_ai import relevant  # noqa: PLC0415

    return relevant.work(name, repo=relevant.repo_id(address),
                         alt=relevant.norm(relevant.repo_name(address)))  # fmt: skip


def _row_piece(row: dict, rel: str) -> dict | None:
    """The piece of work a stored file came in with: its repository, or the
    folder it was dropped in (a loose file is no piece)."""
    from .intake_ai import relevant  # noqa: PLC0415

    if row.get("piece_name"):
        return repo_piece(row["piece_name"], row.get("piece_address"))
    return relevant.work(rel.split("/", 1)[0]) if "/" in rel else None


class _ReadBudget:
    """How many files, and how many bytes of them, one drop reads as text."""

    def __init__(self) -> None:
        from .intake_ai import evidence  # noqa: PLC0415

        self.files, self.bytes = evidence.MAX_READ_FILES, evidence.MAX_READ_TOTAL

    def take(self, name: str, size: int) -> bool:
        from .intake_ai import evidence  # noqa: PLC0415

        size = min(int(size or 0), evidence.cap_for(name))
        if not evidence.worth_reading(name) or self.files <= 0 or size > self.bytes:
            return False
        self.files -= 1
        self.bytes -= size
        return True


def _folder_files(folders: list[str]) -> tuple[list[dict], list[str]]:
    from pathlib import Path  # noqa: PLC0415

    from .config import settings  # noqa: PLC0415
    from .intake_ai import evidence, relevant  # noqa: PLC0415
    from .tools import workspace  # noqa: PLC0415

    files: list[dict] = []
    paths: list[Path] = []
    names: list[str] = []
    for raw in folders:
        try:
            target, _ = workspace.resolve_under(raw, workspace.operator_roots())
        except workspace.WorkspaceDenied:
            continue
        found, _ = workspace.walk(
            target, max_files=settings.workspace_scan_max_files,
            max_depth=settings.workspace_scan_max_depth,
        )  # fmt: skip
        names.append(target.name)
        piece = relevant.work(target.name)
        for f in found:
            files.append({**dict(f), **({"piece": piece} if piece else {})})
            paths.append(Path(target) / f["relative_path"])
    files, paths = files[:MAX_PROFILE_FILES], paths[:MAX_PROFILE_FILES]
    budget = _ReadBudget()
    for i in evidence.read_first([f["relative_path"] for f in files],
                                 {f["relative_path"]: f.get("modified") for f in files}):  # fmt: skip
        f, path = files[i], paths[i]
        rel = f["relative_path"]
        text = evidence.read_text(path, evidence.cap_for(rel)) if budget.take(rel, f["bytes"]) else None
        head = "\n".join(text.splitlines()[:8]) if text else workspace.read_head(path)
        if head:
            f["head"] = head
        if text:
            f["text"] = text
    return files, names


def answer_drop(
    conn,
    session,
    *,
    batches: list[str] | None = None,
    folders: list[str] | None = None,
    modified: dict[str, Any] | None = None,
    sources: list[str] | None = None,
) -> None:
    """The drop beat: read what was dropped (upload batches), pointed at
    (server folders — linked through the audited ``workspace.link``) or
    added as a source (repositories the host pulled: their link ids) into a
    profile and evidence, store both on the answer, then compile. The raw
    text is never stored: only the facts and the few lines behind each.
    ``modified``: each uploaded file's own modified time (epoch ms, by
    relative path), kept with the drop: newer material wins by it. The files
    are read before the answers are held (that can take a while); a drop from
    another device that landed meanwhile is read again with this one."""
    from . import tools  # noqa: PLC0415
    from .tools import workspace  # noqa: F401, PLC0415 — registers workspace.*

    new_folders = [f for f in (folders or []) if f]
    if new_folders:
        linked = tools.call("workspace.link", {"paths": new_folders}, conn=conn, session=session)
        wanted = set(linked.roots)
        resolved = []
        for raw in new_folders:
            target, _ = workspace.resolve_under(raw, workspace.operator_roots())
            if str(target) in wanted:
                resolved.append(str(target))
        new_folders = resolved
    from .intake_ai import relevant  # noqa: PLC0415

    seen, _ = _answers(conn)
    new = {"batches": batches or [], "folders": new_folders, "modified": modified or {},
           "sources": [str(s) for s in sources or []]}  # fmt: skip
    drop = _drop_with(conn, seen.get("drop") or {}, new, relevant.statements(seen))
    answers, done_at = _answers_locked(conn)
    if (answers.get("drop") or {}) != (seen.get("drop") or {}) or _ids(answers) != _ids(seen):
        drop = _drop_with(conn, answers.get("drop") or {}, new, relevant.statements(answers))
    answers["drop"] = drop
    _read(conn, answers)
    _save(conn, answers, done_at)


NOTHING_NEW = {"batches": [], "folders": [], "modified": {}, "sources": []}


def _ids(answers: dict) -> list[str]:
    """The pieces of work the person said are not relevant, by id."""
    from .intake_ai import relevant  # noqa: PLC0415

    return sorted(s["id"] for s in relevant.statements(answers))


def _drop_with(conn, drop: dict, new: dict, said: list[dict]) -> dict:
    """The drop answer with ``new`` (batches, folders, modified times, source
    ids) added: everything in it read again into a profile and evidence. A
    folder or repository the person said is not relevant (``said``) is left
    out of both, by code, before anything is read from it; it stays brought."""
    from . import intake_ai  # noqa: PLC0415
    from .intake_ai import evidence, relevant  # noqa: PLC0415

    batches = sorted({*drop.get("batches", []), *new["batches"]})
    folders_all = list(dict.fromkeys([*drop.get("folders", []), *new["folders"]]))
    times = {**(drop.get("modified") or {}), **new["modified"]}
    sources = sorted({*drop.get("sources", []), *new["sources"]})
    up_files = _batch_files(conn, batches, times) + _source_files(conn, sources)
    dir_files, root_names = _folder_files(folders_all)
    everything = up_files + dir_files
    counts = [f for f in everything if not relevant.left_out(f.get("piece"), said)]
    analysis = intake_ai.analyse(
        [{k: v for k, v in f.items() if k not in ("text", "modified", "piece")} for f in counts],
        root_names=[n for n in root_names if not relevant.left_out(relevant.work(n), said)]
        if not up_files else None,
    )
    found = evidence.build(everything, said=said)
    return {"batches": batches, "folders": folders_all, "analysis": analysis,
            "evidence": found["evidence"], "files": found["files"],
            "count": _uploaded(conn, batches)["n"] if batches else 0,
            **({"sources": sources} if sources else {}),
            **({"modified": times} if times else {})}  # fmt: skip


def _uploaded(conn, only: list[str] | None = None) -> dict:
    """Every upload batch brought here, from any screen or device (start
    screen, Home, Files, Settings), and how many files they hold (``only``:
    of these batches): ``{batches, n}``."""
    row = db.query_one(
        conn,
        """
        SELECT coalesce(array_agg(DISTINCT meta->>'batch'), '{}') AS batches, count(*) AS n
        FROM artifacts
        WHERE kind = 'file' AND meta->>'source' = 'intake' AND coalesce(meta->>'batch', '') <> ''
          AND (%s::text[] IS NULL OR meta->>'batch' = ANY(%s::text[]))
        """,
        (only, only),
    )
    return {"batches": sorted(row["batches"] or []), "n": int(row["n"] or 0)}


def uploads_unread(conn, answers: dict) -> list[str]:
    """Upload batches the drop has not read: brought since, or grown since it
    read them (a second device, a screen left mid-upload). Empty when all
    were read."""
    up, drop = _uploaded(conn), answers.get("drop") or {}
    if up["batches"] == sorted(drop.get("batches") or []) and up["n"] == drop.get("count", 0):
        return []
    return up["batches"]


def take_uploads(session) -> None:
    """What was uploaded and not yet read becomes part of the drop (code
    reads it into evidence; no model here): the upload is committed first,
    and this runs behind it, so nothing brought is lost to a screen that was
    left while a file was still on its way."""
    with db.tenant_conn(session) as conn:
        unread = uploads_unread(conn, _answers(conn)[0])
        if unread:
            answer_drop(conn, session, batches=unread)


def answer_key(
    conn,
    session,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    cli: str | None = None,
    skip: bool = False,
) -> None:
    """The model, from the start screen. ``cli`` = the operator's signed-in
    vendor CLI (the router has already checked ALLOW_PLAN_CLI + owner; no model
    = its strongest listed one); otherwise an endpoint + key. The same model
    saved again reads nothing again (``_read``)."""
    from .llm_cli import best_model  # noqa: PLC0415
    from .routers.settings import save_llm_settings  # noqa: PLC0415

    answers, done_at = _answers_locked(conn)
    if skip or not (base_url or api_key or model or cli):
        answers["key"] = {"skipped": True}
    elif cli:
        cfg = save_llm_settings(
            conn, {"provider": "cli", "cli": cli, "default_model": model or best_model(cli)}
        )
        answers["key"] = {"skipped": False, "cli": cfg["cli"], "model": cfg["default_model"]}
    else:
        cfg = save_llm_settings(
            conn,
            {"provider": "openai_compat", "base_url": base_url, "default_model": model},
            api_key if api_key else None,
        )
        # Never store the key in answers; only whether one is set.
        answers["key"] = {
            "skipped": False,
            "base_url": cfg["base_url"],
            "model": cfg["default_model"],
            "key_set": cfg["key_set"],
        }
    _read(conn, answers)
    _save(conn, answers, done_at)


# --- The guess: what you do, where to start ------------------------------------


READ_STALE_S = 600  # a read under way this long died with its request


def _basis(conn, answers: dict) -> str:
    """What a read reads: the evidence (each fact's id, file and detail), the
    wording the person chose, and the model that would word it. Two reads of
    the same basis would say the same: the second is never run."""
    import hashlib  # noqa: PLC0415
    import json  # noqa: PLC0415

    from . import intake_ai  # noqa: PLC0415
    from .llm import llm_config  # noqa: PLC0415

    r = answers.get("read") or {}
    cfg = llm_config(conn)
    model = [cfg["provider"], cfg["cli"], cfg["base_url"] if cfg["provider"] != "fake" else "",
             cfg["default_model"], (cfg["apps"].get(intake_ai.APP) or "").strip()]  # fmt: skip
    ev = [[e.get("id"), e.get("file"), e.get("detail")] for e in intake_ai.evidence_for(answers)]
    level = r.get("level") if r.get("level_set") else None
    raw = json.dumps({"ev": ev, "level": level, "model": model, "on": intake_ai.model_connected(conn)},
                     sort_keys=True, default=str)  # fmt: skip
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _read(conn, answers: dict, *, previous: list[dict] | None = None, force: bool = False) -> None:
    """Ask for a read of what was brought when there is something new to read:
    there is work, and its basis (``_basis``) is not the one last read or
    already wanted (``force``: read again anyway, after a failure). Without a
    model, or with nothing that could be read, the answer is known at once and
    nothing is called. Otherwise the read is only marked as wanted
    (``status: reading``, ``want``: its basis) and runs behind (``read_behind``)
    once this is committed. ``previous``: the recommendations before a
    correction. Something new to read brings Home's section back if it was
    put away (the person just brought more)."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from . import intake_ai  # noqa: PLC0415

    if not _brought_any(answers):
        return
    r = dict(answers.get("read") or {})
    basis = _basis(conn, answers)
    have = r.get("want") if _reading(r) else r.get("basis")
    if basis == have and not force:
        return
    if (answers.get("home") or {}).get("hidden"):
        answers["home"] = {k: v for k, v in answers["home"].items() if k != "hidden"}
    if not intake_ai.model_connected(conn) or not intake_ai.evidence_for(answers):
        for k in ("pick", "custom", "questions", "dropped", "previous", "since", "want"):
            r.pop(k, None)
        r.update(status="empty" if intake_ai.model_connected(conn) else "no_model",
                 who=None, wants=[], basis=basis)  # fmt: skip
        answers["read"] = r
        return
    r.update(status="reading", since=datetime.now(UTC).isoformat(), want=basis)
    if previous:
        r["previous"] = previous
    else:
        r.pop("previous", None)
    answers["read"] = r


def _reading(r: dict) -> bool:
    """A read is under way and not so old that its request must have died."""
    from datetime import UTC, datetime  # noqa: PLC0415

    if r.get("status") != "reading":
        return False
    try:
        since = datetime.fromisoformat(str(r.get("since")))
    except (TypeError, ValueError):
        return False
    return (datetime.now(UTC) - since).total_seconds() <= READ_STALE_S


# What a finished read writes back; what it clears (an earlier walk's pick and its questions).
READ_FIELDS = ("status", "level", "who", "wants", "dropped", "basis")
READ_CLEARS = ("pick", "custom", "questions", "previous", "since", "want")
READ_ROUNDS = 3  # reads in a row when more keeps arriving while one runs


def _read_now(conn, answers: dict, *, previous: list[dict] | None = None) -> None:
    """Word the guesses from the evidence (one model call; none without a
    model). A new reading clears an earlier pick and its questions. Plain
    data only; the compiler owns the facts."""
    from . import intake_ai  # noqa: PLC0415
    from .intake_ai import relevant  # noqa: PLC0415

    r = dict(answers.get("read") or {})
    for k in ("dropped", *READ_CLEARS):
        r.pop(k, None)
    r["basis"] = _basis(conn, answers)
    ev = intake_ai.evidence_for(answers)
    if not intake_ai.model_connected(conn):
        r.update(status="no_model", who=None, wants=[])
    elif not ev:
        r.update(status="empty", who=None, wants=[])
    else:
        level = r.get("level") if r.get("level_set") else None
        out = intake_ai.read(conn, ev, level=level, previous=previous, said=relevant.statements(answers))
        confirmed = (r.get("who") or {}).get("confirmed") and out["who"] == {
            k: (r.get("who") or {}).get(k) for k in ("claim", "cites")
        }
        who = {**out["who"], **({"confirmed": True} if confirmed else {})} if out["who"] else None
        by_id = {e["id"]: e for e in ev}
        who = _resting(who, by_id) if who else None
        wants = [_resting(w, by_id) for w in out["wants"]]
        r.update(status="ready" if who or wants else "empty", level=out["level"],
                 who=who, wants=wants, dropped=out["dropped"])  # fmt: skip
    answers["read"] = r


def _resting(guess: dict, by_id: dict[str, dict]) -> dict:
    """A guess with the pieces of work its cites rest on (``pieces``), found
    by code from the evidence it cites: what a press on it can leave out."""
    pieces = {p["id"]: p for c in guess.get("cites") or [] for p in (by_id.get(c) or {}).get("pieces") or []}
    return {**guess, "pieces": list(pieces.values())} if pieces else guess


def _relevant_only(r: dict, said: list[dict]) -> dict:
    """A read's guesses less those resting on a piece of work the person said
    is not relevant (a read under way when they said it): never shown,
    started or compiled from."""
    from .intake_ai import relevant  # noqa: PLC0415

    if not said:
        return r
    who = r.get("who")
    return {**r, "who": None if who and relevant.any_left_out(who.get("pieces"), said) else who,
            "wants": [w for w in r.get("wants") or [] if not relevant.any_left_out(w.get("pieces"), said)]}  # fmt: skip


def read_behind(session) -> None:
    """The read an answer asked for, after that answer was sent: one at a time
    per workspace (an advisory lock held while it reads; another process or
    thread that finds it held leaves it to the one reading). The model is
    called on the answers as they were when it began; only the read's own
    fields are written back, onto the answers as they are by then, so
    anything brought meanwhile stays, and asks for one more round."""
    for _ in range(READ_ROUNDS):
        with db.tenant_conn(session) as conn:
            held = db.query_one(
                conn, "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS ok",
                (f"onboarding-read:{conn.tenant_id}",),
            )  # fmt: skip
            if not held["ok"] or not _read_round(conn):
                return


def _read_round(conn) -> bool:
    """One read: the model called on the answers as they are now, read
    without holding the row (a model call's usage is written on its own
    connection, and other answers keep landing meanwhile); then the row held
    only to write the read's own fields back, the last thing this transaction
    does. True when more was brought while it read and another round is
    wanted."""
    snap, _ = _answers(conn)
    r = snap.get("read") or {}
    if r.get("status") != "reading":
        return False
    from .intake_ai import relevant  # noqa: PLC0415

    _read_now(conn, snap, previous=r.get("previous"))
    answers, done_at = _answers_locked(conn)
    # said not relevant while it read: what rests on it is not written back
    done = _relevant_only(snap["read"], relevant.statements(answers))
    cur = dict(answers.get("read") or {})
    more = cur.get("status") == "reading" and cur.get("want") not in (None, done["basis"])
    for k in READ_CLEARS:
        if not (more and k in ("since", "want", "previous")):
            cur.pop(k, None)
    cur.update({k: done[k] for k in READ_FIELDS if k in done})
    if more:
        cur["status"] = "reading"
    answers["read"] = cur
    _save(conn, answers, done_at)
    return more


def after_answer(session) -> None:
    """What an answer asked for, after it was committed: uploads not yet read
    taken in (``take_uploads``), the read, when one is wanted, then the
    compile — unless nothing it compiles from has changed since the last one
    (``_compile_basis``: the same answer again calls no model)."""
    take_uploads(session)
    read_behind(session)
    with db.tenant_conn(session) as conn:
        answers, done_at = _answers_locked(conn)
        basis = _compile_basis(answers)
        if (answers.get("read") or {}).get("status") == "reading" or answers.get("compiled") == basis:
            return
        answers["compiled"] = basis
        _save(conn, answers, done_at)
    with db.tenant_conn(session) as conn:
        priors.maybe_compile(conn, session, reason="onboarding")


def _compile_basis(answers: dict) -> str:
    """What the compiler turns into facts, from the answers: everything but
    the read's own bookkeeping and the compile's mark."""
    import hashlib  # noqa: PLC0415
    import json  # noqa: PLC0415

    r = answers.get("read") or {}
    keep = {k: v for k, v in answers.items() if k not in ("read", "compiled", "home")}
    keep["read"] = {k: r.get(k) for k in ("who", "words", "level", "level_set")}
    return hashlib.sha1(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]


_behind_lock = threading.Lock()
_behind_wanted: dict[Any, bool] = {}  # tenant → asked again while its run was going


def behind(session) -> None:
    """Start ``after_answer`` for this workspace on a thread of its own, off
    the request that asked; one per workspace in this process (asked again
    while it runs, it runs once more)."""
    with _behind_lock:
        if session.tenant_id in _behind_wanted:
            _behind_wanted[session.tenant_id] = True
            return
        _behind_wanted[session.tenant_id] = False
    threading.Thread(target=_run_behind, args=(session,), name="sn-read", daemon=True).start()


def _run_behind(session) -> None:
    while True:
        try:
            after_answer(session)
        except Exception:  # noqa: BLE001 — the read stays wanted; the next poll asks again
            log.exception("onboarding: reading behind failed")
        with _behind_lock:
            if not _behind_wanted.get(session.tenant_id):
                _behind_wanted.pop(session.tenant_id, None)
                return
            _behind_wanted[session.tenant_id] = False


def read_state(answers: dict) -> dict:
    """What Home (and the state) show of the read: ``{status, files, evidence,
    level, who, wants, dropped}``. ``status``: pending (nothing read yet) |
    reading (under way: ask again) | ready | empty (nothing passed the checks,
    or a read that died with its request) | no_model."""
    from . import intake_ai  # noqa: PLC0415
    from .intake_ai import evidence, relevant  # noqa: PLC0415

    said = relevant.statements(answers)
    r = _relevant_only(answers.get("read") or {}, said)
    status = r.get("status") or "pending"
    if status == "reading" and not _reading(r):
        status = "empty"
    drop = answers.get("drop") or {}
    return {
        "status": status,
        "files": list(drop.get("files") or []) + evidence.history_files(answers.get("history"), said),
        "evidence": intake_ai.evidence_for(answers),
        "level": r.get("level") or "plain",
        "who": r.get("who"),
        "wants": r.get("wants") or [],
        "dropped": r.get("dropped") or [],
    }


def answer_guess(
    conn,
    session,  # noqa: ARG001
    *,
    who: str | None = None,
    say: str | None = None,
    level: str | None = None,
    again: bool = False,
) -> None:
    """One move on what was read (the router allows exactly one). None of them
    calls a model here: a read they ask for runs behind.

    * ``who="yes"`` — the reading of what they do is right (still only derived);
    * ``say`` — their own words correct it: read again with them as evidence,
      and say which earlier places to start went and why;
    * ``level`` — plain or technical wording, read again;
    * ``again`` — read again (after a failure)."""
    answers, done_at = _answers_locked(conn)
    if not _brought_any(answers):
        raise ValueError("nothing brought to read yet")
    r = dict(answers.get("read") or {})
    answers["read"] = r
    if who is not None:
        if who != "yes" or not r.get("who"):
            raise ValueError("nothing to confirm")
        r["who"] = {**r["who"], "confirmed": True}
    elif say is not None:
        words = " ".join(say.split())[:WORDS_CHARS]
        if not words:
            raise ValueError("say what you do")
        r["words"] = words
        before = list(r.get("wants") or [])
        _read(conn, answers, previous=before or None)
    elif level is not None:
        r.update(level=level, level_set=True)
        _read(conn, answers)
    elif again:
        _read(conn, answers, force=True)
    _save(conn, answers, done_at)


MAX_FILES_PER_CITE = 6


def cited_files(conn, answers: dict, cited: dict[str, dict]) -> dict[str, dict]:
    """evidence id → ``{file, artifacts}``: the uploaded files of the drop
    each cited fact was found in (a file, or every file of a folder, readable
    ones first). Matched by the path evidence reading gave them — with the
    drop's shared top folder taken off, as evidence does, or as uploaded.
    Earlier assistant use, their own words and server folders have no file
    here: ``artifacts`` is empty for them."""
    from .intake_ai import evidence  # noqa: PLC0415

    batches = (answers.get("drop") or {}).get("batches") or []
    rows = db.query(
        conn,
        """
        SELECT id, meta FROM artifacts
        WHERE kind = 'file' AND meta->>'source' = 'intake' AND meta->>'batch' = ANY(%s)
        ORDER BY created_at, id LIMIT %s
        """,
        (batches, MAX_PROFILE_FILES),
    ) if batches else []  # fmt: skip
    raw = [str((r["meta"] or {}).get("relative_path") or "") for r in rows]
    _, stripped = evidence.strip_root(raw) if raw else ("", [])
    out: dict[str, dict] = {}
    for eid, e in cited.items():
        f = str(e.get("file") or "")
        hits = []
        for r, rel, short in zip(rows, raw, stripped, strict=True):
            names = (rel, short)
            if (f.endswith("/") and any(n.startswith(f) for n in names)) or f in names:
                hits.append((not evidence.readable(rel), str(r["id"])))
        out[eid] = {"file": f, "artifacts": [a for _, a in sorted(hits, key=lambda h: h[0])]
                    [:MAX_FILES_PER_CITE]}  # fmt: skip
    return out


def answer_people(conn, session, *, people: list[dict]) -> None:
    added = add_people(conn, session, people)
    answers, done_at = _answers_locked(conn)
    answers["people"] = [*(answers.get("people") or []), *added]
    _save(conn, answers, done_at)


def add_people(conn, session, people: list[dict]) -> list[dict]:
    """Add people by name (case-insensitive dedupe) through the audited tool."""
    from . import tools  # noqa: PLC0415
    from .tools import people as _people  # noqa: F401, PLC0415 — registers people.add

    existing = {
        r["name"].strip().lower() for r in db.query(conn, "SELECT name FROM people") if r["name"]
    }
    added = []
    for p in people:
        name = (p.get("name") or "").strip()
        title = (p.get("title") or "").strip() or None
        if not name or name.lower() in existing:
            continue
        tools.call("people.add", {"name": name, "title": title}, conn=conn, session=session)
        existing.add(name.lower())
        added.append({"name": name, "title": title})
    return added


def enter(conn) -> None:
    """Go through to the workspace. It depends on nothing but being signed
    in, and creates, starts or accepts nothing: from here Home offers what was
    read (``answers.home``; ``brought``). What was brought and never read is
    asked for now (``_read``; the router runs it behind). A workspace caught
    mid-way in the earlier walk is carried over (``_withdraw_unstarted``)."""
    answers, done_at = _answers_locked(conn)
    if done_at is None:
        _withdraw_unstarted(conn, answers)
    answers.setdefault("home", {})
    r = answers.get("read") or {}
    if r.get("status") in ("ready", "empty", "no_model") and not r.get("basis"):
        # a read the earlier walk finished: kept as read (not paid for twice)
        answers["read"] = {**r, "basis": _basis(conn, answers)}
    _read(conn, answers)
    row = db.query_one(
        conn,
        "UPDATE tenants SET onboarded_at = coalesce(onboarded_at, now()) WHERE id = %s"
        " RETURNING onboarded_at",
        (conn.tenant_id,),
    )
    _save(conn, answers, row["onboarded_at"])


def _withdraw_unstarted(conn, answers: dict) -> None:
    """The earlier walk made a first project at its plan step from whatever
    was picked or typed in its box, before the person pressed Start (and so
    before anything of it was decided), and parked the places to start not
    picked under Later. Carried over, while nothing of that project has run:
    its plan is superseded and the empty project archived, never deleted;
    the parked places to start are superseded too, as Home offers them again
    (``brought``). What was brought stays, and so does a read already paid
    for. A project that has any task is the person's and stays as it is."""
    meant = answers.get("intention") or {}
    pid, proj = meant.get("proposal_id"), meant.get("project_id")
    answers["read"] = {k: v for k, v in (answers.get("read") or {}).items()
                       if k not in ("pick", "custom", "questions")}  # fmt: skip
    if not pid or not proj:
        return
    if db.query_one(conn, "SELECT 1 FROM tasks WHERE project_id = %s LIMIT 1", (proj,)):
        return  # something of it exists: it stays the person's
    db.execute(conn, "UPDATE proposals SET status = 'superseded', decided_at = now()"
                     " WHERE id = %s AND status = 'pending'", (pid,))  # fmt: skip
    db.execute(conn, "UPDATE projects SET status = 'archived' WHERE id = %s AND NOT is_inbox", (proj,))
    later = [str(t)[:300] for t in meant.get("later") or []]
    if later:
        db.execute(
            conn,
            "UPDATE proposals SET status = 'superseded', decided_at = now()"
            " WHERE status = 'pending' AND kind = 'scope' AND source_app = 'intake_ai'"
            " AND title = ANY(%s)",
            (later,),
        )
    answers.pop("intention", None)
    answers["withdrawn"] = {"project_id": proj, "proposal_id": pid}


# --- Home: what was brought, read --------------------------------------------------


def _title_key(title: object) -> str:
    return " ".join(str(title or "").split()).lower()


def read_wanted(conn) -> bool:
    """Something waits to be read with nobody on it, perhaps (its runner may
    have died with a restart): a read marked as wanted, or uploads the drop
    has not read."""
    answers, _ = _answers(conn)
    return (answers.get("read") or {}).get("status") == "reading" or bool(uploads_unread(conn, answers))


def brought(conn) -> dict:
    """What Home shows of what was brought: ``{show, status, who, wants,
    files, evidence, dropped, can_read, sources, left_out, pieces}``.
    ``show``: through the start screen and not put away. ``wants``: the
    places to start, less those started or set aside, or resting on a piece
    of work the person said is not relevant; ``who`` and each want carry the
    pieces they rest on (``pieces: [{id, name}]``). ``can_read``: a model is
    connected and there is something new to read (Read asks for it).
    ``sources``, ``left_out``, ``pieces``: what was brought, piece by piece
    (``brought_pieces``)."""
    from . import intake_ai  # noqa: PLC0415

    answers, done_at = _answers(conn)
    home = answers.get("home")
    rs = read_state(answers)
    taken = {_title_key(s.get("title")) for s in (home or {}).get("started") or []}
    taken |= {_title_key(t) for t in (home or {}).get("aside") or []}
    r = answers.get("read") or {}
    can_read = (rs["status"] != "reading" and _brought_any(answers)
                and intake_ai.model_connected(conn) and r.get("basis") != _basis(conn, answers))  # fmt: skip
    return {
        "show": home is not None and not home.get("hidden") and done_at is not None,
        "status": rs["status"], "who": _named(rs["who"]) if rs["who"] else None,
        "wants": [_named(w) for w in rs["wants"] if _title_key(w["title"]) not in taken],
        "files": rs["files"], "evidence": rs["evidence"], "dropped": rs["dropped"],
        "can_read": can_read, **brought_pieces(conn, answers),
    }


def _named(guess: dict) -> dict:
    """A guess as a screen shows it: its pieces by id and name only."""
    from .intake_ai import relevant  # noqa: PLC0415

    return {**guess, "pieces": [relevant.brief(p) for p in guess.get("pieces") or []]}


# --- Not relevant: a piece of what was brought, left out by the person ------------
#
# A project of agent sessions, a folder or repository brought, a topic of a chat
# export (``intake_ai.relevant``). The person's word is kept on the answers as
# ``not_relevant`` (who said it, when): their own answer, like their words and
# what they set aside; never a prior (nothing derived it, so nothing for the
# confirm door to confirm) and never a policy rule (it says what is read, not how
# work is done, and no model is told it). Code leaves what it names out of all
# that is read and compiled from what was brought, then and whenever more comes.


def _drop_pieces(conn, drop: dict) -> list[dict]:
    """The folders and repositories of the drop as pieces of work, each with
    how many files it brought (``files``): the folders uploads came in (a
    loose file is no piece), the repositories added, the folders on the
    server. Read from what is stored; nothing is opened."""
    from pathlib import Path  # noqa: PLC0415

    from .intake_ai import relevant  # noqa: PLC0415

    found: list[tuple[dict, int]] = []
    if drop.get("batches"):
        for r in db.query(
            conn,
            """
            SELECT split_part(meta->>'relative_path', '/', 1) AS top, count(*) AS n FROM artifacts
            WHERE kind = 'file' AND meta->>'source' = 'intake' AND meta->>'batch' = ANY(%s)
              AND strpos(meta->>'relative_path', '/') > 0
            GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 200
            """,
            (list(drop["batches"]),),
        ):
            if p := relevant.work(r["top"]):
                found.append((p, int(r["n"])))
    if drop.get("sources"):
        for r in db.query(
            conn,
            "SELECT name, address, files FROM folder_links WHERE id = ANY(%s::uuid[]) AND kind = 'git'"
            " AND unlinked_at IS NULL ORDER BY created_at",
            (list(drop["sources"]),),
        ):
            if p := repo_piece(r["name"], r["address"]):
                found.append((p, int(r["files"] or 0)))
    for f in drop.get("folders") or []:
        if p := relevant.work(Path(f).name):
            found.append((p, 0))
    out: list[dict] = []
    for p, n in found:
        twin = next((x for x in out if relevant.same(x, p)), None)
        if twin is None:
            out.append({**p, "files": n})
        else:
            twin["files"] += n
    return out


def _session_pieces(prof: dict) -> list[dict] | None:
    """One computer's agent sessions by project, or None for a summary made
    before projects were kept."""
    from .intake_ai import history  # noqa: PLC0415

    if not isinstance(prof.get("projects"), list):
        return None
    return [{**(history.piece_of(p) or {"id": None, "name": p.get("name") or ""}),
             "key": str(p.get("id") or ""), "count": int(p.get("sessions") or 0),
             "from": p.get("from") or None, "to": p.get("to") or None}
            for p in prof["projects"] if isinstance(p, dict)]  # fmt: skip


def machine_of_key(conn, key: str) -> str | None:
    """The name of a computer whose agent sessions are already here, by its key."""
    prof = _kept_history(_answers(conn)[0]).get(key)
    return str(prof.get("machine") or "") or None if isinstance(prof, dict) and key.startswith("agent_sessions:") else None


def sessions_by_computer(conn) -> list[dict]:
    """The agent sessions brought, by computer and then project, as Files
    shows them: ``[{key, name, count, stored, projects: [{key, id, name,
    count, stored, from, to, off}]}]``. ``count`` is what the computer's
    summary counts; ``stored`` how many can be read here (sessions read before
    they were kept on their own count but cannot be opened until brought in
    again)."""
    return [{k: v for k, v in s.items() if k not in ("kind", "unit", "grouped", "pieces")}
            | {"projects": s.get("pieces") or [], "grouped": s.get("grouped", True)}
            for s in brought_pieces(conn, _answers(conn)[0])["sources"] if s["kind"] == "sessions"]  # fmt: skip


def _all_pieces(conn, answers: dict) -> list[tuple[dict, dict]]:
    """Every piece of what was brought, ``(source, piece)``."""
    from .intake_ai import relevant  # noqa: PLC0415

    out: list[tuple[dict, dict]] = []
    for p in _drop_pieces(conn, answers.get("drop") or {}):
        out.append(({"key": "drop"}, p))
    for key, prof in _kept_history(answers).items():
        src = {"key": key}
        if str(prof.get("source") or key.split(":", 1)[0]) == "chat_export":
            out += [(src, {**relevant.topic(t["phrase"]), "count": int(t.get("count") or 0)})
                    for t in prof.get("topics") or [] if t.get("phrase")]  # fmt: skip
        else:
            out += [(src, p) for p in _session_pieces(prof) or [] if p.get("id")]
    return out


def brought_pieces(conn, answers: dict) -> dict:
    """What was brought, piece by piece, for the person to say what is not
    relevant: ``sources`` — each folder or repository brought (``{key, kind:
    folder|repo, name, count, unit, piece: {id, name}, off}``), each
    computer's agent sessions and the chat export (``{key, kind:
    sessions|chat, name, count, unit, grouped, pieces: [{id, name, count,
    unit, from?, to?, off}]}``; ``grouped`` is false for sessions read before
    projects were kept: they show no projects until brought in again);
    ``left_out`` — what the person said is not relevant that nothing brought
    now is (``{id, name}``: to take back); ``pieces`` — how many pieces of
    work there are to tell apart (a press on a guess is shown from two)."""
    from . import agent_sessions  # noqa: PLC0415
    from .intake_ai import evidence, relevant  # noqa: PLC0415

    said = relevant.statements(answers)
    kept_n = agent_sessions.stored(conn)
    sources: list[dict] = []
    every: list[dict] = []
    for p in _drop_pieces(conn, answers.get("drop") or {}):
        every.append(p)
        sources.append({"key": f"drop:{p['id']}", "kind": "repo" if p.get("repo") else "folder",
                        "name": p["name"], "count": p["files"], "unit": "file",
                        "piece": relevant.brief(p), "off": relevant.left_out(p, said)})  # fmt: skip
    for key, prof in _kept_history(answers).items():
        name = evidence.source_name(key, prof)
        if str(prof.get("source") or key.split(":", 1)[0]) == "chat_export":
            topics = [{**relevant.topic(t["phrase"]), "count": int(t.get("count") or 0)}
                      for t in prof.get("topics") or [] if t.get("phrase")]  # fmt: skip
            every += topics
            sources.append({"key": key, "kind": "chat", "name": name, "count": int(prof.get("conversations") or 0),
                            "unit": "conversation", "grouped": True,
                            "pieces": [{**relevant.brief(t), "count": t["count"], "unit": "request",
                                        "off": relevant.left_out(t, said)} for t in topics]})  # fmt: skip
            continue
        projects = _session_pieces(prof)
        every += [p for p in projects or [] if p.get("id")]
        here = kept_n.get(key, {})
        sources.append({"key": key, "kind": "sessions", "name": name, "count": int(prof.get("conversations") or 0),
                        "unit": "session", "grouped": projects is not None, "stored": sum(here.values()),
                        "pieces": [{"id": p.get("id"), "key": p["key"], "name": p["name"], "count": p["count"],
                                    "unit": "session", "from": p["from"], "to": p["to"],
                                    "stored": here.get(p["key"], 0),
                                    "off": bool(p.get("id")) and relevant.left_out(p, said)}
                                   for p in projects or []]})  # fmt: skip
    distinct: list[dict] = []
    for p in every:
        if p.get("kind") == "work" and not any(relevant.same(p, q) for q in distinct):
            distinct.append(p)
    return {"sources": sources,
            "left_out": [relevant.brief(s) for s in said if not any(relevant.same(s, p) for p in every)],
            "pieces": len(distinct) + sum(1 for p in every if p.get("kind") == "topic")}  # fmt: skip


def _find_piece(conn, answers: dict, piece_id: str) -> dict | None:
    """A piece of what was brought (or one said not relevant) by its id."""
    from .intake_ai import relevant  # noqa: PLC0415

    for _, p in _all_pieces(conn, answers):
        if p.get("id") == piece_id:
            return {k: v for k, v in p.items() if k not in ("count", "files", "from", "to", "key")}
    return next((s for s in relevant.statements(answers) if s["id"] == piece_id), None)


def _drop_touched(conn, drop: dict, before: list[dict], after: list[dict]) -> bool:
    """Whether what the drop counts changes between two sets of statements."""
    from .intake_ai import relevant  # noqa: PLC0415

    return any(relevant.left_out(p, before) != relevant.left_out(p, after)
               for p in _drop_pieces(conn, drop))  # fmt: skip


def set_relevant(conn, session, piece_id: str, *, relevant_: bool) -> None:
    """The person says a piece of what they brought is not relevant
    (``relevant_=False``), or takes it back. Kept as theirs (who, when) on the
    answers; what the drop counts is read again by code before the row is
    held (as a drop is); the read it asks for runs behind, after this commits
    (``_read``): no model is called here. Nothing is deleted, and places to
    start already started stay as they are."""
    from .intake_ai import relevant  # noqa: PLC0415

    seen, _ = _answers(conn)
    piece = _find_piece(conn, seen, piece_id)
    if piece is None:
        raise ValueError("unknown piece of work")
    before = relevant.statements(seen)
    said = relevant.say(before, piece, relevant=relevant_, by=session.user_id)
    drop = seen.get("drop") or {}
    rebuilt = _drop_with(conn, drop, NOTHING_NEW, said) if drop and _drop_touched(conn, drop, before, said) else None
    answers, done_at = _answers_locked(conn)
    now = relevant.say(relevant.statements(answers), piece, relevant=relevant_, by=session.user_id)
    drop_now = answers.get("drop") or {}
    if drop_now != drop or _ids(answers) != _ids(seen):  # brought or said meanwhile, elsewhere
        touched = drop_now and _drop_touched(conn, drop_now, relevant.statements(answers), now)
        rebuilt = _drop_with(conn, drop_now, NOTHING_NEW, now) if touched else None
    answers[relevant.KEY] = now
    if rebuilt is not None:
        answers["drop"] = rebuilt
    _read(conn, answers)
    _save(conn, answers, done_at)


def read_again(conn) -> None:
    """Read asked for on Home: what was brought is read when there is
    something new to read (a model connected since, more brought)."""
    answers, done_at = _answers_locked(conn)
    _read(conn, answers)
    _save(conn, answers, done_at)


def home_move(conn, *, hide: bool = False, aside: str | None = None) -> None:
    """Put the whole of it away (``hide``), or set one place to start aside
    (``aside``: its id). Nothing is deleted: a guess set aside is only not
    offered again."""
    answers, done_at = _answers_locked(conn)
    home = dict(answers.get("home") or {})
    if hide:
        home["hidden"] = True
    if aside is not None:
        w = next((w for w in (answers.get("read") or {}).get("wants") or [] if w["id"] == aside), None)
        if w is None:
            raise ValueError("unknown place to start")
        home["aside"] = [*(home.get("aside") or []), w["title"]]
    answers["home"] = home
    _save(conn, answers, done_at)


def start_want(conn, session, want_id: str) -> dict:
    """A place to start, taken up on Home: it becomes a project and the
    planner proposes its plan from the evidence the guess cites (a proposal
    on Home: nothing runs until it is accepted, and it can be dismissed).
    Once per place. Returns the proposal."""
    from . import intake_ai  # noqa: PLC0415

    answers, _ = _answers(conn)
    from .intake_ai import relevant  # noqa: PLC0415

    w = next((w for w in (answers.get("read") or {}).get("wants") or [] if w["id"] == want_id), None)
    if w is None or relevant.any_left_out(w.get("pieces"), relevant.statements(answers)):
        raise ValueError("unknown place to start")
    home = answers.get("home") or {}
    if _title_key(w["title"]) in {_title_key(s.get("title")) for s in home.get("started") or []}:
        raise ValueError("already started")
    ev = {e["id"]: e for e in intake_ai.evidence_for(answers)}
    cited = {c: ev[c] for c in w.get("cites") or [] if c in ev}
    context = [f"{c} {e['file']}: {e['detail']}" for c, e in cited.items()]
    project, proposal = _plan_for(conn, session, w["title"], context=context,
                                  files=cited_files(conn, answers, cited))  # fmt: skip
    answers, done_at = _answers_locked(conn)
    home = dict(answers.get("home") or {})
    home["started"] = [*(home.get("started") or []), {
        "title": w["title"], "project_id": str(project["id"]), "proposal_id": str(proposal["id"])}]
    answers["home"] = home
    _save(conn, answers, done_at)
    return proposal


def source_landed(tenant_id, link_id) -> None:
    """A repository brought here (on the start screen or later, from any
    device) came in or changed: what it holds joins the evidence and is read
    with the rest, here (this runs behind the pull). Nothing new in it reads
    nothing (``_basis``)."""
    from .session import Session  # noqa: PLC0415

    session = Session.system(tenant_id)
    with db.tenant_conn(session) as conn:
        if not db.query_one(conn, "SELECT 1 FROM folder_links WHERE id = %s AND kind = 'git'"
                                  " AND unlinked_at IS NULL", (str(link_id),)):  # fmt: skip
            return
        answer_drop(conn, session, sources=[str(link_id)])
    after_answer(session)


# --- Earlier assistant use: one more optional source ---------------------------


def history_home():
    """Where agent sessions are looked for: this machine's home folder."""
    from pathlib import Path  # noqa: PLC0415

    return Path.home()


SYSTEM_KINDS = {"darwin": "Mac", "win32": "Windows PC", "linux": "Linux computer"}


def this_machine() -> str:
    """The name of the computer the app runs on, for its own agent sessions:
    its host name (without a network suffix), else what its home folder and
    system say ("ines's Mac"). Nothing is read from the home folder."""
    import socket  # noqa: PLC0415
    import sys  # noqa: PLC0415

    from .intake_ai import history  # noqa: PLC0415

    try:
        name = socket.gethostname().split(".")[0].strip()
    except OSError:
        name = ""
    if name and name.lower() != "localhost":
        return name[:60]
    return history.machine_label(history_home().name, SYSTEM_KINDS.get(sys.platform, ""))


def _kept_history(answers: dict) -> dict:
    """The stored summaries, by source and computer. One read before computers
    had names (``agent_sessions``) was this machine's: it is kept as this
    machine's, unless this machine has been read since."""
    from .intake_ai import history  # noqa: PLC0415

    kept = {k: v for k, v in (answers.get("history") or {}).items() if isinstance(v, dict)}
    legacy = kept.pop("agent_sessions", None)
    if legacy is not None and not legacy.get("machine"):
        prof = {**legacy, "machine": this_machine()}
        kept.setdefault(history.key_of(prof), prof)
    elif legacy is not None:
        kept["agent_sessions"] = legacy
    return kept


def _machine_for(found: list[dict], kind: str, here: bool, named: str = "") -> str:
    """The computer sessions a browser sent came from: this one (``here``: its
    own person, on it, and the sessions were made in its home folder: the same
    row as Read), else the name the desktop app gave that computer (``named``),
    else the plainest true name they and the browser give."""
    from .intake_ai import history  # noqa: PLC0415

    if here:
        home = str(history_home()).rstrip("/\\")
        if any(c.get("cwd") == home or str(c.get("cwd") or "").startswith((f"{home}/", f"{home}\\"))
               for c in found):  # fmt: skip
            return this_machine()
    if named:
        return named
    return history.machine_of(found, kind)


def _session_batch(
    conn, uploaded: list[bytes], *, machine: str = "", kind: str = "", here: bool = False,
    named: str = "", none: str = "no agent sessions that can be read in that folder",
) -> tuple[str, dict]:  # fmt: skip
    """Agent session files (each one's opening part, from a browser on any
    computer or this machine's own) kept as one computer's, each session on its
    own (``agent_sessions.keep``): ``(that computer's key, what came in:
    {new, grown, again, keys})``."""
    from . import agent_sessions  # noqa: PLC0415
    from .intake_ai import history  # noqa: PLC0415

    read = [r for r in (history.read_turns(b) for b in uploaded[: history.MAX_FILES]) if r is not None]
    if not read:
        raise history.Unrecognised(none)
    machine = machine or _machine_for([r["record"] for r in read], kind, here, named)
    key = history.key_of({"source": "agent_sessions", "machine": machine})
    return key, agent_sessions.keep(conn, read, key=key, machine=machine)


def _summary_of(conn, key: str, before: dict | None = None) -> dict | None:
    """A computer's summary, made from every session of it kept here (so a
    second batch adds to the first), each session placed under the project
    the summary groups it in. None when none is kept as that computer's.
    ``before``: its summary until now; projects it counted from before
    sessions were kept one by one, that no kept session covers, stay in it
    (``_with_earlier``): bringing part of a computer again never shrinks it."""
    from . import agent_sessions  # noqa: PLC0415
    from .intake_ai import history  # noqa: PLC0415

    rows = agent_sessions.records(conn, key)
    if not rows:
        return None
    machine = db.query_one(conn, "SELECT machine FROM agent_sessions WHERE machine_key = %s"
                                 " ORDER BY created_at DESC LIMIT 1", (key,))["machine"]  # fmt: skip
    recs = [rec for _, rec in rows]
    prof = history.summarise(recs, "agent_sessions", machine=machine)
    _, ref = history.group(recs, [])
    by: dict[str, list[str]] = {}
    for (sid, _), rec in zip(rows, recs, strict=True):
        by.setdefault(ref[id(rec)], []).append(sid)
    agent_sessions.place(conn, by, {p["id"]: p.get("name") or "" for p in prof.get("projects") or []})
    return _with_earlier({**prof, "kept": True}, before)


def _with_earlier(prof: dict, before: dict | None) -> dict:
    """A summary made from kept sessions, with the projects an earlier summary
    of the same computer counted (one made before sessions were kept, or what
    such a one left: ``earlier``) that no kept session covers: their sessions,
    dates, topics and openers still count; they cannot be opened until
    brought in again."""
    from .intake_ai import history  # noqa: PLC0415

    if not before:
        return prof
    old = before.get("earlier") if before.get("kept") else before.get("projects")
    projects = [dict(p) for p in prof.get("projects") or []]
    name = lambda p: str(p.get("norm") or p.get("name") or "").casefold()  # noqa: E731
    by_id, by_name = {p["id"]: p for p in projects}, {name(p): p for p in projects}
    earlier, added, more = [], [], 0
    for e in old or []:
        if not isinstance(e, dict) or not str(e.get("id") or "").startswith(("r:", "n:")):
            continue
        twin = by_id.get(e["id"]) or by_name.get(name(e))
        n = int(e.get("sessions") or 0)
        if twin is None:  # a project no kept session covers: it still counts
            added.append(e)
            earlier.append(e)
            more += n
        elif n > int(twin.get("sessions") or 0):  # more of it counted before than is kept yet
            more += n - int(twin.get("sessions") or 0)
            twin["sessions"] = n
            spans = sorted(d for d in (twin.get("from"), twin.get("to"), e.get("from"), e.get("to")) if d)
            twin["from"], twin["to"] = (spans[0], spans[-1]) if spans else ("", "")
            earlier.append(e)
    if not earlier:
        return prof
    topics = {t["phrase"]: int(t["count"]) for t in prof.get("topics") or []}
    for p in added:
        for phrase, n in (p.get("topics") or {}).items():
            topics[phrase] = topics.get(phrase, 0) + int(n or 0)
    days = sorted(d for d in [prof.get("from"), prof.get("to"), *(x for p in earlier for x in (p.get("from"), p.get("to")))] if d)
    openers = [(o, p["id"]) for p in added for o in p.get("openers") or []]
    openers += list(zip(prof.get("openers") or [], prof.get("openers_from") or [], strict=False))
    openers = openers[-history.KEEP_OPENERS:]
    return {
        **prof, "earlier": earlier, "projects": [*projects, *added],
        "conversations": int(prof.get("conversations") or 0) + more,
        "from": days[0] if days else "", "to": days[-1] if days else "",
        "topics": sorted(({"phrase": k, "count": n} for k, n in topics.items() if n >= history.TOPIC_MIN),
                         key=lambda t: -t["count"])[: history.KEEP_TOPICS],
        "openers": [o for o, _ in openers], "openers_from": [r for _, r in openers],
    }  # fmt: skip


def _own_sessions() -> list[bytes]:
    """This machine's own agent session files, each one's opening part."""
    from .intake_ai import history  # noqa: PLC0415

    out = []
    for f in history.session_files(history_home()):
        try:
            with f.open("rb") as fh:
                out.append(fh.read(history.HEAD_BYTES))
        except OSError:
            continue
    return out


def summary_destination(conn) -> dict:
    """Where a summary of imported requests can go, from the connected model:
    ``{where: unset|built_in|local|hosted|client, host, line}``. ``line`` is the
    consent sentence shown before anything is read."""
    import ipaddress  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    from .llm import llm_config, parse_endpoint_route, parse_route  # noqa: PLC0415

    answers, _ = _answers(conn)
    cfg = llm_config(conn)
    route = (cfg["apps"].get("intake_ai") or "").strip()
    own = parse_endpoint_route(route)
    if parse_route(route) is not None or (not route and cfg["provider"] == "cli"):
        return {"where": "client", "host": "", "line": "A short summary goes to its provider."}
    url = own[1] if own else (cfg["base_url"] if cfg["provider"] != "fake" else "")
    host = urlsplit(url).hostname or ""
    if not host:
        if "key" not in answers:
            return {"where": "unset", "host": "", "line": (
                "A short summary goes to the model you connect next.")}  # fmt: skip
        return {"where": "built_in", "host": "", "line": "Nothing leaves this machine."}
    try:
        ip = ipaddress.ip_address(host)
        local = ip.is_loopback or ip.is_private
    except ValueError:
        local = host == "localhost" or host.endswith((".localhost", ".local"))
    if local:
        return {"where": "local", "host": host, "line": (
            f"A short summary goes to the model at {host}, on your own network.")}  # fmt: skip
    return {"where": "hosted", "host": host, "line": (
        f"A short summary is sent to {host}, outside this machine.")}  # fmt: skip


def _read_entry(key: str, prof: dict) -> dict:
    from .intake_ai import evidence  # noqa: PLC0415

    return {"conversations": prof.get("conversations", 0), "from": prof.get("from"),
            "to": prof.get("to"), "source": str(prof.get("source") or key.split(":", 1)[0]),
            "name": evidence.source_name(key, prof)}  # fmt: skip


def history_state(conn, *, local: bool) -> dict:
    """What the drop step shows about earlier assistant use: ``read``, each
    summary by its key (one per source, and one per computer for agent
    sessions: ``{conversations, from, to, source, name}``), and ``sessions``,
    this machine's own (``{count, key, name}``) — only when the caller is this
    machine's own person, so session files may be COUNTED (names only;
    nothing is opened)."""
    from .intake_ai import evidence, history  # noqa: PLC0415

    answers, _ = _answers(conn)
    read = {k: _read_entry(k, v) for k, v in _kept_history(answers).items()}
    here = None
    if local:
        prof = {"source": "agent_sessions", "machine": this_machine()}
        here = {"count": history.look(history_home()), "key": history.key_of(prof),
                "name": evidence.source_name("agent_sessions", prof)}  # fmt: skip
    return {"sessions": here, "read": read, **_consent(conn)}


def history_entry(conn, key: str) -> dict:
    """One summary as Files shows it: ``{read: {conversations, from, to,
    source, name} | None, consent, where}``."""
    answers, _ = _answers(conn)
    prof = _kept_history(answers).get(key)
    return {"read": _read_entry(key, prof) if prof else None, **_consent(conn)}


def _consent(conn) -> dict:
    """``consent``: the line said before anything is read; ``where``: where a
    summary goes (``unset`` · ``built_in`` · ``local`` · ``hosted`` · ``client``),
    so a dropped export is read at once only when nothing leaves now."""
    d = summary_destination(conn)
    return {"consent": d["line"], "where": d["where"]}


def _with_history(
    conn,
    answers: dict,
    *,
    sessions: bool = False,
    export: bytes | None = None,
    uploaded: list[bytes] | None = None,
    kind: str = "",
    here: bool = False,
    named: str = "",
) -> tuple[dict, str, dict | None]:
    """The stored summaries with what was just read merged in, the key of the
    last one read, and what came in of agent sessions (``{new, grown, again}``;
    None for a chat export). A chat export replaces its own summary; agent
    sessions are kept one by one (``_session_batch``), and each computer they
    are under gets its summary made again from all of its sessions."""
    from .intake_ai import history  # noqa: PLC0415

    kept, key, added = _kept_history(answers), "", None
    if export is not None:
        prof = history.summarise(history.read_export(export), "chat_export")
        kept, key = history.merge(kept, prof), history.key_of(prof)
    batches: list[tuple[list[bytes], dict]] = []
    if sessions:
        batches.append((_own_sessions(), {"machine": this_machine(),
                                          "none": "no agent sessions that can be read on this machine"}))  # fmt: skip
    if uploaded is not None:
        batches.append((uploaded, {"kind": kind, "here": here, "named": named}))
    for data, who in batches:
        key, got = _session_batch(conn, data, **who)
        for k in got["keys"]:
            prof = _summary_of(conn, k, kept.get(k))
            if prof is not None:
                kept = history.merge(kept, prof)
        if key not in got["keys"] and got["keys"]:
            key = got["keys"][0]  # all of them came from another computer first: shown there
        added = {k: got[k] for k in ("new", "grown", "again")}
    return kept, key, added


def read_history(conn, session, **what) -> tuple[str, dict | None]:
    """Read agent sessions on this machine (``sessions``: the caller has
    checked that the person is on it), agent session files a browser sent
    from any computer (``uploaded``, with the ``kind`` of computer it says it
    is and whether it is ``here``) and/or a chat export's bytes (``export``);
    keep the summary (``intake_ai.history.summarise``) on the onboarding
    answer, and ask for a read of it (the read and the compile run behind,
    ``after_answer``: never here, with the row held). A chat export's bytes
    are never stored; each agent session is kept to be read again
    (``agent_sessions``). Returns the key of the summary read and what came in
    of agent sessions (``{new, grown, again}``). The same on the start screen
    and from Files afterwards."""
    answers, done_at = _answers_locked(conn)
    answers["history"], key, added = _with_history(conn, answers, **what)
    _read(conn, answers)
    _save(conn, answers, done_at)
    return key, added


def chat_export_state(conn) -> dict:
    """What Files shows about a chat export: ``{read: {conversations, from,
    to} | None, consent}`` (``consent``: where a summary goes, said before
    anything is read)."""
    answers, _ = _answers(conn)
    prof = (answers.get("history") or {}).get("chat_export")
    read = ({"conversations": prof.get("conversations", 0), "from": prof.get("from"),
             "to": prof.get("to")} if isinstance(prof, dict) else None)  # fmt: skip
    return {"read": read, **_consent(conn)}


def add_chat_export(conn, session, data: bytes) -> str:
    """A chat export added after setup (from Files): the same reader and the
    same summary as on the setup screen, kept in the same place (only the
    summary: no reply, no transcript; the bytes are dropped). It is read with
    the rest behind, and what it yields lands on Home. Returns its key."""
    return read_history(conn, session, export=data)[0]


def add_agent_sessions(
    conn, session, uploaded: list[bytes], *, kind: str = "", here: bool = False, named: str = ""
) -> tuple[str, dict | None]:
    """Agent session files a browser sent from Home or Files (any computer):
    each session kept to be read, and that computer's summary made again from
    all of its sessions. Returns the summary's key and what came in."""
    return read_history(conn, session, uploaded=uploaded, kind=kind, here=here, named=named)


# --- A place to start, taken up: a project and its proposed plan ------------------

INTENTION_CHARS = 2000


def project_name(intention: str) -> str:
    """A project name from the person's own words: the first sentence, clipped."""
    import re  # noqa: PLC0415

    first = re.split(r"(?<=[.!?])\s|\n", intention.strip(), maxsplit=1)[0].strip(" .!?")
    words = first.split()
    name = " ".join(words[:8]) + ("…" if len(words) > 8 else "")
    return (name[:1].upper() + name[1:])[:120] or "First project"


def _plan_for(conn, session, intention: str, *, context: list[str] | None = None,
              files: dict[str, dict] | None = None) -> tuple[dict, dict]:
    """A project named from the person's words, and the planner's proposal
    for it (``propose_plan_or_blocker``: a plan, or a blocker that says why
    not). Nothing runs."""
    from .engine import projects as projects_mod  # noqa: PLC0415
    from .planner_ai import propose_plan_or_blocker  # noqa: PLC0415

    text = " ".join(str(intention or "").split())[:INTENTION_CHARS]
    project = projects_mod.create_project(conn, name=project_name(text), goal=text)
    proposal = propose_plan_or_blocker(conn, session, project, context=context or None,
                                       files=files or None)  # fmt: skip
    return project, proposal


# --- Confirm hook: a confirmed organisation name renames the workspace --------


def on_identity_confirmed(conn, field: dict, value: Any = None, **_: Any) -> None:
    """``@priors.on_confirm("identity")``: confirming ``identity.org_name``
    (as derived, or edited) becomes the workspace's name."""
    if field.get("field") != "org_name":
        return
    name = str(value if value is not None else field.get("value") or "").strip()[:200]
    if name:
        db.execute(conn, "UPDATE tenants SET name = %s WHERE id = %s", (name, conn.tenant_id))


if on_identity_confirmed not in priors.confirm_hooks("identity"):
    priors.on_confirm("identity")(on_identity_confirmed)
