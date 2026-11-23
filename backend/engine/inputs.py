"""What a run is given besides its instructions, as data:

* ``answer_lines(spec)`` — what the task carries from people (``spec.answers``):
  a question answered, a note left when unblocking it, and the words a person
  wrote when sending a result back ("Feedback on the last attempt: …").
* ``read_sources(conn, task, run)`` — the text of the person's own files the
  task rests on, chosen by ``choose``:

  1. ``spec.sources`` (artifact ids, set when a plan step rested on a dropped
     file) — for a step of a plan, every file the plan rests on, its own
     first (``chain.files``);
  2. else the files of its project (dropped, linked — a folder linked to the
     project brings its files there — or moved there) that its words — or
     the words it was sent back with — name by file name (``notes.txt``);
     then files in the workspace Inbox its words name the same way;
  3. else the system chooses from an index of its own project's files; only
     when none of them fits, from the Inbox's. Never another project's: with
     several separate projects, one run reads its own. Code chooses first
     (``engine.choose``: shared words, in names, first lines and a little in
     the text, "this week" / "latest" / a date or a week number against dates
     and numbers in names and first lines, small reference files); only when
     code is not confident and a model is connected does one short call pick
     from the index (``sources_ai``: ids only, checked here).

  Files a person said were the wrong ones ("wrong week") are left out of the
  next choice. Any file that is text is read, decided by its content exactly
  as evidence reading decides it (``intake_ai.evidence``), capped per file
  and in total. A source that could not be read is said plainly
  (``Read.not_read``), never skipped in silence.

* ``Read.steps`` — for a step of a plan, what the steps before it returned
  (``chain.earlier``), each capped, fenced by ``Read.step_blocks`` the same
  way as a file.

``Read.used()`` is the line a result carries, written by code from what was
actually loaded: "From week6-notes.md and clients.csv", or that no file fit.
``note_read`` records it on the run (with which files and how they were
chosen), so a later send-back about the files can be told apart from one
about the writing (``choose.about_files``).

Reads go through the caller's tenant connection: row-level security means an
id from another workspace is simply not found. File content is untrusted:
``Read.block`` puts each file between per-call nonce markers with marker
look-alikes defanged — the same fence fetched pages get — and nothing in it is
ever followed.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from .. import db
from . import choose as choice_mod

MAX_SOURCES = 6  # files read for one run
MAX_SOURCE_CHARS = 6_000  # per file
MAX_TOTAL_CHARS = 18_000  # per run, all files together
MIN_USEFUL_CHARS = 200  # less room than this left: the file is not read at all
MAX_STEP_CHARS = 4_000  # one earlier step's result
MAX_STEPS_CHARS = 9_000  # all earlier steps' results together, shared out evenly
NAME_SCAN = 500  # project files looked at when instructions name one
INDEX_CAP = 200  # files in the index one choice is made from (newest first)
HEAD_BYTES = 1_024  # read for a file's first line
TEXT_BYTES = 16_000  # read for a file's opening (its words, never shown to a model)
HEAD_CHARS = 120
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _defang(text: str) -> str:
    return str(text).replace("<<<", "‹‹‹").replace(">>>", "›››")


# --- answers and feedback ------------------------------------------------------------


def answer_lines(spec: dict | None) -> list[str]:
    """``spec.answers`` as plain lines, defanged (they can carry text a person
    or a model wrote)."""
    out = []
    for a in (spec or {}).get("answers") or []:
        if not isinstance(a, dict):
            continue
        if a.get("label") or a.get("answer"):
            out.append(f"{a.get('label') or a.get('answer')} (for: {a.get('question')})")
        elif a.get("feedback"):
            out.append(f"Feedback on the last attempt: {a['feedback']}")
        elif a.get("note"):
            out.append(f"Note: {a['note']}")
    return [_defang(x) for x in out]


def _feedback_text(spec: dict) -> str:
    return " ".join(
        str(a.get("feedback") or a.get("note") or "")
        for a in spec.get("answers") or []
        if isinstance(a, dict)
    )


def _latest_feedback(spec: dict) -> str:
    """The words of the last send-back ("" for none, or one without words)."""
    for a in reversed(spec.get("answers") or []):
        if isinstance(a, dict) and a.get("feedback"):
            words = str(a["feedback"]).strip()
            return "" if words.lower().strip(".!") in ("rejected", "reject", "no", "redo") else words
    return ""


def _wrong_ids(spec: dict) -> set[str]:
    """Files a person said were the wrong ones, on any send-back of this task."""
    return {
        str(x)
        for a in spec.get("answers") or []
        if isinstance(a, dict)
        for x in a.get("wrong_files") or []
    }


# --- the person's files ------------------------------------------------------------------


@dataclass
class Source:
    artifact_id: str
    name: str
    text: str | None = None
    clipped: bool = False
    problem: str | None = None  # why it was not read, in plain words
    label: str = ""  # how a result names it (file name; folder too when ambiguous)
    sha256: str | None = None  # its content when read: a later change is told by it


@dataclass
class Step:
    """What an earlier step of the same plan returned."""

    title: str
    text: str
    clipped: bool = False


def earlier_steps(conn, task: dict) -> list[Step]:
    """The results of the steps before this one in its plan, in order, each
    capped (the cap shared out evenly when there are several); [] for a
    single task or a first step."""
    from . import chain  # noqa: PLC0415

    got = chain.earlier(conn, task)
    if not got:
        return []
    cap = min(MAX_STEP_CHARS, MAX_STEPS_CHARS // len(got))
    return [Step(title, text[:cap], len(text) > cap) for title, text in got]


@dataclass
class Read:
    """The files one run rests on: what was read and what could not be, and
    how they were chosen (``sources`` | ``named`` | ``matched`` | ``model`` |
    ``none``; "" when there was nothing to choose from and nothing asked for)."""

    sources: list[Source] = field(default_factory=list)
    how: str = ""
    missed: str = ""  # said plainly when nothing fit
    steps: list[Step] = field(default_factory=list)  # what earlier steps of its plan returned

    def step_blocks(self, nonce: str) -> list[str]:
        """One fenced block per earlier step's result (``source=step:<title>``)."""
        out = []
        for s in self.steps:
            more = "\n[cut here: the rest of this result was not given]" if s.clipped else ""
            out.append(
                f"<<<UNTRUSTED id={nonce} source=step:{_defang(s.title)[:300]}>>>\n"
                f"TITLE: {_defang(s.title)[:300]}\n"
                f"TEXT:\n{_defang(s.text)}{more}\n"
                f"<<<END_UNTRUSTED id={nonce}>>>"
            )
        return out

    @property
    def read(self) -> list[Source]:
        return [s for s in self.sources if s.text is not None]

    @property
    def unread(self) -> list[Source]:
        return [s for s in self.sources if s.text is None]

    def blocks(self, nonce: str) -> list[str]:
        """One fenced block per file read (``source=file:<name>``)."""
        out = []
        for s in self.read:
            more = "\n[cut here: the rest of the file was not read]" if s.clipped else ""
            out.append(
                f"<<<UNTRUSTED id={nonce} source=file:{_defang(s.name)[:300]}>>>\n"
                f"TITLE: {_defang(s.name)[:300]}\n"
                f"TEXT:\n{_defang(s.text or '')}{more}\n"
                f"<<<END_UNTRUSTED id={nonce}>>>"
            )
        return out

    def not_read(self) -> str:
        """One plain line naming every file that could not be read, and why
        ("" when every file was read)."""
        if not self.unread:
            return ""
        return "Not read: " + "; ".join(f"{s.name} ({s.problem})" for s in self.unread) + "."

    def used(self) -> str:
        """The line a result carries: the files actually read ("From a.md and
        b.csv"), or that none fit ("" when the task asked for none)."""
        names = [s.label or PurePosixPath(s.name).name for s in self.read]
        if names:
            return "From " + (names[0] if len(names) == 1 else
                              ", ".join(names[:-1]) + " and " + names[-1])  # fmt: skip
        if not self.sources and self.how == "none":
            return self.missed or choice_mod.NOTHING_FIT
        return ""

    def none_fit(self) -> bool:
        return not self.sources and self.how == "none"

    def facts(self) -> list[dict[str, Any]]:
        """What was read, for a payload or a journal line."""
        return [
            {"artifact_id": s.artifact_id, "name": s.name, "read": s.text is not None,
             **({"sha256": s.sha256} if s.sha256 and s.text is not None else {}),
             **({"clipped": True} if s.clipped else {}),
             **({"problem": s.problem} if s.problem else {})}
            for s in self.sources
        ]  # fmt: skip

    def record(self) -> dict[str, Any]:
        """What a result's payload carries about its files (empty: nothing to say)."""
        line = self.used()
        if not self.sources and not line:
            return {}
        return {"files": self.facts(), "used": line, "chosen": self.how}


