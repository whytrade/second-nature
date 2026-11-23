"""Work an outside agent does: done elsewhere, tracked and decided here.

A person's own agent (a named ``read_write`` access key,
``backend/access_keys.py``) works somewhere else — a coding agent in a
terminal, on this or another computer — and reports through the ``work.*``
tools (``backend/tools/work.py``). Nothing it sends is a decision:

* A task it works on carries ``spec.agent = {"key_id", "name"}`` (``KEY``):
  the key a person gave it to (``tasks.for_agent``), or the key that started
  it (``work.start``). The built-in worker never claims such a task (``held``
  in its find and claim), and it is never "silent" (stale): this system is not
  the one doing it. ``engine.insert_task`` and ``requeue`` drop the key from
  any spec they are handed, so only this module sets it.
* Starting it opens a run (``runs.claimed_by = 'key:<id>'``); a note is a
  journal line; finishing it closes the run and parks the review gate the way
  a built-in run's result does. That result ALWAYS waits for a person: no gate
  policy, prior or reviewer passes it (``delegate.eligibility`` refuses it).
  Accepting it or sending it back with words is the ordinary resolve
  (``engine.proposals``); a send-back queues the task again for the same key,
  whose words the agent reads through ``work.task``.
* A step of a plan is started only once the steps before it are done, as the
  worker does; its result is kept on its run for the next step.

Text from an agent is data: control characters, invisible reordering marks
and the fence markers the AI apps use are stripped, every field is capped,
and a title or note is one line. Wherever a model later reads it, it is
fenced like file text (the AI apps defang and fence what they read).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from .. import db
from . import add_checkpoint, gates, insert_task
from . import tasks as task_ops

KEY = "agent"  # the spec key; ``engine.insert_task`` / ``tasks.requeue`` never take it in
TITLE_MAX = 120
DESCRIPTION_MAX = 2_000
NOTE_MAX = 300
SUMMARY_MAX = 8_000
CHANGED_MAX = 50
CHANGED_ITEM_MAX = 200
FILES_MAX = 20
NOTES_PER_RUN = 200  # progress lines one run may post
OPEN_PER_KEY = 50  # tasks a key started that are not finished
LIST_MAX = 50
JOURNAL_MAX = 60
RESULTS_MAX = 10
DONE_DAYS = 7
STATES = ("for_you", "waiting_on_person", "in_flight", "done_recently")

# Control characters (tab and newline aside), and the invisible marks that
# reorder or hide text.
_CTRL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁠-⁤⁦-⁩﻿]")
# Terminal colour and cursor codes, and terminal links (their text stays).
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_REF = re.compile(r"^([A-Za-z]{2,5})-(\d{1,9})$")


def held(alias: str = "t") -> str:
    """SQL: the task ``alias`` is held by an outside agent (the worker leaves it alone)."""
    return f"({alias}.spec ? '{KEY}')"


# --- text ------------------------------------------------------------------------------


def defang(text: str) -> str:
    return text.replace("<<<", "‹‹‹").replace(">>>", "›››")


def line(text: Any, cap: int) -> str:
    """One plain line: no control or invisible characters, no fence markers,
    whitespace collapsed, at most ``cap`` characters."""
    s = " ".join(defang(_CTRL.sub(" ", _ANSI.sub("", str(text or "")))).split())
    return s if len(s) <= cap else s[: cap - 1].rstrip() + "…"


def block(text: Any, cap: int) -> str:
    """Text that keeps its lines: the same cleaning as ``line``, blank runs
    folded, at most ``cap`` characters."""
    s = _ANSI.sub("", str(text or "")).replace("\r\n", "\n").replace("\r", "\n")
    s = defang(_CTRL.sub("", s.replace("\t", "    ")))
    s = "\n".join(x.rstrip() for x in s.split("\n"))
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s if len(s) <= cap else s[: cap - 1].rstrip() + "…"


def agent_of(spec: Any) -> dict | None:
    """``{"key_id", "name"}`` of the outside agent holding a task, or None."""
    a = spec.get(KEY) if isinstance(spec, dict) else None
    return a if isinstance(a, dict) and a.get("key_id") else None


def _mine(task: dict, key_id: UUID | None) -> bool:
    a = agent_of(task.get("spec"))
    return a is not None and key_id is not None and a["key_id"] == str(key_id)


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


# --- finding things --------------------------------------------------------------------


def find_task(conn, ref: str, *, lock: bool = False) -> dict:
    """A task by its ref (``WEB-12``) or id, in this workspace only (RLS)."""
    ref = (ref or "").strip()
    m = _REF.match(ref)
    tail = " FOR UPDATE OF t" if lock else ""
    if m:
        row = db.query_one(
            conn, task_ops.TASK_WITH_REF + " WHERE p.key = %s AND t.seq = %s" + tail,
            (m.group(1).upper(), int(m.group(2))),
        )  # fmt: skip
    else:
        try:
            tid = UUID(ref)
        except ValueError:
            raise LookupError(
                f"no task {ref[:40]!r}: give its ref (like WEB-12) or its id"
            ) from None
        row = task_ops.get_task(conn, tid, lock=lock)
    if row is None:
        raise LookupError(f"no task {ref[:40]!r} in this workspace")
    return row


def find_project(conn, ref: str) -> dict:
    """A project by its key, name or id (not an archived one)."""
    ref = (ref or "").strip()
    try:
        row = db.query_one(conn, "SELECT * FROM projects WHERE id = %s", (UUID(ref),))
    except ValueError:
        row = db.query_one(
            conn,
            """
            SELECT * FROM projects WHERE upper(key) = upper(%s) OR lower(name) = lower(%s)
            ORDER BY (upper(key) = upper(%s)) DESC, created_at LIMIT 1
            """,
            (ref, ref, ref),
        )
    if row is None or row["status"] == "archived":
        raise LookupError(f"no project {ref[:80]!r}: work.projects lists them")
    return row


# --- reading ---------------------------------------------------------------------------


def projects(conn, key_id: UUID | None) -> list[dict]:
    rows = db.query(
        conn,
        """
        SELECT p.key, p.name, p.goal, p.status, p.is_inbox,
            count(t.id) FILTER (WHERE t.status IN ('queued', 'running')
                AND NOT coalesce(t.spec -> 'deferred' = 'true'::jsonb, false)) AS in_flight,
            count(t.id) FILTER (WHERE t.status = 'waiting') AS waiting_on_person,
            count(t.id) FILTER (WHERE t.status = 'queued'
                AND t.spec -> 'agent' ->> 'key_id' = %s) AS for_you
        FROM projects p LEFT JOIN tasks t ON t.project_id = p.id
        WHERE p.status <> 'archived'
        GROUP BY p.id ORDER BY p.is_inbox, p.created_at LIMIT 100
        """,
        (str(key_id) if key_id else "",),
    )
    return [
        {"project": r["key"], "name": r["name"], "goal": line(r["goal"], 300),
         "status": r["status"], "inbox": r["is_inbox"], "in_flight": r["in_flight"],
         "waiting_on_person": r["waiting_on_person"], "for_you": r["for_you"]}
        for r in rows
    ]  # fmt: skip


_LIST_SQL = """
SELECT t.id, t.seq, t.title, t.status, t.stage, t.kind, t.spec, t.source, t.origin_proposal_id,
    t.description, t.created_at, t.done_at, t.waiting_on,
    p.key AS project_key, p.name AS project_name, p.key || '-' || t.seq AS ref,
    cp.summary AS latest, cp.created_at AS latest_at,
    g.body AS result_text, g.status AS result_status, g.decision_note AS result_note,
    w.kind AS waiting_kind, w.title AS waiting_title
