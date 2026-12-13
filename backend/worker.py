"""Agent runner.

``tick(max_runs)`` finds queued tasks across tenants (the one cross-tenant
query, via ``admin_conn``) and executes each under ``tenant_conn`` with a
system ``Session``. Each step that should be visible commits on its own short
transaction, so a polling UI sees checkpoints land as they happen:

  claim + gates + ``started``  →  executor (+ ``tool``/``artifact``/``spend``)
  →  review gate (proposal, or auto-done)  |  question  |  blocked  |  failed

The steps of one plan run in order (``engine.chain``): a step is a candidate
only once every earlier step of its plan is done; an earlier step's result
goes on to the next step instead of asking for review, and one that brings
back nothing usable stops the plan there with a blocker saying what is
missing.

Executors by spec: ``{"tool": …, "args": …}`` → ``tools.call``;
``{"instructions": …}`` → ``research_ai`` for research tasks (if installed),
else ``runner_ai``. An instructions run gets the skill that covers its kind of
job (``priors.skill_for``), named in its ``started`` checkpoint and passed to
the executor as ``run["skill"]``. ``start_inline()`` runs the loop on a
daemon thread inside the API process (``WORKER_INLINE=1``): a ``Dispatcher``
runs up to ``WORKER_CONCURRENCY`` tasks at once, each on its own thread and
its own tenant connection (the claim still decides who runs a task; steps of
one plan still wait for the steps before them). ``tick()`` is the same work
one task at a time (tests, the dev tick).

A run also gets the skill a person accepted for its kind of job, if one
matches (``engine.learn.match``): ``run["learned"]``, named on the task
("Used: …"). Learning one from a person's session is a chain of steps the
loop takes on a thread of its own while any is wanted (``learn_tick``).

A run whose worker stopped mid-way (the app restarted) is found by
``recover_interrupted``: started once again, or — interrupted a second
time, or it could have sent something — stopped with a blocker that says so.
"""

from __future__ import annotations

import importlib
import logging
import os
import secrets
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from . import db, engine, git_sources, packs, tools
from .config import settings
from .engine import asks, chain, gates, outside
from .engine import tasks as task_ops
from .engine.projects import owner_name
from .llm import LLMError
from .session import Session
from .tools.registry import GATED_EFFECTS

log = logging.getLogger(__name__)

# host:pid:boot — the boot part tells this process from an earlier one that had the same pid
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(3)}"
INTERVAL_SECONDS = 2.0
RECOVER_EVERY_SECONDS = 30.0
PULL_EVERY_SECONDS = 30.0  # how often wanted pulls are looked for (a new source's first, one cut off)
SWEEP_EVERY_SECONDS = 3600.0  # how often expired sign-ins and links are deleted
DRAIN_SECONDS = 5.0  # on stop, how long runs in flight may take to finish

# Set while the worker stops: a run that fails then is not settled (the
# failure may be the stop itself); it stays `running` for recover_interrupted.
_stopping = threading.Event()

_tools_loaded = False


def _ensure_tools() -> None:
    global _tools_loaded
    if not _tools_loaded:
        tools.load_all()
        _tools_loaded = True


# --- finding work -----------------------------------------------------------------


def _find_row(
    exclude: list[UUID],
    skip_tenants: list[UUID] | None = None,
    *,
    later_projects: list[UUID] | None = None,
    skip_plans: list[UUID] | None = None,
) -> dict | None:
    """A CANDIDATE: the oldest queued, non-deferred task without an active run
    and not waiting on an earlier step of its plan (any tenant except
    ``skip_tenants``; no step of a plan in ``skip_plans``; a project in
    ``later_projects`` only when nothing else is waiting). Only a candidate —
    the claim itself is the conditional ``UPDATE … WHERE status = 'queued'``
    in ``process``."""
    with db.admin_conn() as conn:
        return db.query_one(
            conn,
            f"""
            SELECT t.id, t.tenant_id, t.project_id, t.source, t.origin_proposal_id FROM tasks t
            WHERE t.status = 'queued'
              AND NOT coalesce(t.spec -> 'deferred' = 'true'::jsonb, false)
              AND NOT (t.id = ANY(%s))
              AND NOT (t.tenant_id = ANY(%s))
              AND NOT (t.source = 'plan' AND t.origin_proposal_id = ANY(%s))
              AND NOT EXISTS (
                  SELECT 1 FROM runs r WHERE r.tenant_id = t.tenant_id AND r.task_id = t.id
                    AND r.status IN ('queued', 'running'))
              AND NOT {chain.waits("t")}
              AND NOT {outside.held("t")}
            ORDER BY (t.project_id = ANY(%s)), t.created_at, t.seq
            FOR UPDATE OF t SKIP LOCKED
            LIMIT 1
            """,
            (exclude, skip_tenants or [], skip_plans or [], later_projects or []),
        )


def _find(exclude: list[UUID], skip_tenants: list[UUID] | None = None) -> tuple[UUID, UUID] | None:
    row = _find_row(exclude, skip_tenants)
    return (row["id"], row["tenant_id"]) if row else None


def _process_safely(tenant_id: UUID, task_id: UUID) -> bool:
    """``process`` one task; a crash in its claim or gates parks it behind a
    blocker instead of stopping the loop. True when the task was taken."""
    try:
        return process(tenant_id, task_id)
    except Exception as e:  # noqa: BLE001 — one bad task never stops the loop
        if _stopping.is_set():
            log.info("worker: task %s stopped with the worker", task_id)
            return False
        log.exception("worker: task %s crashed the runner", task_id)
        _record_crash(tenant_id, task_id, e)
        return True


def tick(max_runs: int = 10) -> int:
    """Process up to ``max_runs`` queued tasks, one at a time. Returns how many
    were processed. Round-robin across tenants: within a round each tenant
    gets one task (its oldest), so one tenant's backlog cannot starve the others."""
    _ensure_tools()
    ran, seen, served = 0, [], []
    while ran < max_runs:
        found = _find(seen, served)
        if found is None and served:
            served = []  # every tenant with work had its turn: next round
            found = _find(seen, served)
        if found is None:
            break
        task_id, tenant_id = found
        seen.append(task_id)
        served.append(tenant_id)
        if _process_safely(tenant_id, task_id):
            ran += 1
    return ran


# --- several at once ----------------------------------------------------------------