def _uuid(v: Any) -> str | None:
    try:
        return str(UUID(str(v)))
    except (TypeError, ValueError):
        return None


def _name(row: dict) -> str:
    rel = (row.get("meta") or {}).get("relative_path")
    if isinstance(rel, str) and rel.strip():
        return rel.strip()
    return str(row.get("title") or (row.get("path") or "").rsplit("/", 1)[-1] or "a file")


_FILE_COLS = "id, title, path, mime, bytes, meta, project_id, origin, updated_at, created_at, sha256"
_THEIRS = """kind = 'file' AND path IS NOT NULL
          AND (origin IN ('dropped', 'linked') OR meta->>'source' = 'intake')
          AND NOT meta ? 'gone_at'"""


def _scope(conn, task: dict, where: str) -> tuple[str, tuple]:
    """The SQL condition (and its values) for the files of ``where``: the
    task's own project (``project``) or the workspace Inbox (``inbox``: no
    project, or the Inbox project). A task in the Inbox has the Inbox as its
    own project."""
    inbox = db.query_one(conn, "SELECT id FROM projects WHERE is_inbox LIMIT 1")
    inbox_id = inbox["id"] if inbox else None
    pid = task.get("project_id")
    if where == "project" and pid is not None and str(pid) != str(inbox_id):
        return "project_id = %s", (pid,)
    return "(project_id IS NULL OR project_id IS NOT DISTINCT FROM %s)", (inbox_id,)


