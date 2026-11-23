"""Several tasks at once, and runs cut off by a restart (fake model throughout).

* ``worker.Dispatcher`` runs up to ``WORKER_CONCURRENCY`` tasks at once, each on
  its own thread and its own tenant connection: a run sees only its tenant's
  rows; a tenant with nothing running goes first;
* never two steps of one plan at once (each waits for the one before), never
  two runs of one task (the claim lets one thread take it);
* ``worker.recover_interrupted``: a run left ``running`` by a worker on this
  computer that stopped starts again once; cut off a second time, or when its
  tool may already have sent something, it stops with a blocker instead.
  A run of a live worker, or of another computer, is left alone.
"""

from __future__ import annotations

import socket
import subprocess
import threading
import time

import pytest
from pydantic import BaseModel

from backend import db, engine, runner_ai, tools, worker
from backend.engine import tasks as task_ops
from backend.engine.projects import create_project
from backend.engine.proposals import resolve_proposal
from backend.tools.registry import tool

from .engine_support import pending, task


class _SendIn(BaseModel):
    to: str = "client"


class _SendOut(BaseModel):
    sent: bool


def _send(inp: _SendIn, *, conn, session, ctx) -> _SendOut:
    return _SendOut(sent=True)


@pytest.fixture
def send_tool():
    """A tool whose effect is ``send``, registered for one test only."""
    tool(name="_test_send", description="Test fixture: sends.", effect="send", pack="core")(_send)
    yield "_test_send"
    tools.registry._registry.pop("_test_send", None)


def _project(session, name: str) -> dict:
    with db.tenant_conn(session) as conn:
        return create_project(conn, name=name, goal=f"{name} work")


def _create(session, title: str, project=None, **spec) -> str:
    tools.load_all()
    with db.tenant_conn(session) as conn:
        out = tools.call(
            "tasks.create",
            {"title": title, "kind": "chore", "spec": spec or {"instructions": f"{title}."},
             **({"project_id": str(project["id"])} if project else {})},
            conn=conn, session=session,
        )  # fmt: skip
    return str(out.task_id)


def _plan(session, project, titles: list[str]) -> list[str]:
    """A plan a person accepted: its steps, in order."""
    steps = [{"title": t, "kind": "build", "description": "", "spec": {"instructions": f"{t}."}}
             for t in titles]  # fmt: skip
    with db.tenant_conn(session) as conn:
        p = engine.create_proposal(
            conn, kind="plan", title=f"Plan: {project['name']}", project_id=project["id"],
            payload={"milestones": [{"name": "Next", "tasks": steps}]}, source_app="planner_ai",
            source={"label": "Planner"}, signature="plan",
        )  # fmt: skip
        resolve_proposal(conn, session, p["id"], "accept")
        rows = db.query(conn, "SELECT id FROM tasks WHERE origin_proposal_id = %s ORDER BY seq",
                        (p["id"],))  # fmt: skip
    return [str(r["id"]) for r in rows]


def _runs(session, task_id) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT * FROM runs WHERE task_id = %s ORDER BY attempt", (task_id,))


def _queued() -> int:
    with db.admin_conn() as conn:
        return db.query_one(conn, "SELECT count(*) AS n FROM tasks WHERE status = 'queued'")["n"]