class Dispatcher:
    """Runs up to ``size`` tasks at once, each on its own daemon thread with
    its own tenant connection (``process`` opens it from the task's tenant).

    What keeps this safe is unchanged from one-at-a-time: the claim
    (``UPDATE … WHERE status = 'queued'``) lets exactly one thread take a
    task, and a step of a plan is claimed only once the steps before it are
    done. On top of that a task, or a step of a plan, already running here is
    never picked again. Picking order: a tenant with nothing running here
    first, then a project with nothing running here, then the oldest."""

    def __init__(self, size: int | None = None):
        self.size = max(1, size or settings.worker_concurrency)
        self.wake = threading.Event()  # set when a run finishes: a slot is free
        self._lock = threading.Lock()
        self._busy: dict[UUID, dict] = {}  # task id → its candidate row

    def busy(self) -> int:
        with self._lock:
            return len(self._busy)

    def _pick(self) -> dict | None:
        with self._lock:
            rows = list(self._busy.values())
        ids = [r["id"] for r in rows]
        tenants = list({r["tenant_id"] for r in rows})
        projects = list({r["project_id"] for r in rows})
        plans = list({r["origin_proposal_id"] for r in rows
                      if r["source"] == "plan" and r["origin_proposal_id"]})  # fmt: skip
        return _find_row(ids, tenants, later_projects=projects, skip_plans=plans) or (
            _find_row(ids, later_projects=projects, skip_plans=plans) if tenants else None
        )

    def fill(self) -> int:
        """Start candidates until every slot is taken or none is left. Returns
        how many started."""
        _ensure_tools()
        started = 0
        while not _stopping.is_set() and self.busy() < self.size:
            row = self._pick()
            if row is None:
                break
            with self._lock:
                self._busy[row["id"]] = row
            threading.Thread(
                target=self._run, args=(row["tenant_id"], row["id"]),
                name=f"sn-run-{str(row['id'])[:8]}", daemon=True,
            ).start()  # fmt: skip
            started += 1
        return started

    def _run(self, tenant_id: UUID, task_id: UUID) -> None:
        try:
            _process_safely(tenant_id, task_id)
        except Exception:  # noqa: BLE001 — never let a run thread die loudly
            log.exception("worker: task %s could not be recorded", task_id)
        finally:
            with self._lock:
                self._busy.pop(task_id, None)
            self.wake.set()

    def drain(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the runs in flight. True if none is left."""
        deadline = time.monotonic() + timeout
        while self.busy() and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.busy() == 0


# --- runs a stopped worker left behind ------------------------------------------------

INTERRUPTED = "interrupted: the app stopped while this ran"


def _claimer_gone(claimed_by: str | None) -> bool:
    """A run claimed on THIS computer by a worker process that is not running
    any more (this pid in an earlier life counts as gone). A run claimed on
    another computer is left to it (and to the stale check)."""
    if not claimed_by or claimed_by == WORKER_ID:
        return False
    host, _, rest = claimed_by.partition(":")
    if host != socket.gethostname():
        return False
    try:
        pid = int(rest.split(":", 1)[0])
    except ValueError:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:  # exists, not ours to signal: alive
        return False
    return False


def _safe_to_repeat(conn, task: dict) -> bool:
    """Whether running the task again cannot repeat something that left the
    system: no tool, or a tool whose effect is not gated (send/spend/…)."""
    name = (task.get("spec") or {}).get("tool")
    if not name:
        return True
    try:
        return tools.get(name, conn).effect not in GATED_EFFECTS
    except tools.ToolNotFound:
        return True  # it will stop on its own, saying the tool is missing


def _recover(tenant_id: UUID, task_id: UUID, run_id: UUID) -> bool:
    session = Session.system(tenant_id)
    with db.tenant_conn(session) as conn:
        task = task_ops.get_task(conn, task_id, lock=True)
        run = db.query_one(
            conn, "SELECT * FROM runs WHERE id = %s AND status = 'running' FOR UPDATE", (run_id,)
        )
        if run is None:
            return False
        if task is None or task["status"] != "running":
            _finish_run(conn, run, "cancelled", INTERRUPTED)  # the task moved on meanwhile
            return True
        before = db.query_one(
            conn,
            "SELECT count(*) AS n FROM runs WHERE task_id = %s AND id <> %s AND error = %s",
            (task_id, run_id, INTERRUPTED),
        )["n"]
        if before == 0 and _safe_to_repeat(conn, task):
            _finish_run(conn, run, "failed", INTERRUPTED)
            engine.add_checkpoint(
                conn, kind="note", summary="Interrupted by a restart; starting again",
                data={"interrupted": True, "attempt": run["attempt"]},
                run_id=run_id, task_id=task_id,
            )  # fmt: skip
            db.execute(conn, "UPDATE tasks SET status = 'queued', waiting_on = NULL WHERE id = %s",
                       (task_id,))  # fmt: skip
        else:
            said = ("the app stopped while it ran" if before
                    else "the app stopped while it ran; it may have gone out")  # fmt: skip
            _stop(conn, task, run, said, err=INTERRUPTED)
    return True


def recover_interrupted() -> int:
    """Runs left ``running`` by a worker on this computer that has stopped (a
    restart): each one's task starts again, once; interrupted a second time,
    or when its tool may already have sent something, it stops with a blocker
    instead. Never left hanging as running. Returns how many were found."""
    with db.admin_conn() as conn:
        rows = db.query(
            conn, "SELECT id, tenant_id, task_id, claimed_by FROM runs WHERE status = 'running'"
        )
    n = 0
    for r in rows:
        if not _claimer_gone(r["claimed_by"]):
            continue
        try:
            n += _recover(r["tenant_id"], r["task_id"], r["id"])
        except Exception:  # noqa: BLE001 — one bad row never stops the sweep
            log.exception("worker: could not recover run %s", r["id"])
    if n:
        log.info("worker: %d interrupted run(s) recovered", n)
    return n


def _record_crash(tenant_id: UUID, task_id: UUID, e: Exception) -> None:
    """The claim/gate step itself raised (its txn rolled back, so the task is
    still queued): park it behind a blocker instead of retrying every tick."""
    try:
        session = Session.system(tenant_id)
        with db.tenant_conn(session) as conn:
            task = task_ops.get_task(conn, task_id, lock=True)
            if task is None or task["status"] != "queued":
                return
            err = f"{type(e).__name__}: {e}"[:500]
            said = plain_failure(e)
            who = owner_name(conn)
            engine.add_checkpoint(
                conn, kind="failed", summary=f"Stopped: {said}"[:300], data={"error": err},
                task_id=task_id,
            )  # fmt: skip
            task_ops.supersede_pending(conn, task_id, kinds=("blocker",))
            engine.create_proposal(
                conn,
                kind="blocker",
                title=f"{task['title']}: could not start"[:200],
                body="Accept to try again; dismiss to drop it.",
                payload={"error": err},
                project_id=task["project_id"],
                milestone_id=task["milestone_id"],
                task_id=task_id,
                waiting_on=who,
                source_app="worker",
                source={"label": task["ref"]},
                category="failure",
            )
            task_ops.wait(conn, task_id, waiting_on=who)
    except Exception:  # noqa: BLE001
        log.exception("worker: could not record crash for task %s", task_id)


# --- one task -----------------------------------------------------------------------


@dataclass
class Outcome:
    title: str = ""
    summary: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    proposal_id: Any = None  # an executor-raised proposal (e.g. research insight)
    question: dict | None = None


def process(tenant_id: UUID, task_id: UUID) -> bool:
    session = Session.system(tenant_id)
    with db.tenant_conn(session) as conn:
        task = db.query_one(
            conn,
            f"""
            UPDATE tasks t SET status = 'running'
            WHERE t.id = %s AND t.status = 'queued'
              AND NOT coalesce(t.spec -> 'deferred' = 'true'::jsonb, false)
              AND NOT {chain.waits("t")}
              AND NOT {outside.held("t")}
            RETURNING *
            """,
            (task_id,),
        )
        if task is None:
            return False  # someone else claimed it
        task = task_ops.require_task(conn, task_id)
        run = _gates_then_start(conn, task)
        if run is not None:
            # a gate passed by a confirmed prior may have set the args: run what is stored
            task = task_ops.require_task(conn, task_id)
    if run is None:
        return True  # parked at a gate
    try:  # the project's repositories, as they are now: pulled when used, never on a clock
        git_sources.refresh(tenant_id, task.get("project_id"))
    except Exception:  # noqa: BLE001 — the work goes ahead on the copy already here
        log.exception("worker: git sources of task %s", task_id)
    _execute_and_settle(session, task, run)
    return True


def _passed(task: dict, stage: str) -> bool:
    return stage in ((task.get("spec") or {}).get("gates_passed") or [])


def _prior_args(conn, task: dict, *, confirmed_only: bool) -> tuple[dict, str, list[dict]]:
    """(spec, title, priors_used chips) with hard priors applied to the
    task's tool args — the same door the planner uses. Unchanged for a task
    without a tool."""
    from .engine.retitle import retitle  # noqa: PLC0415
    from .priors.apply import apply_hard  # noqa: PLC0415

    spec = dict(task["spec"] or {})
    tool, args = spec.get("tool"), spec.get("args")
    if not tool or not isinstance(args, dict):
        return spec, task["title"], []
    new, used = apply_hard(conn, tool, dict(args), gates.scopes_for(task),
                           confirmed_only=confirmed_only)  # fmt: skip
    if new == args:
        return spec, task["title"], []
    labels = {
        str(r["id"]): r["label"]
        for r in db.query(conn, "SELECT id, label FROM facet_fields WHERE id = ANY(%s)",
                          (list(used),))  # fmt: skip
    }
    chips = [{"field_id": fid, "facet": r.facet, "field": r.field, "value": r.value,
              "trust": r.trust, "label": labels.get(fid) or f"{r.facet}.{r.field}"}
             for fid, r in used.items()]  # fmt: skip
    return {**spec, "args": new}, retitle(task["title"], args, new)[:300], chips


def _gates_then_start(conn, task: dict) -> dict | None:
    spec = task["spec"] or {}
    if task["stage"] == "plan" and not _passed(task, "plan"):
        g = gates.needs_human(conn, task, "plan")
        if spec.get("sent_back") and not g.human:
            # a person sent this back: they see its args again, whatever a prior says
            g = gates.Gate("plan", True, reason="sent back")
        if g.human:
            # The plan gate PROPOSES the args: hard priors (derived ones too — a
            # person accepts or edits them here) shape the proposal, not the task.
            proposed, title, chips = _prior_args(conn, task, confirmed_only=False)
            sent_back = spec.get("sent_back")
            gates.park(
                conn,
                task,
                "plan",
                kind="plan",
                title=(f"Start {task['ref']} again (you sent it back): {title}?" if sent_back
                       else f"Start {task['ref']}: {title}?"),  # fmt: skip
                body=task["description"] or "",
                payload={
                    "task": {
                        "title": title,
                        "kind": task["kind"],
                        "description": task["description"],
                        "spec": proposed,
                    }
                },
                priors_used=chips,
            )
            return None
        # No person will see these args: only CONFIRMED priors may change them.
        spec, title, chips = _prior_args(conn, task, confirmed_only=True)
        if chips:
            db.execute(conn, "UPDATE tasks SET spec = %s, title = %s WHERE id = %s",
                       (db.Jsonb(spec), title, task["id"]))  # fmt: skip
            task = {**task, "spec": spec, "title": title}
        gates.record_auto(conn, task, g, args_from=chips, args=(spec or {}).get("args"))
    tool = spec.get("tool")
    if not _passed(task, "run"):
        g = gates.needs_human(conn, task, "run", tool)
        if g.human:
            gates.park(
                conn,
                task,
                "run",
                kind="change",
                title=f"Run {tool or task['title']} for {task['ref']}?",
                body=f"{task['title']}. {g.reason}.",
                payload={"tool": tool, "args": spec.get("args") or {}}
                if tool
                else {"instructions": spec.get("instructions")},
            )
            return None
        gates.record_auto(conn, task, g)
    attempt = db.query_one(
        conn,
        "SELECT coalesce(max(attempt), 0) + 1 AS n FROM runs WHERE task_id = %s",
        (task["id"],),
    )["n"]
    run = db.query_one(
        conn,
        """
        INSERT INTO runs (tenant_id, task_id, attempt, status, stage, started_at, claimed_by)
        VALUES (%s, %s, %s, 'running', 'run', now(), %s) RETURNING *
        """,
        (conn.tenant_id, task["id"], attempt, WORKER_ID),
    )
    db.execute(conn, "UPDATE tasks SET stage = 'run' WHERE id = %s", (task["id"],))
    plan = chain.plan_of(conn, task)
    if plan is not None and not plan.is_last(task):
        run = {**run, "step": True}  # an earlier step: what it returns goes to the next one
    what = f"{tool}" if tool else ("research" if task["kind"] == "research" else "instructions")
    skill = None if tool else _skill_for(conn, task)
    data: dict[str, Any] = {"attempt": attempt, "tool": tool}
    if skill is not None:
        # the run records which skill shaped it: a person sending this result
        # back counts against that skill (backend/priors/skills.py)
        data["skill"] = skill["field_id"]
        run = {**run, "skill": skill}
    learned = None if tool else _learned_for(conn, task)
    if learned is not None:
        # a skill the person accepted for this kind of job (backend/engine/learn.py)
        data["learned"] = learned["id"]
        run = {**run, "learned": learned}
    engine.add_checkpoint(
        conn,
        kind="started",
        summary=f"Started run {attempt}: {what}",
        data=data,
        run_id=run["id"],
        task_id=task["id"],
    )
    if learned is not None:
        from .engine import learn  # noqa: PLC0415

        learn.note_use(conn, learned, task, run["id"])  # "Used: …" on the task
    return run


def _learned_for(conn, task: dict) -> dict | None:
    """The skill a person accepted for this kind of job, if one matches. Soft
    guidance for the model that makes the draft; it never touches a gate. A
    hiccup never stops a run (savepoint)."""
    from .engine import learn  # noqa: PLC0415

    try:
        with conn.raw.transaction():
            return learn.match(conn, task)
    except Exception:  # noqa: BLE001
        log.exception("worker: learned skill lookup failed for task %s", task["id"])
        return None


def _skill_for(conn, task: dict) -> dict | None:
    """How this kind of job was done here before, if a skill covers it. Soft
    guidance for the model that makes the draft; it never touches a gate. A
    priors hiccup never stops a run (savepoint)."""
    from . import priors  # noqa: PLC0415

    try:
        with conn.raw.transaction():
            return priors.skill_for(conn, task)
    except Exception:  # noqa: BLE001
        log.exception("worker: skill lookup failed for task %s", task["id"])
        return None


def _execute_and_settle(session: Session, task: dict, run: dict) -> None:
    try:
        with db.tenant_conn(session) as conn:
            outcome = execute(conn, session, task, run)
            _account(conn, task, run)
            _settle(conn, session, task, run, outcome)
    except Exception as e:  # noqa: BLE001 — every failure becomes a blocker
        if _stopping.is_set():
            # the worker is stopping: this failure may be the stop itself. The
            # run stays `running` and is recovered when the app starts again.
            log.info("worker: run %s left for the next start", run["id"])
            return
        blocked = _as_blocked(e)  # engine.Blocked itself, or a person-must-act failure
        with db.tenant_conn(session) as conn:
            _account(conn, task, run)
            if blocked is not None:
                _block(conn, task, run, blocked)
            else:
                log.info("worker: run %s failed: %s", run["id"], e)
                _fail(conn, task, run, e)


# --- executors ------------------------------------------------------------------------


def execute(conn, session: Session, task: dict, run: dict) -> Outcome:
    spec = task["spec"] or {}
    # Questions the task carries (code-written, e.g. by a first offer) come
    # first, one at a time; the work starts when none is left to ask.
    question = asks.next_question(conn, task)
    if question is not None:
        return Outcome(question=question)
    if spec.get("tool"):
        return _run_tool(conn, session, task, run, spec["tool"], spec.get("args") or {})
    if task["kind"] == "research" or spec.get("research"):
        return _run_research(conn, session, task, run)
    return _run_generic(conn, session, task, run)


def _tool_available(conn, name: str) -> bool:
    if name.startswith("_"):
        return settings.app_env == "test"  # test fixtures only
    return name in set(packs.all_tools_for(conn))


def _check_deps(reg) -> None:
    get = getattr(packs, "get", None)
    if get is None:
        return
    try:
        info = get(reg.pack)
    except Exception:  # noqa: BLE001 — unknown pack: nothing to check
        return
    for dep in getattr(info, "system_deps", None) or []:
        if shutil.which(dep) is None:
            raise engine.Blocked(f"Needs {dep} installed on the server", needs=dep)


def _written_by_a_model(task: dict) -> bool:
    """A step a planner wrote (a person accepted the plan, not each arg)."""
    return task.get("source") == "plan"


def _from_files_instead(conn, session, task: dict, run: dict, name: str, why: str) -> Outcome:
    """A planned step that cannot run as written (its args name what it needs
    instead of giving it, or leave its text to fill in) is done the way any
    request is: from the person's files, as a result they review. The step
    keeps its words; it loses the tool call, so a send-back re-runs it with
    the person's note instead of re-running the same args."""
    spec = {k: v for k, v in (task["spec"] or {}).items() if k not in ("tool", "args")}
    spec["instructions"] = ". ".join(
        x.strip().rstrip(".") for x in (task["title"], task.get("description") or "") if x and x.strip()
    )
    spec["was_tool"] = name
    db.execute(conn, "UPDATE tasks SET spec = %s WHERE id = %s", (db.Jsonb(spec), task["id"]))
    engine.add_checkpoint(
        conn,
        kind="note",
        summary=f"Done from your files instead: the step {why}"[:300],
        data={"tool": name, "args": (task["spec"] or {}).get("args"), "instead": True},
        run_id=run["id"],
        task_id=task["id"],
    )
    return _run_generic(conn, session, {**task, "spec": spec}, run)


def _run_tool(conn, session, task, run, name: str, args: dict) -> Outcome:
    from .engine import args as step_args  # noqa: PLC0415

    try:
        reg = tools.get(name, conn)
    except tools.ToolNotFound:
        raise engine.Blocked(f"Tool {name} is not installed", needs=name) from None
    if not _tool_available(conn, name):
        raise engine.Blocked(f"Tool {name} needs its pack installed", needs=reg.pack)
    _check_deps(reg)
    args, readings = step_args.resolve(conn, reg.input_model, args, task)
    if readings:
        engine.add_checkpoint(
            conn, kind="note", summary=("Read " + "; ".join(readings))[:300],
            data={"tool": name, "args": args, "readings": readings},
            run_id=run["id"], task_id=task["id"],
        )  # fmt: skip
    gaps = [] if reg.linked else step_args.gaps(args)
    if gaps and _written_by_a_model(task):
        return _from_files_instead(conn, session, task, run, name,
                                   f"left its text to fill in ({gaps[0]})")  # fmt: skip
    try:
        out = tools.call(name, args, conn=conn, session=session, run_id=run["id"],
                         task_id=task["id"])  # fmt: skip
    except tools.ToolValidationError:
        if not _written_by_a_model(task):
            raise
        return _from_files_instead(conn, session, task, run, name,
                                   "was given something it cannot use")  # fmt: skip
    data = out.model_dump(mode="json")
    # A linked tool's output is an outside server's text: it stays in the
    # payload and never becomes part of a title or a journal summary.
    facts = "" if reg.linked else _facts(data)
    # One `tool` line per tool run: the tool's own factual checkpoint wins;
    # the worker only writes one when the tool reported nothing.
    if not db.query_one(
        conn,
        "SELECT 1 AS x FROM checkpoints WHERE run_id = %s AND kind = 'tool'",
        (run["id"],),
    ):
        engine.add_checkpoint(
            conn,
            kind="tool",
            summary=f"{name}: {facts}" if facts else f"Ran {name}",
            data={"tool": name, "args": args, "output": data},
            run_id=run["id"],
            task_id=task["id"],
        )
    art = data.get("artifact_id")
    if art and not db.query_one(
        conn,
        "SELECT 1 AS x FROM checkpoints WHERE run_id = %s AND kind = 'artifact'",
        (run["id"],),
    ):
        engine.add_checkpoint(
            conn,
            kind="artifact",
            summary=f"Artifact: {data.get('output_path') or art}",
            data={"artifact_id": art, "path": data.get("output_path")},
            run_id=run["id"],
            task_id=task["id"],
        )
    if isinstance(data.get("question"), dict):
        return Outcome(question=data["question"])
    return Outcome(
        title=f"{task['title']} — {facts}" if facts else f"{task['title']} — {name} ran",
        summary=facts,
        payload={"tool": name, "args": args, "output": data},
    )


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _facts(d: dict) -> str:
    """A short, checkable line from a tool's output (dimensions, length, size…)."""
    parts = []
    if d.get("width") and d.get("height"):
        parts.append(f"{d['width']}×{d['height']}")
    if d.get("codec"):
        parts.append(str(d["codec"]))
    if d.get("format"):
        parts.append(str(d["format"]))
    if d.get("duration_s"):
        parts.append(f"{float(d['duration_s']):.1f}s")
    if d.get("bytes"):
        parts.append(_human_bytes(int(d["bytes"])))
    if d.get("output_path"):
        parts.append(str(d["output_path"]).rsplit("/", 1)[-1])
    if not parts:
        for k, v in d.items():
            if k == "id" or k.endswith("_id") or isinstance(v, bool):
                continue
            if isinstance(v, (str, int, float)) and len(parts) < 3:
                parts.append(f"{k} {str(v)[:40]}")
    return ", ".join(parts)


def _research_app():
    try:
        mod = importlib.import_module("backend.research_ai")
    except ImportError:
        return None
    return getattr(mod, "run", None)


def _run_research(conn, session, task, run) -> Outcome:
    fn = _research_app()
    if fn is not None:
        ctx = tools.ToolContext(
            conn=conn, session=session, tool="research_ai", run_id=run["id"], task_id=task["id"]
        )
        try:
            res = fn(conn, session, task, run, ctx)
        except NotImplementedError:
            res = None
        if isinstance(res, dict):
            if isinstance(res.get("question"), dict):
                return Outcome(question=res["question"])
            pid = res.get("proposal_id")
            summary = str(res.get("summary") or "")
            payload: dict[str, Any] = {"finding": summary}
            for k in ("files", "used", "chosen", "missing"):  # an earlier step's own result
                if k in res:
                    payload[k] = res[k]
            return Outcome(
                title=str(res.get("title") or summary or f"Research: {task['title']}")[:160],
                summary=summary,
                payload=payload,
                proposal_id=pid,
            )
    return _run_generic(conn, session, task, run)


def _run_generic(conn, session, task, run) -> Outcome:
    from . import runner_ai  # noqa: PLC0415

    res = runner_ai.run(conn, session, task, run)
    if res.get("question"):
        return Outcome(question=res["question"])
    payload = {"summary": res.get("summary", "")}
    for k in ("form", "files", "used", "chosen", "problems", "missing"):
        # what the result is (engine/forms.py: email, document, answer, table, diff);
        # which of the person's files it rests on, and the line saying so ("From …");
        # what code found still wrong with the draft, in plain words; what an
        # earlier step of a plan could not be done without
        if k in res:
            payload[k] = res[k]
    if task["kind"] == "research":
        payload["finding"] = res.get("summary", "")
    return Outcome(title=res.get("title", ""), summary=res.get("summary", ""), payload=payload)


# --- accounting -------------------------------------------------------------------------


def _account(conn, task: dict, run: dict) -> None:
    """Roll this run's llm_calls up onto the run and (by delta) the task, and
    write a ``spend`` checkpoint when anything was spent."""
    tot = db.query_one(
        conn,
        """
        SELECT coalesce(sum(tokens_in), 0)::int AS tin, coalesce(sum(tokens_out), 0)::int AS tout,
               coalesce(sum(cost_micros), 0)::bigint AS cost
        FROM llm_calls WHERE run_id = %s
        """,
        (run["id"],),
    )
    prev = db.query_one(
        conn, "SELECT tokens_in, tokens_out, cost_micros FROM runs WHERE id = %s", (run["id"],)
    )
    if prev is None:
        return
    d_in = tot["tin"] - prev["tokens_in"]
    d_out = tot["tout"] - prev["tokens_out"]
    d_cost = tot["cost"] - prev["cost_micros"]
    if not (d_in or d_out or d_cost):
        return
    db.execute(
        conn,
        "UPDATE runs SET tokens_in = %s, tokens_out = %s, cost_micros = %s WHERE id = %s",
        (tot["tin"], tot["tout"], tot["cost"], run["id"]),
    )
    db.execute(
        conn,
        """
        UPDATE tasks SET tokens_in = tokens_in + %s, tokens_out = tokens_out + %s,
            cost_micros = cost_micros + %s WHERE id = %s
        """,
        (d_in, d_out, d_cost, task["id"]),
    )
    engine.add_checkpoint(
        conn,
        kind="spend",
        summary=f"{d_in + d_out} tokens (${d_cost / 1_000_000:.4f})",
        data={"tokens_in": d_in, "tokens_out": d_out, "cost_micros": d_cost},
        run_id=run["id"],
        task_id=task["id"],
    )


# --- settling a run -----------------------------------------------------------------------


def _finish_run(conn, run: dict, status: str, error: str | None = None) -> None:
    db.execute(
        conn,
        "UPDATE runs SET status = %s, finished_at = now(), error = %s WHERE id = %s",
        (status, error, run["id"]),
    )


def _still_current(conn, task: dict, run: dict) -> bool:
    """Lock task + run (FOR UPDATE) and say whether this run may still settle
    the task: the task is ``running`` and this run is its live running run.
    Otherwise (cancelled, retried, superseded while the run was in flight) the
    late outcome is dropped: the run is closed as cancelled, no proposal is
    raised and the task is left as the person left it."""
    t = db.query_one(conn, "SELECT status FROM tasks WHERE id = %s FOR UPDATE", (task["id"],))
    r = db.query_one(conn, "SELECT status FROM runs WHERE id = %s FOR UPDATE", (run["id"],))
    live = db.query_one(
        conn,
        """
        SELECT id FROM runs WHERE task_id = %s AND status = 'running'
        ORDER BY attempt DESC LIMIT 1
        """,
        (task["id"],),
    )
    if t and r and t["status"] == "running" and r["status"] == "running" and live:
        if live["id"] == run["id"]:
            return True
    if r is not None and r["status"] in ("queued", "running"):
        _finish_run(conn, run, "cancelled", "superseded: the task changed while this run was in flight")
    engine.add_checkpoint(
        conn,
        kind="note",
        summary=f"Run {run['attempt']} result dropped: the task was "
        f"{(t or {}).get('status', 'gone')} by the time it finished",
        data={"dropped": True, "attempt": run["attempt"]},
        run_id=run["id"],
        task_id=task["id"],
    )
    return False


def _settle(conn, session, task: dict, run: dict, outcome: Outcome) -> None:
    if not _still_current(conn, task, run):
        return
    task = task_ops.require_task(conn, task["id"])
    if outcome.question:
        _ask(conn, task, run, outcome.question)
        return
    plan = chain.plan_of(conn, task)
    step = plan is not None and not plan.is_last(task)  # an earlier step of a plan
    if step:
        missing = _nothing_usable(task, outcome)
        if missing:
            # the next step would run on nothing: the plan stops here and says why
            _stop(conn, task, run, missing, err=missing)
            return
    _finish_run(conn, run, "succeeded")
    title = outcome.title or f"{task['title']} — done"
    # a step of a plan keeps its result on its run: the next step is given it
    kept = {"result": chain.result_of(title, outcome.summary)} if plan is not None else {}
    g = gates.needs_human(conn, task, "review")
    if g.human and step and g.rule is None:
        # the person reviews the plan's outcome once, at its last step; only a
        # rule they wrote asks for an earlier step's result
        g = gates.Gate("review", False, reason="reviewed with the plan's last step")
        if outcome.proposal_id:  # not raised for an earlier step; never left waiting
            task_ops.supersede_pending(conn, task["id"], kinds=("insight", "change"))
    if g.human:
        if outcome.proposal_id:
            parked = gates.attach_review(conn, task, outcome.proposal_id, run_id=run["id"])
        else:
            kind = "insight" if task["kind"] == "research" else "change"
            parked = gates.park(
                conn,
                task,
                "review",
                kind=kind,
                title=title[:300],
                body=outcome.summary,
                payload=outcome.payload,
                run_id=run["id"],
                source_app="worker",
                source={"label": task["ref"], "detail": f"Run {run['attempt']}"},
                category="review_gate",
            )
        engine.add_checkpoint(
            conn,
            kind="review_requested",
            summary=f"Review requested: {title}"[:300],
            data={"stage": "review", **kept},
            run_id=run["id"],
            task_id=task["id"],
        )
        if parked is not None:
            # A CONFIRMED reviewer prior for this scope hands the gate over
            # (receipt: a `delegated` checkpoint naming the prior).
            from .engine import delegate  # noqa: PLC0415

            delegate.maybe_auto(conn, session, parked["id"])
        return
    gates.record_auto(conn, task, g, run_id=run["id"])
    # (an earlier step's result is kept on its run and goes to the next step, nowhere else)
    if outcome.proposal_id and not step:
        # the executor raised its result as a proposal (research_ai's insight)
        # and no person reviews it: apply it, or it would wait in NEEDS YOU forever
        _accept_executor_proposal(conn, session, task, run, outcome.proposal_id, g)
    elif task["kind"] == "research" and outcome.summary and not step:
        _save_finding_direct(conn, session, task, run, title, outcome.summary)
    nxt = gates.finish_after_review(conn, task, run_id=run["id"], summary=title)
    if not nxt["done"] and nxt["proposal"] is not None:
        from .engine import delegate  # noqa: PLC0415

        delegate.maybe_auto(conn, session, nxt["proposal"]["id"])
    if nxt["done"]:
        task_ops.complete(conn, task["id"])
        engine.add_checkpoint(
            conn,
            kind="finished",
            summary=title[:300],
            data={"auto": True, **kept},
            run_id=run["id"],
            task_id=task["id"],
        )
    elif kept:
        # waiting for approval: the result is kept on the run all the same
        engine.add_checkpoint(conn, kind="note", summary=f"Result: {title}"[:300], data=kept,
                              run_id=run["id"], task_id=task["id"])  # fmt: skip


def _nothing_usable(task: dict, outcome: Outcome) -> str:
    """What an earlier step of a plan could not be done without, in one plain
    line ("" when it brought back something the next step can use). A tool
    that ran brought back its output."""
    if outcome.proposal_id or (task.get("spec") or {}).get("tool"):
        return ""
    said = outcome.payload.get("missing")
    if isinstance(said, str) and said.strip():
        return " ".join(said.split())[:200]
    if not (outcome.summary or "").strip():
        return "nothing came back"
    return ""


def _accept_executor_proposal(conn, session, task, run, proposal_id, gate) -> None:
    """The review gate was passed without a person (gate policy off, or a
    confirmed prior): the executor's own proposal is applied through the
    audited tool and closed as decided by that prior (no person recorded)."""
    p = db.query_one(
        conn, "SELECT * FROM proposals WHERE id = %s AND status = 'pending' FOR UPDATE",
        (proposal_id,),
    )  # fmt: skip
    if p is None:
        return
    if p["kind"] == "insight":
        payload = p["payload"] if isinstance(p["payload"], dict) else {}
        content = "\n\n".join(x for x in (p["body"], payload.get("finding")) if x) or p["title"]
        tools.call(
            "artifacts.save_finding",
            {"project_id": str(task["project_id"]), "task_id": str(task["id"]),
             "title": p["title"][:300], "content": content,
             "meta": {"proposal_id": str(p["id"]), **payload}},
            conn=conn, session=session, run_id=run["id"], task_id=task["id"],
            proposal_id=p["id"],
        )  # fmt: skip
    via = "prior" if gate.prior is not None else None
    db.execute(
        conn,
        """
        UPDATE proposals SET status = 'accepted', decided_at = now(), decided_via = %s,
            decision_note = %s, task_id = coalesce(task_id, %s), run_id = coalesce(run_id, %s)
        WHERE id = %s
        """,
        (via, f"review passed without asking: {gate.prior_label or gate.reason}"[:300],
         task["id"], run["id"], p["id"]),
    )  # fmt: skip


def _save_finding_direct(conn, session, task, run, title, content) -> None:
    # Review policy is off for this task (or a confirmed prior passed it), so
    # the system applies its own output through the audited tool: the finding
    # lands on the project.
    tools.call(
        "artifacts.save_finding",
        {"project_id": str(task["project_id"]), "task_id": str(task["id"]),
         "title": title[:300], "content": content},
        conn=conn, session=session, run_id=run["id"], task_id=task["id"],
    )  # fmt: skip


def _ask(conn, task: dict, run: dict, q: dict) -> None:
    options = []
    for i, o in enumerate(q.get("options") or []):
        if isinstance(o, dict) and o.get("label"):
            options.append(
                {k: v for k, v in {
                    "key": str(o.get("key") or "ABCDEFGH"[i]),
                    "label": str(o["label"])[:200],
                    "detail": o.get("detail"),
                    "value": o.get("value"),  # what the option stands for (settled questions)
                }.items() if v}
            )  # fmt: skip
    keys = {o["key"] for o in options}
    owner = owner_name(conn)
    p = engine.create_proposal(
        conn,
        kind="question",
        title=str(q.get("title") or f"Question on {task['ref']}")[:300],
        body=str(q.get("body") or ""),
        payload=q.get("payload") if isinstance(q.get("payload"), dict) else None,
        project_id=task["project_id"],
        milestone_id=task["milestone_id"],
        task_id=task["id"],
        run_id=run["id"],
        options=options or None,
        leaning=q.get("leaning") if q.get("leaning") in keys else None,
        source_app="worker",
        source={"label": task["ref"], "detail": f"Run {run['attempt']}"},
    )
    _finish_run(conn, run, "blocked", None)
    task_ops.wait(conn, task["id"], stage="run", waiting_on=owner)
    engine.add_checkpoint(
        conn,
        kind="question",
        summary=f"Asked: {p['title']}"[:300],
        data={"proposal_id": str(p["id"])},
        run_id=run["id"],
        task_id=task["id"],
    )


def _as_blocked(e: Exception) -> engine.Blocked | None:
    """Map 'a person must act' failures (no key, no binary) to Blocked."""
    original = getattr(e, "original", e)
    name = type(original).__name__
    mod = type(original).__module__ or ""
    if isinstance(original, engine.Blocked):
        return original
    if name == "MissingDependency":
        return engine.Blocked(str(original), needs="system dependency")
    if isinstance(original, LLMError):
        return engine.Blocked(f"Needs an LLM endpoint configured: {original}", needs="llm")
    if mod.startswith("openai") and name in (
        "AuthenticationError",
        "PermissionDeniedError",
    ):
        return engine.Blocked("Needs a valid LLM API key", needs="llm_api_key")
    if mod.startswith("openai") and name in ("APIConnectionError", "APITimeoutError"):
        return engine.Blocked("Cannot reach the LLM endpoint", needs="llm")
    return None


def _block(conn, task: dict, run: dict, b: engine.Blocked) -> None:
    if not _still_current(conn, task, run):
        return
    who = b.waiting_on or owner_name(conn)
    _finish_run(conn, run, "blocked", b.reason)
    engine.add_checkpoint(
        conn,
        kind="blocked",
        summary=f"Waiting on {who}: {b.reason}"[:300],
        data={"reason": b.reason, "needs": b.needs, "waiting_on": who},
        run_id=run["id"],
        task_id=task["id"],
    )
    task_ops.supersede_pending(conn, task["id"], kinds=("blocker",))
    engine.create_proposal(
        conn,
        kind="blocker",
        title=b.reason[:300],
        body="Accept to retry.",
        payload={"reason": b.reason, "needs": b.needs},
        project_id=task["project_id"],
        milestone_id=task["milestone_id"],
        task_id=task["id"],
        run_id=run["id"],
        waiting_on=who,
        source_app="worker",
        source={"label": task["ref"], "detail": f"Run {run['attempt']}"},
        category="setup",
    )
    task_ops.wait(conn, task["id"], stage="run", waiting_on=who)


def plain_failure(e: BaseException) -> str:
    """What went wrong, in words a person reads (the error itself stays in the
    journal's data and the run, never on a card)."""
    if isinstance(e, tools.ToolValidationError):
        return "a step was given something it cannot use"
    if isinstance(e, tools.GateDenied):
        return "a step was refused"
    original = getattr(e, "original", e)
    name = type(original).__name__
    if name == "LinkError":  # already our own plain words, naming the linked server
        return str(original)[:300]
    if name in ("QueryCanceled", "TimeoutError", "ReadTimeout", "APITimeoutError"):
        return "a step took too long"
    if isinstance(original, (LookupError, FileNotFoundError)):
        return "a step could not find what it needs"
    if isinstance(original, PermissionError):
        return "a step was not allowed"
    return "a step stopped with an error"


def _fail(conn, task: dict, run: dict, e: Exception) -> None:
    if not _still_current(conn, task, run):
        return
    original = getattr(e, "original", e)
    err = f"{type(original).__name__}: {original}" if str(original) else type(original).__name__
    _stop(conn, task, run, plain_failure(e), err=err[:500])


def _stop(conn, task: dict, run: dict, said: str, *, err: str) -> None:
    """The run went no further: one plain line (``said``) on a blocker that
    waits on the owner; accepting it tries again, dismissing it drops it."""
    who = owner_name(conn)
    _finish_run(conn, run, "failed", err)
    engine.add_checkpoint(
        conn,
        kind="failed",
        summary=f"Stopped: {said}"[:300],
        data={"error": err, "attempt": run["attempt"]},
        run_id=run["id"],
        task_id=task["id"],
    )
    task_ops.supersede_pending(conn, task["id"], kinds=("blocker",))
    engine.create_proposal(
        conn,
        kind="blocker",
        title=f"{task['title']}: {said}"[:200],
        body="Accept to try again; dismiss to drop it.",
        payload={"error": err, "attempt": run["attempt"]},
        project_id=task["project_id"],
        milestone_id=task["milestone_id"],
        task_id=task["id"],
        run_id=run["id"],
        waiting_on=who,
        source_app="worker",
        source={"label": task["ref"], "detail": f"Run {run['attempt']}"},
        category="failure",
    )
    task_ops.wait(conn, task["id"], stage="run", waiting_on=who)


# --- git sources pulled again ------------------------------------------------------------


def _find_pulls(limit: int = 20) -> list[dict]:
    """Git sources with a pull wanted and not under way (a new source's first
    pull, or one cut off), any tenant, oldest first. Only
    candidates: each pull claims its source on its own tenant connection."""
    with db.admin_conn() as conn:
        return db.query(
            conn,
            """
            SELECT id, tenant_id FROM folder_links
            WHERE kind = 'git' AND unlinked_at IS NULL AND next_pull_at <= now()
            ORDER BY next_pull_at LIMIT %s
            """,
            (limit,),
        )


def pull_sources() -> int:
    """Pull every git source that is due, one at a time (``git_sources.pull``:
    no more than a look at the remote head when it has not moved). Returns
    how many were pulled."""
    _ensure_tools()
    n = 0
    for row in _find_pulls():
        if _stopping.is_set():
            break
        try:
            n += git_sources.pull(row["tenant_id"], row["id"])
        except Exception:  # noqa: BLE001 — one source never stops the loop
            log.exception("worker: git source %s", row["id"])
    return n


_puller: threading.Thread | None = None


def _start_pulls() -> None:
    """Pulls take as long as a fetch takes, so they run beside the task loop
    on a thread of their own, one batch at a time."""
    global _puller
    if _puller is not None and _puller.is_alive():
        return
    _puller = threading.Thread(target=pull_sources, name="sn-pull", daemon=True)
    _puller.start()


# --- learning from a person's session (backend/engine/learn.py) ---------------------------


def _find_learning(limit: int = 20) -> list[dict]:
    """Distillations with a step to take and no live claim on it (the one other
    cross-tenant look besides tasks; each step runs on its own tenant)."""
    from .engine.learn import CLAIM_MINUTES  # noqa: PLC0415

    with db.admin_conn() as conn:
        rows = db.query(
            conn,
            """
            SELECT id, tenant_id, claimed_by, claimed_at < now() - make_interval(mins => %s) AS stale
            FROM distillations
            WHERE status = 'working' AND wants IS NOT NULL
            ORDER BY updated_at LIMIT %s
            """,
            (CLAIM_MINUTES, limit),
        )
    return [r for r in rows if r["claimed_by"] is None or r["stale"] or _claimer_gone(r["claimed_by"])]


def learn_tick(max_steps: int = 50) -> int:
    """Take up to ``max_steps`` learning steps, one at a time. Returns how many."""
    from .engine import learn  # noqa: PLC0415

    _ensure_tools()
    n = 0
    while n < max_steps and not _stopping.is_set():
        rows = _find_learning()
        took = 0
        for r in rows:
            if n >= max_steps or _stopping.is_set():
                break
            try:
                if learn.advance(r["tenant_id"], r["id"], WORKER_ID, r["claimed_by"]):
                    n += 1
                    took += 1
            except Exception:  # noqa: BLE001 — one never stops the rest
                log.exception("worker: learning %s", r["id"])
        if not took:
            break
    return n


_learner: threading.Thread | None = None


def _start_learning() -> None:
    """Steps take as long as a model call takes, so they run beside the task
    loop on a thread of their own, while any is wanted (a person started or
    sent one back: never on a clock)."""
    global _learner
    if _learner is not None and _learner.is_alive():
        return
    if not _find_learning(limit=1):
        return
    _learner = threading.Thread(target=learn_tick, name="sn-learn", daemon=True)
    _learner.start()


# --- expired sign-ins ---------------------------------------------------------------------


def sweep_expired_sign_ins() -> int:
    """Delete sign-ins and links that can no longer be used (each is refused
    once expired anyway): sessions past their end, sign-in links a day past
    theirs, join links and device codes a week past theirs (a sign-in link may
    still name a join link for its few minutes). Platform tables, no tenant:
    the same admin connection that looks them up. Returns how many went."""
    with db.admin_conn() as conn:
        n = db.execute(conn, "DELETE FROM auth_sessions WHERE expires_at < now()")
        n += db.execute(conn, "DELETE FROM magic_links WHERE expires_at < now() - interval '1 day'")
        n += db.execute(conn, "DELETE FROM join_links WHERE expires_at < now() - interval '7 days'")
    return n


# --- inline loop -------------------------------------------------------------------------


@dataclass
class InlineHandle:
    thread: threading.Thread
    stop: threading.Event
    dispatcher: Dispatcher


def _loop(stop: threading.Event, dispatcher: Dispatcher) -> None:
    """Fill free slots whenever a run finishes or every INTERVAL_SECONDS; look
    for runs a stopped worker left behind at the start and every
    RECOVER_EVERY_SECONDS; start the pulls that are wanted every
    PULL_EVERY_SECONDS; take learning steps while any is wanted; delete expired
    sign-ins at the start and every SWEEP_EVERY_SECONDS."""
    swept = pulled = cleared = None
    while not stop.is_set():
        try:
            if swept is None or time.monotonic() - swept >= RECOVER_EVERY_SECONDS:
                swept = time.monotonic()
                recover_interrupted()
            if cleared is None or time.monotonic() - cleared >= SWEEP_EVERY_SECONDS:
                cleared = time.monotonic()
                sweep_expired_sign_ins()
            if pulled is None or time.monotonic() - pulled >= PULL_EVERY_SECONDS:
                pulled = time.monotonic()
                _start_pulls()
            dispatcher.fill()
            _start_learning()
        except Exception:  # noqa: BLE001 — keep looping; the DB may be briefly down
            log.exception("worker tick failed")
        dispatcher.wake.wait(INTERVAL_SECONDS)
        dispatcher.wake.clear()


def start_inline() -> InlineHandle:
    _stopping.clear()
    stop, dispatcher = threading.Event(), Dispatcher()
    t = threading.Thread(target=_loop, args=(stop, dispatcher), name="sn-worker", daemon=True)
    t.start()
    log.info("inline worker started (%s, %d at once)", WORKER_ID, dispatcher.size)
    return InlineHandle(thread=t, stop=stop, dispatcher=dispatcher)


def stop_inline(handle: InlineHandle) -> None:
    """Stop taking work; give runs in flight DRAIN_SECONDS to finish. One
    still going is cut off with the process and started again (once) by the
    next start's ``recover_interrupted``."""
    _stopping.set()  # from here a failing run is left for the next start, not settled
    handle.stop.set()
    handle.dispatcher.wake.set()
    git_sources.stop_all()  # a pull cut off now is claimed again once its claim runs out
    handle.thread.join(timeout=10)
    if not handle.dispatcher.drain(DRAIN_SECONDS):
        log.info("worker: %d run(s) still going; they restart with the app",
                 handle.dispatcher.busy())  # fmt: skip


if __name__ == "__main__":  # standalone: python -m backend.worker
    logging.basicConfig(level=logging.INFO)
    db.init_pool()
    stop_event, main = threading.Event(), Dispatcher()
    try:
        _loop(stop_event, main)
    except KeyboardInterrupt:
        _stopping.set()
        main.drain(DRAIN_SECONDS)
    finally:
        db.close_pool()