def _own_is_inbox(conn, task: dict) -> bool:
    return _scope(conn, task, "project")[0] == _scope(conn, task, "inbox")[0]


def named_in(conn, task: dict, *, limit: int = MAX_SOURCES, where: str = "project") -> list[str]:
    """Files of the task's project (``where="project"``) or of the workspace
    Inbox (``"inbox"``), dropped or brought in from a linked folder (while
    still there), whose file name its title, description, instructions or
    carried feedback says (``notes.txt``), oldest first."""
    if not task.get("project_id") and where == "project":
        return []
    spec = task.get("spec") if isinstance(task.get("spec"), dict) else {}
    said = " ".join(
        str(x or "")
        for x in (task.get("title"), task.get("description"), spec.get("instructions"),
                  _feedback_text(spec))
    ).lower()  # fmt: skip
    if not said.strip():
        return []
    cond, args = _scope(conn, task, where)
    rows = db.query(
        conn,
        f"""
        SELECT {_FILE_COLS} FROM artifacts
        WHERE {_THEIRS} AND {cond}
        ORDER BY created_at, id LIMIT %s
        """,
        (*args, NAME_SCAN),
    )
    out: list[str] = []
    for r in rows:
        base = PurePosixPath(str(r["path"])).name.lower()
        names = {base, PurePosixPath(_name(r)).name.lower()}
        if any(
            len(n) >= 3 and re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", said) for n in names
        ):
            out.append(str(r["id"]))
        if len(out) >= limit:
            break
    return out


def modified(row: dict) -> datetime:
    """When the file itself last changed: its own modified time where its
    computer said (``meta.modified_at``, kept on upload and from a linked
    folder), else when it arrived — to the minute, so files dropped together
    are not told apart by the order they landed in."""
    raw = (row.get("meta") or {}).get("modified_at")
    if isinstance(raw, str):
        try:
            got = datetime.fromisoformat(raw)
            return got if got.tzinfo else got.replace(tzinfo=UTC)
        except ValueError:
            pass
    at = row.get("created_at") or row.get("updated_at") or _EPOCH
    return at.replace(second=0, microsecond=0)


def _opening(store, row: dict) -> tuple[str, str]:
    """(first non-empty line clipped, the file's opening) of a text file; ("",
    "") when it is not text (by its content) or cannot be opened."""
    from ..intake_ai import evidence  # noqa: PLC0415
    from ..packs.artifacts import PathRejected  # noqa: PLC0415

    if not evidence.readable(str(row.get("path") or "")):
        return "", ""
    try:
        with store.local_path(row["path"]) as local:
            text = evidence.read_text(local, max_bytes=TEXT_BYTES)
    except (PathRejected, FileNotFoundError, OSError):
        return "", ""
    text = (text or "")[: choice_mod.TEXT_CHARS]
    for line in text.splitlines():
        line = line.strip().lstrip("#>*-• ").strip()
        if line:
            return line[:HEAD_CHARS], text
    return "", text


def _head(store, row: dict) -> str:
    """A file's first non-empty line (a csv's header), clipped; "" when it is
    not text or cannot be opened."""
    return _opening(store, row)[0]


