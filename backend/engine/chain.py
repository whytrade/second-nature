"""The steps of one plan are one piece of work, done in order.

A plan a person accepted (``tasks.apply_plan``) spawns its steps as tasks with
``source = 'plan'`` and ``origin_proposal_id`` = that plan, in plan order
(``seq``). That order is the chain; nothing else is stored:

* a step is claimed only when every earlier step of its plan is done
  (``waits`` in the worker's find and claim); cancelling a step ends the plan
  there (``engine.tasks.cancel`` takes the steps after it along);
* a step runs with what the earlier steps returned (``earlier``: fenced as
  data and capped by ``engine.inputs``) and every file the plan rests on
  (``files``: its steps' ``spec.sources`` and the files it was planned from);
* only the last step's result asks for review. An earlier step's result is
  kept on its run (the ``finished`` checkpoint's ``data.result``) and goes on
  to the next step — unless a written rule asks for it, or the step asks a
  question, is blocked, fails or brings back nothing usable: then it stops
  and asks as a single task does, and the steps after it wait;
* a final result sent back with words re-runs from the step the words name
  (``concerns``), else from the last step.

A task that is not a step of a plan of two steps or more is untouched by all
of this. Reads go through the caller's tenant connection.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .. import db

# The claim's condition: an earlier step of the same plan is not done yet.
_WAITS = """EXISTS (
    SELECT 1 FROM tasks e
    WHERE {t}.source = 'plan' AND e.tenant_id = {t}.tenant_id
      AND e.origin_proposal_id = {t}.origin_proposal_id AND e.source = 'plan'
      AND e.seq < {t}.seq AND e.status NOT IN ('done', 'cancelled'))"""

MAX_RESULT = 4_000  # a step's result as kept on its run


def waits(alias: str = "t") -> str:
    """SQL: the task ``alias`` waits on an earlier step of its plan."""
    return _WAITS.format(t=alias)


@dataclass
class Plan:
    """The steps of one accepted plan, in order (cancelled ones left out)."""

    proposal_id: str
    steps: list[dict]

    def _at(self, task: dict) -> int:
        ids = [str(s["id"]) for s in self.steps]
        return ids.index(str(task["id"]))

    def is_last(self, task: dict) -> bool:
        return self._at(task) == len(self.steps) - 1

    def earlier(self, task: dict) -> list[dict]:
        return self.steps[: self._at(task)]

    def since(self, task: dict) -> list[dict]:
        return self.steps[self._at(task):]

    @property
    def last(self) -> dict:
        return self.steps[-1]


def plan_of(conn, task: dict) -> Plan | None:
    """The plan a task is a step of, or None: a single task, a plan of one
    step, or a step no longer in its plan (cancelled)."""
    if task.get("source") != "plan" or not task.get("origin_proposal_id"):
        return None
    rows = db.query(
        conn,
        """
        SELECT id, seq, title, kind, status, spec, project_id FROM tasks
        WHERE origin_proposal_id = %s AND source = 'plan' AND status <> 'cancelled'
        ORDER BY seq
        """,
        (task["origin_proposal_id"],),
    )
    if len(rows) < 2 or str(task["id"]) not in {str(r["id"]) for r in rows}:
        return None
    return Plan(str(task["origin_proposal_id"]), rows)


def result_of(title: str, text: str) -> dict[str, str]:
    """What a step's run keeps of its result (on its checkpoint)."""
    return {"title": str(title or "")[:300], "text": str(text or "")[:MAX_RESULT]}


def results(conn, task_ids: list) -> dict[str, dict]:
    """task id → ``{title, text}``: the result its newest run that went
    through kept (a step not yet through has none)."""
    if not task_ids:
        return {}
    rows = db.query(
        conn,
        """
        SELECT DISTINCT ON (c.task_id) c.task_id, c.data -> 'result' AS result
        FROM checkpoints c JOIN runs r ON r.id = c.run_id
        WHERE c.task_id = ANY(%s) AND c.data ? 'result' AND r.status = 'succeeded'
        ORDER BY c.task_id, c.seq DESC
        """,
        ([str(i) for i in task_ids],),
    )
    return {str(r["task_id"]): r["result"] for r in rows if isinstance(r["result"], dict)}


def earlier(conn, task: dict) -> list[tuple[str, str]]:
    """(step title, its result) for each step before this one, in order."""
    plan = plan_of(conn, task)
    if plan is None:
        return []
    prior = plan.earlier(task)
    got = results(conn, [s["id"] for s in prior])
    out = []
    for s in prior:
        r = got.get(str(s["id"])) or {}
        text = str(r.get("text") or "").strip() or str(r.get("title") or "").strip()
        if text:
            out.append((s["title"], text))
    return out