def _drive(d: worker.Dispatcher, seconds: float = 30.0) -> None:
    """The inline loop, in short: fill free slots until nothing is left to start."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        d.fill()
        if not d.busy() and not d.fill():
            return
        d.wake.wait(0.05)
        d.wake.clear()
    raise AssertionError("the worker did not finish")


class Watch:
    """Wraps the runner (the fake model still answers): who runs when, and on what."""

    def __init__(self, monkeypatch, hold: float = 0.4):
        self.lock = threading.Lock()
        self.active: set[str] = set()
        self.peak = 0
        self.spans: dict[str, list[tuple[float, float]]] = {}
        self.wrong: list[str] = []
        real = runner_ai.run

        def watched(conn, session, t, run, ctx=None):
            tid = str(t["id"])
            # its own connection, scoped to its own tenant: no other tenant's rows
            if not (conn.tenant_id == session.tenant_id == t["tenant_id"]):
                self.wrong.append(f"{tid}: connection of another tenant")
            others = db.query_one(conn, "SELECT count(*) AS n FROM tasks WHERE tenant_id <> %s",
                                  (conn.tenant_id,))["n"]  # fmt: skip
            if others:
                self.wrong.append(f"{tid}: saw {others} rows of another tenant")
            with self.lock:
                if tid in self.active:
                    self.wrong.append(f"{tid}: two runs at once")
                self.active.add(tid)
                self.peak = max(self.peak, len(self.active))
                start = time.monotonic()
            try:
                time.sleep(hold)
                return real(conn, session, t, run)
            finally:
                with self.lock:
                    self.active.discard(tid)
                    self.spans.setdefault(tid, []).append((start, time.monotonic()))

        monkeypatch.setattr(runner_ai, "run", watched)


def test_tasks_run_at_once_but_never_two_steps_of_one_plan(make_tenant, monkeypatch):
    a, b = make_tenant("Acme"), make_tenant("Globex")
    singles = [_create(a, f"Write the {n} update", _project(a, n)) for n in ("Site", "Shop", "Blog")]
    steps = _plan(a, _project(a, "Launch"), ["Sort the notes", "Draft the post"])
    other = _create(b, "Answer the supplier")
    w = Watch(monkeypatch)

    d = worker.Dispatcher(3)
    assert d.size == 3
    _drive(d)

    assert w.wrong == []
    assert w.peak == 3  # three at once, never more
    # the other tenant did not wait behind Acme's backlog: it started in the first wave
    first_end = min(end for spans in w.spans.values() for _, end in spans)
    assert w.spans[other][0][0] < first_end
    # the plan's steps one after the other, in order
    (s1,), (s2,) = w.spans[steps[0]], w.spans[steps[1]]
    assert s1[1] <= s2[0]
    # every task ran exactly once, and nothing is left running
    for s, tid in [(a, t) for t in singles + steps] + [(b, other)]:
        runs = _runs(s, tid)
        assert [r["status"] for r in runs] == ["succeeded"], (tid, runs)
        assert task(s, tid)["status"] != "running"
    assert _queued() == 0


def test_one_task_is_never_run_twice_at_once(make_tenant, monkeypatch):
    s = make_tenant("Acme")
    tid = _create(s, "Write the update")
    Watch(monkeypatch, hold=0.3)
    worker._ensure_tools()
    got: list[bool] = []
    go = threading.Barrier(4)

    def take():
        go.wait()
        got.append(worker.process(s.tenant_id, tid))

    threads = [threading.Thread(target=take) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(got) == [False, False, False, True]
    assert [r["status"] for r in _runs(s, tid)] == ["succeeded"]


def test_concurrency_is_a_setting(monkeypatch):
    from backend.config import Settings, settings

    assert Settings(_env_file=None).worker_concurrency == 3
    assert Settings(_env_file=None, worker_concurrency=0).worker_concurrency == 1
    monkeypatch.setattr(settings, "worker_concurrency", 5)
    assert worker.Dispatcher().size == 5


# --- a restart in the middle of a run --------------------------------------------------------


def _gone_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def _cut_off(session, tid: str, claimed_by: str) -> dict:
    """Claim and start a task as ``claimed_by`` would, then stop there (the
    process died mid-run: the claim and the ``started`` line were committed)."""
    real = worker.WORKER_ID
    worker.WORKER_ID = claimed_by
    try:
        with db.tenant_conn(session) as conn:
            db.execute(conn, "UPDATE tasks SET status = 'running' WHERE id = %s", (tid,))
            run = worker._gates_then_start(conn, task_ops.require_task(conn, tid))
    finally:
        worker.WORKER_ID = real
    assert run is not None and task(session, tid)["status"] == "running"
    return run


@pytest.fixture
def dead():
    return f"{socket.gethostname()}:{_gone_pid()}:abc123"


def test_a_run_cut_off_by_a_restart_starts_again_once(make_tenant, dead):
    s = make_tenant("Acme")
    tid = _create(s, "Write the update")
    run = _cut_off(s, tid, dead)

    assert worker.recover_interrupted() == 1
    assert task(s, tid)["status"] == "queued"
    [r] = _runs(s, tid)
    assert r["id"] == run["id"] and r["status"] == "failed" and r["error"] == worker.INTERRUPTED
    with db.tenant_conn(s) as conn:
        lines = db.query(conn, "SELECT kind, summary FROM checkpoints WHERE task_id = %s ORDER BY seq",
                         (tid,))  # fmt: skip
    assert lines[-1] == {"kind": "note", "summary": "Interrupted by a restart; starting again"}
    assert worker.recover_interrupted() == 0  # nothing left hanging

    worker.tick(1)  # picked up again
    assert [x["status"] for x in _runs(s, tid)] == ["failed", "succeeded"]
    assert task(s, tid)["status"] != "running"


def test_cut_off_twice_it_stops_and_says_so(make_tenant, dead):
    s = make_tenant("Acme")
    tid = _create(s, "Write the update")
    _cut_off(s, tid, dead)
    worker.recover_interrupted()
    _cut_off(s, tid, dead)
    assert worker.recover_interrupted() == 1
    t = task(s, tid)
    assert t["status"] == "waiting"
    [blocker] = pending(s, tid, kind="blocker")
    assert blocker["title"] == "Write the update: the app stopped while it ran"
    assert [r["status"] for r in _runs(s, tid)] == ["failed", "failed"]


def test_a_run_that_may_have_sent_is_not_repeated(make_tenant, dead, send_tool):
    s = make_tenant("Acme")
    tid = _create(s, "Send the quote", tool=send_tool, args={"to": "client"})
    # a person let it run (the run gate of a send asks)
    with db.tenant_conn(s) as conn:
        db.execute(conn, "UPDATE tasks SET spec = spec || '{\"gates_passed\": [\"plan\", \"run\"]}'"
                         "::jsonb, stage = 'run' WHERE id = %s", (tid,))  # fmt: skip
    _cut_off(s, tid, dead)
    assert worker.recover_interrupted() == 1
    assert task(s, tid)["status"] == "waiting"
    [blocker] = pending(s, tid, kind="blocker")
    assert "may have gone out" in blocker["title"]
    assert [r["status"] for r in _runs(s, tid)] == ["failed"]


def test_a_live_worker_or_another_computer_is_left_alone(make_tenant):
    s = make_tenant("Acme")
    mine, theirs = _create(s, "Mine"), _create(s, "Theirs")
    _cut_off(s, mine, worker.WORKER_ID)  # this process: still working on it
    _cut_off(s, theirs, "another-computer:1:abc123")
    assert worker.recover_interrupted() == 0
    assert task(s, mine)["status"] == task(s, theirs)["status"] == "running"


def test_a_failure_while_stopping_is_left_for_the_next_start(make_tenant, monkeypatch, dead):
    """Stopping the app may itself make a run fail: that is not the task's
    failure. It stays running, and the next start picks it up."""
    s = make_tenant("Acme")
    tid = _create(s, "Write the update")

    def stopped_mid_way(conn, session, t, run, ctx=None):
        worker._stopping.set()
        raise RuntimeError("connection closed")

    monkeypatch.setattr(runner_ai, "run", stopped_mid_way)
    try:
        worker.tick(1)
    finally:
        worker._stopping.clear()
    assert task(s, tid)["status"] == "running" and pending(s, tid) == []
    [run] = _runs(s, tid)
    with db.tenant_conn(s) as conn:  # as if the process had then ended
        db.execute(conn, "UPDATE runs SET claimed_by = %s WHERE id = %s", (dead, run["id"]))
    assert worker.recover_interrupted() == 1 and task(s, tid)["status"] == "queued"