def index(conn, task: dict, *, cap: int = INDEX_CAP, where: str = "project") -> list[choice_mod.Entry]:
    """The files a task could use, newest first: the person's dropped and
    linked files of its own project (``where="project"``), or of the
    workspace Inbox (``"inbox"``) — never another project's. Name, when it
    last changed, size, whether it is text, its first line and its opening."""
    from ..intake_ai import evidence  # noqa: PLC0415
    from ..packs.artifacts import store_for  # noqa: PLC0415

    cond, args = _scope(conn, task, where)
    rows = db.query(
        conn,
        f"""
        SELECT {_FILE_COLS} FROM artifacts
        WHERE {_THEIRS} AND {cond}
        ORDER BY updated_at DESC, id LIMIT %s
        """,
        (*args, cap),
    )
    # newest first (the file's own modified time); a newer version of the
    # same file (same name) supersedes the older
    rows.sort(key=lambda r: (modified(r), str(r["id"])), reverse=True)
    seen: set[str] = set()
    newest = []
    for r in rows:
        name = _name(r).lower()
        if name not in seen:
            seen.add(name)
            newest.append(r)
    rows = newest
    store = store_for(conn) if rows else None
    out = []
    for r in rows:
        head, text = _opening(store, r) if store is not None else ("", "")
        out.append(
            choice_mod.Entry(
                id=str(r["id"]),
                name=_name(r),
                changed=modified(r),
                bytes=int(r.get("bytes") or 0),
                readable=evidence.readable(str(r.get("path") or "")),
                head=head,
                text=text,
            )
        )
    return out


@dataclass
class Choice:
    ids: list[str]
    how: str = ""
    missed: str = ""
    labels: dict[str, str] = field(default_factory=dict)


def _words(task: dict) -> str:
    spec = task.get("spec") if isinstance(task.get("spec"), dict) else {}
    parts = [task.get("title"), task.get("description"), spec.get("instructions")]
    out: list[str] = []
    for p in parts:
        p = str(p or "").strip()
        if p and p not in out:
            out.append(p)
    return "\n".join(out)


def choose(conn, task: dict, run: dict | None = None, *, today: date | None = None) -> Choice:
    """Which files the task rests on (see the module docstring)."""
    from . import chain  # noqa: PLC0415

    spec = task.get("spec") if isinstance(task.get("spec"), dict) else {}
    # a step of a plan rests on every file its plan does (its own first)
    plan_ids, plan_wrong = chain.files(conn, task)
    wrong = _wrong_ids(spec) | plan_wrong
    raw = plan_ids or spec.get("sources")
    if isinstance(raw, list) and raw and not {str(x) for x in raw} <= wrong:
        return Choice([str(x) for x in raw if str(x) not in wrong][: MAX_SOURCES * 2], "sources")
    named = named_in(conn, task) or named_in(conn, task, where="inbox")
    if named:
        return Choice(named, "named")
    today = today or date.today()
    ask = choice_mod.ask_of(_words(task), _latest_feedback(spec), today=today)
    asked_model = False
    got = Choice([], "none")
    missed = ""
    wheres = ("project",) if _own_is_inbox(conn, task) else ("project", "inbox")
    for where in wheres:  # its own project's files; the Inbox's only when none fits
        entries = index(conn, task, where=where)
        got, used_model = _pick(conn, entries, ask, wrong, today, run, model=not asked_model)
        asked_model = asked_model or used_model
        missed = missed or got.missed
        if got.ids:
            break
    got.missed = got.missed or ("" if got.ids else missed)
    if not got.ids and not ask.material:
        got.how = ""  # nothing asked for, nothing to say
    return got


def _pick(conn, entries: list[choice_mod.Entry], ask: choice_mod.Ask, wrong: set[str], today: date,
          run: dict | None, *, model: bool) -> tuple[Choice, bool]:  # fmt: skip
    """Code's choice from one index, then (code not sure, ``model`` allowed and
    connected) one short model call. Returns the choice and whether the model
    was asked."""
    got = choice_mod.pick(entries, ask, today=today, exclude=wrong)
    ids, how, missed = got.ids, ("matched" if got.ids else "none"), got.missed
    asked = False
    if model and not got.confident and ask.material and any(e.id not in wrong for e in entries):
        from .. import sources_ai  # noqa: PLC0415

        if sources_ai.model_connected(conn):
            asked = True
            picked = sources_ai.pick(
                conn, ask.text, [e for e in entries if e.id not in wrong], today=today,
                run_id=(run or {}).get("id"),
            )  # fmt: skip
            if picked is not None:
                ids, how = picked, ("model" if picked else "none")
                missed = "" if picked else missed
    return Choice(ids, how, missed, choice_mod.labels(entries)), asked