def _sources(spec: Any) -> list[str]:
    raw = spec.get("sources") if isinstance(spec, dict) else None
    return [str(x) for x in raw] if isinstance(raw, list) else []


def _wrong(spec: Any) -> set[str]:
    answers = spec.get("answers") if isinstance(spec, dict) else None
    return {
        str(x)
        for a in answers or []
        if isinstance(a, dict)
        for x in a.get("wrong_files") or []
    }


def files(conn, task: dict) -> tuple[list[str], set[str]]:
    """(ids, wrong) for a step: every file its plan rests on — this step's own
    ``spec.sources`` first, then the other steps', then the files the plan was
    planned from — and the files a person said were the wrong ones on any of
    its steps. ``([], set())`` for a single task."""
    plan = plan_of(conn, task)
    if plan is None:
        return [], set()
    ids = _sources(task.get("spec"))
    for s in plan.steps:
        ids += _sources(s["spec"])
    row = db.query_one(conn, "SELECT source FROM proposals WHERE id = %s", (plan.proposal_id,))
    material = ((row or {}).get("source") or {}).get("material") or {}
    for f in (material.get("files") or {}).values() if isinstance(material, dict) else []:
        if isinstance(f, dict):
            ids += [str(a) for a in f.get("artifacts") or []]
    wrong: set[str] = set()
    for s in plan.steps:
        wrong |= _wrong(s["spec"])
    return list(dict.fromkeys(ids)), wrong


# --- a final result sent back -----------------------------------------------------------

_ORDINAL = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
            "fourth": 3, "4th": 3, "fifth": 4, "5th": 4}  # fmt: skip
_NTH = re.compile(r"\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th)\s+step\b", re.I)
_STEP_N = re.compile(r"\bstep\s+(\d)\b", re.I)


def concerns(plan: Plan, note: Any, *, about_files: bool = False) -> dict:
    """The step a final result's send-back words are about: the one they
    name ("the second step", "step 2"), else the one whose title shares more
    of their words than any other; a send-back about which files were used
    concerns every step, so the first. The last step when it cannot be told."""
    from .choose import keys_of  # noqa: PLC0415

    if about_files:
        return plan.steps[0]
    text = note if isinstance(note, str) else ""
    m = _NTH.search(text)
    n = _ORDINAL[m.group(1).lower()] if m else None
    if n is None and (m := _STEP_N.search(text)):
        n = int(m.group(1)) - 1
    if n is not None and 0 <= n < len(plan.steps):
        return plan.steps[n]
    said, _ = keys_of(text)
    if not said:
        return plan.last
    shared = [len(said & keys_of(str(s["title"]))[0]) for s in plan.steps]
    best = max(shared)
    if best and shared.count(best) == 1:
        return plan.steps[shared.index(best)]
    return plan.last


# --- what learning reads ------------------------------------------------------------------


def words(conn, plan_ids: list) -> dict[str, dict]:
    """plan id → ``{title, steps}`` for plans of two steps or more: what the
    piece of work is called (its project's name) and its steps' titles."""
    if not plan_ids:
        return {}
    rows = db.query(
        conn,
        """
        SELECT t.origin_proposal_id AS plan, min(p.name) AS name,
            array_agg(t.title ORDER BY t.seq) AS titles
        FROM tasks t JOIN projects p ON p.id = t.project_id
        WHERE t.origin_proposal_id = ANY(%s) AND t.source = 'plan' AND t.status <> 'cancelled'
        GROUP BY t.origin_proposal_id HAVING count(*) >= 2
        """,
        ([str(i) for i in plan_ids],),
    )
    return {str(r["plan"]): {"title": r["name"], "steps": list(r["titles"])} for r in rows}


def with_plan(conn, rows: list[dict]) -> list[dict]:
    """Each row (a task, or a proposal joined to its task: ``source``,
    ``origin_proposal_id``) with ``plan`` set when it is a step of a plan of
    two steps or more."""
    ids = {str(r["origin_proposal_id"]) for r in rows
           if r.get("source") == "plan" and r.get("origin_proposal_id")}  # fmt: skip
    got = words(conn, sorted(ids))
    return [
        {**r, "plan": got[str(r["origin_proposal_id"])]}
        if r.get("source") == "plan" and str(r.get("origin_proposal_id")) in got
        else r
        for r in rows
    ]