FROM tasks t JOIN projects p ON p.id = t.project_id
LEFT JOIN LATERAL (
    SELECT c.summary, c.created_at FROM checkpoints c
    WHERE c.task_id = t.id AND c.kind <> 'spend' ORDER BY c.seq DESC LIMIT 1
) cp ON true
LEFT JOIN LATERAL (
    SELECT pr.body, pr.status, pr.decision_note FROM proposals pr
    WHERE pr.task_id = t.id AND starts_with(pr.signature, 'gate:review:')
      AND pr.status <> 'superseded'
    ORDER BY pr.created_at DESC LIMIT 1
) g ON true
LEFT JOIN LATERAL (
    SELECT pr.kind, pr.title FROM proposals pr
    WHERE pr.task_id = t.id AND pr.status = 'pending' ORDER BY pr.created_at DESC LIMIT 1
) w ON true
WHERE {where}
ORDER BY {order}
LIMIT {limit}
"""

_FILTERS = {
    "for_you": ("t.status = 'queued' AND t.spec -> 'agent' ->> 'key_id' = %(key)s", "t.created_at"),
    "waiting_on_person": ("t.status = 'waiting'", "t.updated_at DESC"),
    "in_flight": (
        "t.status IN ('queued', 'running')"
        " AND NOT coalesce(t.spec -> 'deferred' = 'true'::jsonb, false)",
        "t.created_at",
    ),
    "done_recently": (
        "t.status = 'done' AND t.done_at > now() - make_interval(days => %(days)s)",
        "t.done_at DESC",
    ),
}


def state_of(task: dict, key_id: UUID | None) -> str:
    """Where a task stands, from this key's side: ``for_you`` (given or sent
    back to it, not started), ``working`` (it is on it), ``waiting_on_person``,
    ``queued`` / ``running`` (someone else's: this app or another agent),
    ``later``, ``done``, ``failed``, ``cancelled``."""
    s = task["status"]
    if s == "queued":
        if _mine(task, key_id):
            return "for_you"
        deferred = (task.get("spec") or {}).get("deferred") is True
        return "later" if deferred else "queued"
    if s == "running":
        return "working" if _mine(task, key_id) else "running"
    if s == "waiting":
        return "waiting_on_person"
    return s


def _plan_steps(conn, rows: list[dict]) -> dict[str, list[dict]]:
    """plan id → its steps (in order, cancelled ones left out), for plans of two or more."""
    ids = sorted({str(r["origin_proposal_id"]) for r in rows
                  if r.get("source") == "plan" and r.get("origin_proposal_id")})  # fmt: skip
    if not ids:
        return {}
    steps = db.query(
        conn,
        """
        SELECT t.id, t.seq, t.title, t.status, t.spec, t.origin_proposal_id,
            p.key || '-' || t.seq AS ref
        FROM tasks t JOIN projects p ON p.id = t.project_id
        WHERE t.origin_proposal_id = ANY(%s::uuid[]) AND t.source = 'plan'
          AND t.status <> 'cancelled'
        ORDER BY t.seq
        """,
        (ids,),
    )
    out: dict[str, list[dict]] = {}
    for s in steps:
        out.setdefault(str(s["origin_proposal_id"]), []).append(s)
    return {k: v for k, v in out.items() if len(v) >= 2}


def _step(r: dict, plans: dict[str, list[dict]]) -> str | None:
    steps = plans.get(str(r.get("origin_proposal_id"))) if r.get("source") == "plan" else None
    if not steps:
        return None
    at = next((i for i, s in enumerate(steps) if s["id"] == r["id"]), None)
    return None if at is None else f"{at + 1} of {len(steps)}"


def _result_state(status: str | None) -> str | None:
    return {"pending": "waiting", "accepted": "accepted", "rejected": "sent_back"}.get(status or "")


def _item(r: dict, key_id: UUID | None, plans: dict[str, list[dict]]) -> dict:
    a = agent_of(r.get("spec"))
    rs = _result_state(r.get("result_status"))
    return {
        "task": r["ref"],
        "id": str(r["id"]),
        "title": r["title"],
        "project": r["project_key"],
        "state": state_of(r, key_id),
        "by": a["name"] if a else None,
        "step": _step(r, plans),
        "latest": r.get("latest"),
        "latest_at": _iso(r.get("latest_at")),
        "result": line(r["result_text"], 500) if r.get("result_text") else None,
        "result_state": rs,
        "sent_back": (r.get("result_note") or "(no words)") if rs == "sent_back" else None,
        "waiting": (f"{r['waiting_kind']}: {line(r['waiting_title'], 160)}"
                    if r.get("waiting_kind") else None),
    }  # fmt: skip


def list_tasks(conn, key_id: UUID | None, *, state: str, project: dict | None,
               limit: int) -> list[dict]:  # fmt: skip
    where, order = _FILTERS[state]
    params: dict[str, Any] = {"key": str(key_id) if key_id else "", "days": DONE_DAYS}
    if project is not None:
        where += " AND t.project_id = %(pid)s"
        params["pid"] = project["id"]
    sql = _LIST_SQL.format(where=where, order=order, limit=max(1, min(int(limit), LIST_MAX)))
    rows = db.query(conn, sql, params)
    plans = _plan_steps(conn, rows)
    return [_item(r, key_id, plans) for r in rows]


def _answer_lines(spec: dict) -> list[str]:
    """What people said to this task, oldest first: answers, notes, send-backs."""
    out = []
    for a in spec.get("answers") or []:
        if not isinstance(a, dict):
            continue
        if a.get("feedback") is not None and ("review" in a or "approve" in a):
            words = str(a["feedback"]).strip()
            out.append("Sent back without words" if words.lower() in ("", "rejected")
                       else f"Sent back: {words}")  # fmt: skip
        elif a.get("label") or a.get("answer"):
            out.append(f"{a.get('question') or 'Answer'} → {a.get('label') or a.get('answer')}")
        elif a.get("note"):
            out.append(f"Note: {a['note']}")
    return [block(x, 2_000) for x in out]


def task_detail(conn, task: dict, key_id: UUID | None) -> dict:
    rows = db.query(conn, _LIST_SQL.format(where="t.id = %(id)s", order="t.id", limit=1),
                    {"id": task["id"]})  # fmt: skip
    r = rows[0]
    plans = _plan_steps(conn, rows)
    out = _item(r, key_id, plans)
    spec = r["spec"] or {}
    steps = plans.get(str(r.get("origin_proposal_id"))) or []
    gates_rows = db.query(
        conn,
        """
        SELECT pr.title, pr.body, pr.status, pr.decision_note, pr.decided_via, pr.created_at,
            pr.decided_at
        FROM proposals pr
        WHERE pr.task_id = %s AND starts_with(pr.signature, 'gate:review:')
          AND pr.status <> 'superseded'
        ORDER BY pr.created_at DESC LIMIT %s
        """,
        (task["id"], RESULTS_MAX),
    )
    journal = db.query(
        conn,
        """
        SELECT kind, summary, created_at FROM checkpoints
        WHERE task_id = %s AND kind <> 'spend' ORDER BY seq DESC LIMIT %s
        """,
        (task["id"], JOURNAL_MAX),
    )
    files = db.query(
        conn,
        """
        SELECT id, kind, title, path, bytes, created_at FROM artifacts
        WHERE task_id = %s AND NOT coalesce(meta ? 'withdrawn', false)
        ORDER BY created_at LIMIT 50
        """,
        (task["id"],),
    )
    instructions = spec.get("instructions")
    out.update(
        description=r["description"] or "",
        instructions=instructions if isinstance(instructions, str) else None,
        kind=r["kind"],
        steps=[
            {
                "task": s["ref"],
                "title": s["title"],
                "state": state_of(s, key_id),
                "by": (agent_of(s.get("spec")) or {}).get("name"),
            }
            for s in steps
        ],  # fmt: skip
        said=_answer_lines(spec),
        results=[
            {
                "title": g["title"],
                "text": g["body"] or "",
                "state": _result_state(g["status"]),
                "words": g["decision_note"] if g["status"] == "rejected" else None,
                "by": (
                    "the reviewer"
                    if g["decided_via"] in ("delegate", "prior")
                    else "a person"
                    if g["decided_at"]
                    else None
                ),
                "at": _iso(g["decided_at"] or g["created_at"]),
            }
            for g in reversed(gates_rows)
        ],  # fmt: skip
        journal=[
            {"at": _iso(j["created_at"]), "kind": j["kind"], "line": j["summary"]}
            for j in reversed(journal)
        ],  # fmt: skip
        files=[
            {
                "id": str(f["id"]),
                "kind": f["kind"],
                "title": f["title"],
                "path": f["path"],
                "bytes": f["bytes"],
            }
            for f in files
        ],  # fmt: skip
    )
    return out


# --- a person gives work, or takes it back ----------------------------------------------


def give(conn, task_id, *, key_id: UUID, name: str, by: str) -> dict:
    """A person gives a task to their own outside agent: it waits for that key
    (queued, never claimed by the worker). Its pending gates and blockers are
    superseded — giving it away is the person's call to have it done."""
    task = task_ops.require_task(conn, task_id, lock=True)
    _givable(task)
    a = agent_of(task["spec"])
    if a is not None and a["key_id"] == str(key_id):
        return task
    if a is not None and task["status"] == "running":
        raise ValueError(f"{a['name']} is working on {task['ref']}; take it back first")
    task_ops.supersede_pending(conn, task_id)
    spec = {k: v for k, v in (task["spec"] or {}).items() if k != "deferred"}
    spec[KEY] = {"key_id": str(key_id), "name": line(name, 80)}
    row = db.query_one(
        conn,
        """
        UPDATE tasks SET spec = %s, status = 'queued', stage = 'run', waiting_on = NULL
        WHERE id = %s RETURNING *
        """,
        (db.Jsonb(spec), task_id),
    )
    add_checkpoint(conn, kind="note", summary=f"For {spec[KEY]['name']}"[:300],
                   data={"agent": spec[KEY]["name"], "by": by or None}, task_id=task_id)  # fmt: skip
    return row


def _givable(task: dict) -> None:
    ref = task["ref"]
    if (task["spec"] or {}).get("tool"):
        raise ValueError(f"{ref} runs a tool here; it stays here")
    if task["status"] in ("done", "cancelled"):
        raise ValueError(f"{ref} is {task['status']}")
    if agent_of(task["spec"]) is None and task["status"] == "running":
        raise ValueError(f"{ref} is running here now")
    if task["stage"] not in ("plan", "run"):
        raise ValueError(f"{ref} has a result waiting for you; accept it or send it back first")


def take_back(conn, task_id, *, by: str) -> dict:
    """The task goes back to this app's own worker. Work an agent started
    itself stays with it: its words were never a person's request here."""
    task = task_ops.require_task(conn, task_id, lock=True)
    a = agent_of(task["spec"])
    if a is None:
        return task
    if task["source"] == "agent":
        raise ValueError(f"{a['name']} started {task['ref']}; it stays with it (cancel it instead)")
    if task["status"] in ("done", "cancelled"):
        raise ValueError(f"{task['ref']} is {task['status']}")
    if task["stage"] not in ("plan", "run"):
        raise ValueError(
            f"{task['ref']} has a result waiting for you; accept it or send it back first"
        )
    db.execute(
        conn,
        """
        UPDATE runs SET status = 'cancelled', finished_at = coalesce(finished_at, now()),
            error = 'taken back'
        WHERE task_id = %s AND status IN ('queued', 'running')
        """,
        (task_id,),
    )
    task_ops.supersede_pending(conn, task_id)
    spec = {k: v for k, v in (task["spec"] or {}).items() if k != KEY}
    row = db.query_one(
        conn,
        """
        UPDATE tasks SET spec = %s, status = 'queued', stage = 'run', waiting_on = NULL
        WHERE id = %s RETURNING *
        """,
        (db.Jsonb(spec), task_id),
    )
    add_checkpoint(conn, kind="note", summary=f"Back here from {a['name']}"[:300],
                   data={"agent": a["name"], "by": by or None}, task_id=task_id)  # fmt: skip
    return row


# --- an agent reports -------------------------------------------------------------------


def _open_run(conn, task: dict, key_id: UUID, name: str) -> dict:
    attempt = db.query_one(
        conn, "SELECT coalesce(max(attempt), 0) + 1 AS n FROM runs WHERE task_id = %s",
        (task["id"],),
    )["n"]  # fmt: skip
    run = db.query_one(
        conn,
        """
        INSERT INTO runs (tenant_id, task_id, attempt, status, stage, started_at, claimed_by)
        VALUES (%s, %s, %s, 'running', 'run', now(), %s) RETURNING *
        """,
        (conn.tenant_id, task["id"], attempt, f"key:{key_id}"),
    )
    db.execute(
        conn,
        "UPDATE tasks SET status = 'running', stage = 'run', waiting_on = NULL WHERE id = %s",
        (task["id"],),
    )
    add_checkpoint(
        conn,
        kind="started",
        summary=f"Started by {name}" + (f" (run {attempt})" if attempt > 1 else ""),
        data={"attempt": attempt, "agent": name},
        run_id=run["id"],
        task_id=task["id"],
    )
    return run


def _live_run(conn, task: dict, key_id: UUID) -> dict | None:
    return db.query_one(
        conn,
        """
        SELECT * FROM runs WHERE task_id = %s AND status = 'running' AND claimed_by = %s
        ORDER BY attempt DESC LIMIT 1 FOR UPDATE
        """,
        (task["id"], f"key:{key_id}"),
    )


def start_new(conn, *, key_id: UUID, name: str, project: dict, title: str,
              description: str) -> tuple[dict, dict]:  # fmt: skip
    """New work the agent is doing: a task in ``project`` held by its key,
    already running (the work happens outside)."""
    open_n = db.query_one(
        conn,
        """
        SELECT count(*) AS n FROM tasks WHERE source = 'agent'
          AND spec -> 'agent' ->> 'key_id' = %s AND status IN ('queued', 'running', 'waiting')
        """,
        (str(key_id),),
    )["n"]
    if open_n >= OPEN_PER_KEY:
        raise ValueError(
            f"{open_n} tasks you started are not finished yet; finish some, or wait for the "
            "person to review them"
        )
    title = line(title, TITLE_MAX)
    if not title:
        raise ValueError("a title says what you are working on")
    row = insert_task(
        conn, project_id=project["id"], title=title, kind="build",
        description=block(description, DESCRIPTION_MAX), source="agent", stage="run",
    )  # fmt: skip
    spec = {KEY: {"key_id": str(key_id), "name": line(name, 80)}}
    db.execute(
        conn, "UPDATE tasks SET spec = spec || %s WHERE id = %s", (db.Jsonb(spec), row["id"])
    )
    task = task_ops.require_task(conn, row["id"], lock=True)
    return task, _open_run(conn, task, key_id, line(name, 80))


def claim(conn, task: dict, *, key_id: UUID, name: str) -> tuple[dict, dict]:
    """Start a task given (or sent back) to this key. Starting what it is
    already on answers with the same run."""
    from . import chain  # noqa: PLC0415

    ref = task["ref"]
    a = agent_of(task["spec"])
    if a is None or a["key_id"] != str(key_id):
        who = a["name"] if a else "this app"
        raise PermissionError(
            f"{ref} is not for you ({who} does it); a person gives work in the app"
        )
    if task["status"] == "running":
        run = _live_run(conn, task, key_id)
        if run is not None:
            return task, run
    if task["status"] != "queued":
        raise ValueError(_not_open(task))
    plan = chain.plan_of(conn, task)
    if plan is not None:
        before = [s for s in plan.earlier(task) if s["status"] not in ("done", "cancelled")]
        if before:
            raise ValueError(f"{ref} waits on an earlier step of its plan: {before[0]['title']}")
    return task, _open_run(conn, task, key_id, line(name, 80))


def _not_open(task: dict) -> str:
    ref, s = task["ref"], task["status"]
    if s == "waiting":
        return f"{ref} is waiting on {task.get('waiting_on') or 'a person'}"
    if s == "queued":
        return f"{ref} is not started; start it with work.start"
    return f"{ref} is {s}"


def _working(conn, task: dict, key_id: UUID) -> dict:
    """The live run this key has on ``task``, or why there is none."""
    a = agent_of(task["spec"])
    if a is None or a["key_id"] != str(key_id):
        raise PermissionError(f"{task['ref']} is not yours to report on")
    run = _live_run(conn, task, key_id) if task["status"] == "running" else None
    if run is None:
        raise ValueError(_not_open(task))
    return run


def note(conn, task: dict, *, key_id: UUID, name: str, text: str) -> dict:
    run = _working(conn, task, key_id)
    text = line(text, NOTE_MAX)
    if not text:
        raise ValueError("a note needs a few words")
    n = db.query_one(
        conn,
        "SELECT count(*) AS n FROM checkpoints WHERE run_id = %s AND kind = 'note' AND data ? 'agent'",
        (run["id"],),
    )["n"]
    if n >= NOTES_PER_RUN:
        raise ValueError(f"at most {NOTES_PER_RUN} notes a run; finish it with work.finish")
    return add_checkpoint(conn, kind="note", summary=text, data={"agent": line(name, 80)},
                          run_id=run["id"], task_id=task["id"])  # fmt: skip


def _attach(conn, task: dict, run: dict, key_id: UUID, ids: list[UUID]) -> list[dict]:
    """Files this key saved itself (an ``ok`` call of its own returned them),
    not yet part of other work, become this run's output."""
    if not ids:
        return []
    want = sorted({str(i) for i in ids})
    made = {
        r["aid"]
        for r in db.query(
            conn,
            """
            SELECT DISTINCT output ->> 'artifact_id' AS aid FROM tool_call_log
            WHERE access_key_id = %s AND status = 'ok' AND output ->> 'artifact_id' = ANY(%s)
            """,
            (key_id, want),
        )
    }
    missing = [i for i in want if i not in made]
    if missing:
        raise PermissionError(f"not files you saved: {', '.join(missing[:5])}")
    rows = db.query(
        conn,
        """
        UPDATE artifacts SET task_id = %s, run_id = %s
        WHERE id = ANY(%s::uuid[]) AND (task_id IS NULL OR task_id = %s)
        RETURNING id, title, path
        """,
        (task["id"], run["id"], want, task["id"]),
    )
    if len(rows) != len(want):
        raise ValueError("a file you named is already part of other work")
    return rows


def finish(conn, task: dict, *, key_id: UUID, name: str, summary: str, title: str | None,
           changed: list[str], files: list[UUID]) -> dict:  # fmt: skip
    """Hand in the result: the run succeeds and the review gate is parked for
    a person, whatever the gate policy or any prior says."""
    from . import chain  # noqa: PLC0415

    run = _working(conn, task, key_id)
    name = line(name, 80)
    text = block(summary, SUMMARY_MAX)
    if not text:
        raise ValueError("a result needs a summary")
    items = [x for x in (line(c, CHANGED_ITEM_MAX) for c in changed[:CHANGED_MAX]) if x]
    if items:
        text = block(text + "\n\nChanged:\n" + "\n".join(f"- {x}" for x in items),
                     SUMMARY_MAX + CHANGED_MAX * (CHANGED_ITEM_MAX + 3))  # fmt: skip
    attached = _attach(conn, task, run, key_id, files[:FILES_MAX])
    headline = line(title, TITLE_MAX) if title else ""
    headline = headline or task["title"]
    db.execute(
        conn, "UPDATE runs SET status = 'succeeded', finished_at = now() WHERE id = %s",
        (run["id"],),
    )  # fmt: skip
    payload: dict[str, Any] = {"summary": text, "agent": name}
    if items:
        payload["changed"] = items
    if attached:
        payload["outputs"] = [{"artifact_id": str(a["id"]), "name": a["title"]} for a in attached]
    proposal = gates.park(
        conn,
        task,
        "review",
        kind="insight" if task["kind"] == "research" else "change",
        title=headline[:300],
        body=text,
        payload=payload,
        run_id=run["id"],
        source_app="agent",
        source={"label": name, "detail": f"Run {run['attempt']}"},
        category="review_gate",
    )
    kept = {"result": chain.result_of(headline, text)} if chain.plan_of(conn, task) else {}
    add_checkpoint(
        conn,
        kind="review_requested",
        summary=f"Review requested: {headline}"[:300],
        data={"stage": "review", "agent": name, "proposal_id": str(proposal["id"]), **kept},
        run_id=run["id"],
        task_id=task["id"],
    )
    return proposal