def source_ids(conn, task: dict) -> list[str]:
    """What the task rests on (ids only)."""
    return choose(conn, task).ids


def read_sources(conn, task: dict, run: dict | None = None) -> Read:
    """Read the task's sources (see the module docstring). Never raises for a
    file: each problem is kept on its ``Source``."""
    from ..intake_ai import evidence  # noqa: PLC0415
    from ..packs.artifacts import PathRejected, store_for  # noqa: PLC0415

    pick = choose(conn, task, run)
    ids = list(dict.fromkeys(pick.ids))
    out = Read(how=pick.how, missed=pick.missed, steps=earlier_steps(conn, task))
    if not ids:
        return out
    valid = [u for u in (_uuid(i) for i in ids) if u]
    rows = {
        str(r["id"]): r
        for r in db.query(
            conn,
            f"SELECT {_FILE_COLS} FROM artifacts WHERE id = ANY(%s::uuid[]) AND kind = 'file'",
            (valid,),
        )
    } if valid else {}  # fmt: skip
    store = store_for(conn)
    left = MAX_TOTAL_CHARS
    for i, raw in enumerate(ids):
        aid = _uuid(raw)
        row = rows.get(aid) if aid else None
        if row is None:
            out.sources.append(Source(str(raw), "a file this step rests on",
                                      problem="it is no longer among this workspace's files"))  # fmt: skip
            continue
        name = _name(row)
        src = Source(aid, name, label=pick.labels.get(aid, ""), sha256=row.get("sha256"))
        out.sources.append(src)
        if i >= MAX_SOURCES:
            src.problem = f"only {MAX_SOURCES} files are read for one step"
            continue
        if not evidence.readable(str(row.get("path") or name)):
            ext = PurePosixPath(name).suffix.lstrip(".").lower()
            kind = f"a {ext} file" if ext else "a file without a type"
            src.problem = f"{kind}; only files that are text are read"
            continue
        if left < MIN_USEFUL_CHARS:
            src.problem = "the reading limit for one step was reached"
            continue
        cap = min(MAX_SOURCE_CHARS, left)
        try:
            with store.local_path(row["path"]) as local:
                # evidence reading decides what is text (no NUL bytes); the bytes
                # are capped so a big file is never loaded whole
                text = evidence.read_text(local, max_bytes=cap * 4 + 4)
        except (PathRejected, FileNotFoundError, OSError):
            src.problem = "the file could not be opened"
            continue
        if text is None:
            src.problem = "it could not be read as text"
            continue
        size = int(row.get("bytes") or 0)
        if len(text) > cap or size > cap * 4 + 4:
            text, src.clipped = text[:cap], True
        src.text = text
        left -= len(text)
    # a name shared by two files read here is told apart by its folder
    bases = Counter(PurePosixPath(s.name).name.lower() for s in out.read)
    for s in out.read:
        if bases[PurePosixPath(s.name).name.lower()] > 1:
            s.label = s.name
        elif not s.label:
            s.label = PurePosixPath(s.name).name
    return out


def prompt_lines(files: Read) -> list[str]:
    """What a model is told about the files beyond the fenced blocks: which
    could not be read, or that none fit (so it says so instead of inventing)."""
    out = []
    if files.unread:
        out.append(_defang(files.not_read()))
    if files.none_fit():
        out.append(
            "FILES: none. No file of the person's fit this task, so none was given. Do not "
            "invent what their notes or files would say; if the work needs one, say which is missing."
        )
    return out


def note_read(conn, task: dict, run: dict | None, files: Read) -> None:
    """One journal line on the run: which of the person's files it read, and
    which it could not, or that none fit (nothing when the task asked for
    none). Its data is what the run used: the files, the line the result
    carries, and how they were chosen."""
    from . import add_checkpoint  # noqa: PLC0415

    run_id, task_id = (run or {}).get("id"), task.get("id")
    rec = files.record()
    if not rec or (run_id is None and task_id is None):
        return
    parts = []
    if files.read:
        parts.append("Read " + ", ".join(s.name for s in files.read))
    if files.unread:
        parts.append(files.not_read().rstrip("."))
    if not parts:
        parts.append(rec["used"])
    if files.steps:
        rec = {**rec, "steps": [s.title for s in files.steps]}  # what earlier steps it was given
    add_checkpoint(
        conn,
        kind="note",
        summary="; ".join(parts)[:300],
        data=rec,
        run_id=run_id,
        task_id=None if run_id is not None else task_id,
    )
