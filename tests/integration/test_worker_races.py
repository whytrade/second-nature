"""Worker settle races, retry and stale gate proposals (review findings 5 + 6)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from backend import db, engine, tools, worker
from backend.engine import proposals as props
from backend.engine import views

from .engine_support import pending, task

ECHO = {"tool": "_test", "args": {"echo": "hi", "checkpoint": False}}


def _create(session, **kw):
    tools.load_all()
    with db.tenant_conn(session) as conn:
        out = tools.call(
            "tasks.create", {"title": "Echo it", "kind": "ops", **kw}, conn=conn, session=session
        )
    return out.task_id


def _runs(session, tid):
    with db.tenant_conn(session) as conn:
        return db.query(
            conn, "SELECT id, attempt, status FROM runs WHERE task_id = %s ORDER BY attempt", (tid,)
        )


def test_cancel_during_run_is_not_resurrected(make_tenant, monkeypatch):
    """Review probe: a person cancels while the model call is in flight; the
    late outcome used to flip the task back to waiting with a review proposal."""
    s = make_tenant("Acme")
    tid = _create(s, kind="chore", spec={"instructions": "do it"})
    from backend import runner_ai

    real = runner_ai.run

    def slow_run(conn, session, t, run, ctx=None):
        with db.tenant_conn(s) as c2:
            tools.call("tasks.cancel", {"task_id": str(tid)}, conn=c2, session=s)
        return real(conn, session, t, run)

    monkeypatch.setattr(runner_ai, "run", slow_run)
    worker.tick(1)
    assert task(s, tid)["status"] == "cancelled"
    assert [r["status"] for r in _runs(s, tid)] == ["cancelled"]
    assert pending(s, tid) == []


def test_late_failure_after_cancel_raises_no_blocker(make_tenant, monkeypatch):
    s = make_tenant("Acme")
    tid = _create(s, kind="chore", spec={"instructions": "do it"})
    from backend import runner_ai

    def boom(conn, session, t, run, ctx=None):
        with db.tenant_conn(s) as c2:
            tools.call("tasks.cancel", {"task_id": str(tid)}, conn=c2, session=s)
        raise RuntimeError("model fell over")

    monkeypatch.setattr(runner_ai, "run", boom)
    worker.tick(1)
    assert task(s, tid)["status"] == "cancelled" and pending(s, tid) == []


def test_retry_of_stale_running_task_drops_the_old_runs_outcome(make_tenant, monkeypatch):
    s = make_tenant("Acme")
    tid = _create(s, kind="chore", spec={"instructions": "do it"})
    from backend import runner_ai

    real = runner_ai.run
    calls = []

    def stale_then_retried(conn, session, t, run, ctx=None):
        calls.append(run["id"])
        if len(calls) == 1:
            # The run goes silent long enough to be stale; a person retries.
            with db.tenant_conn(s) as c2:
                db.execute(
                    c2,
                    "UPDATE tasks SET last_checkpoint_at = now() - interval '2 hours'"
                    " WHERE id = %s",
                    (tid,),
                )
                tools.call("tasks.retry", {"task_id": str(tid)}, conn=c2, session=s)
        return real(conn, session, t, run)

    monkeypatch.setattr(runner_ai, "run", stale_then_retried)
    worker.tick(1)
    # The abandoned run's late result is dropped: the task is queued again,
    # nothing was raised for review.
    assert task(s, tid)["status"] == "queued" and pending(s, tid) == []
    assert [r["status"] for r in _runs(s, tid)] == ["cancelled"]
    worker.tick(1)
    assert [r["status"] for r in _runs(s, tid)] == ["cancelled", "succeeded"]
    [p] = pending(s, tid)
    assert p["run_id"] == calls[1]


def test_retry_refuses_a_live_running_task(make_tenant):
    s = make_tenant("Acme")
    tid = _create(s, spec=ECHO)
    with db.tenant_conn(s) as conn:
        db.execute(conn, "UPDATE tasks SET status = 'running' WHERE id = %s", (tid,))
        with pytest.raises(tools.ToolError, match="is running"):
            tools.call("tasks.retry", {"task_id": str(tid)}, conn=conn, session=s)


def test_retry_after_plan_gate_cancel_faces_the_plan_gate_again(make_tenant):
    s = make_tenant("Acme")
    from backend.session import Session

    system = Session.system(s.tenant_id)
    tid = _create(system, spec=ECHO)  # agent-created: passes the plan gate
    worker.tick(1)
    [plan_gate] = pending(s, tid)
    assert plan_gate["signature"].startswith("gate:plan:")
    with db.tenant_conn(s) as conn:
        props.resolve_proposal(conn, s, plan_gate["id"], "reject")
    assert task(s, tid)["status"] == "cancelled"
    with db.tenant_conn(s) as conn:
        out = tools.call("tasks.retry", {"task_id": str(tid)}, conn=conn, session=s)
        log = db.query_one(
            conn, "SELECT status FROM tool_call_log WHERE tool = 'tasks.retry'"
        )
    assert out.stage == "plan" and out.status == "queued" and log["status"] == "ok"
    worker.tick(1)
    [again] = pending(s, tid)
    assert again["signature"].startswith("gate:plan:") and again["id"] != plan_gate["id"]
    assert [r["status"] for r in _runs(s, tid)] == []  # never ran without the plan decision


def test_retry_supersedes_every_pending_proposal(make_tenant):
    s = make_tenant("Acme")
    tid = _create(s, spec=ECHO)
    worker.tick(1)
    [review] = pending(s, tid)
    with db.tenant_conn(s) as conn:
        db.execute(conn, "UPDATE tasks SET status = 'failed' WHERE id = %s", (tid,))
        tools.call("tasks.retry", {"task_id": str(tid)}, conn=conn, session=s)
        st = db.query_one(conn, "SELECT status FROM proposals WHERE id = %s", (review["id"],))
    assert st["status"] == "superseded" and pending(s, tid) == []


def test_out_of_date_gate_proposal_is_refused(make_tenant):
    s = make_tenant("Acme")
    tid = _create(s, spec=ECHO)
    worker.tick(1)
    [review] = pending(s, tid)
    with db.tenant_conn(s) as conn:
        # A newer run exists (e.g. the task was re-run): the old review is stale.
        db.execute(
            conn,
            "INSERT INTO runs (tenant_id, task_id, attempt, status) VALUES (%s, %s, 2, 'failed')",
            (conn.tenant_id, tid),
        )
    with db.tenant_conn(s) as conn:
        with pytest.raises(props.Conflict, match="newer run"):
            props.resolve_proposal(conn, s, review["id"], "accept")
    with db.tenant_conn(s) as conn:
        db.execute(conn, "DELETE FROM runs WHERE task_id = %s AND attempt = 2", (tid,))
        db.execute(conn, "UPDATE tasks SET stage = 'approve' WHERE id = %s", (tid,))
    with db.tenant_conn(s) as conn:
        with pytest.raises(props.Conflict, match="out of date"):
            props.resolve_proposal(conn, s, review["id"], "accept")


class _LIn(BaseModel):
    pass


class _LOut(BaseModel):
    ok: bool = True


def _long_silent_tool():
    """A long tool that sends no heartbeats (the media encoder does, so it is
    judged on real silence instead)."""
    try:
        return tools.get("_long_silent")
    except tools.ToolNotFound:
        pass

    @tools.tool(name="_long_silent", description="test", timeout_seconds=600, effect="read")
    def _long(inp: _LIn) -> _LOut:
        return _LOut()

    return tools.get("_long_silent")


def test_heartbeat_tool_is_judged_on_real_silence(make_tenant):
    tools.load_all()
    s = make_tenant("Acme")
    assert tools.get("media.transcode").heartbeat is True
    tid = _create(s, spec={"tool": "media.transcode", "args": {}})
    with db.tenant_conn(s) as conn:
        db.execute(
            conn,
            "UPDATE tasks SET status = 'running', last_checkpoint_at = now() - interval '630 seconds'"
            " WHERE id = %s",
            (tid,),
        )
        assert views.task_row(conn, tid)["stale"] is True  # 10 min silent: stale
    # a heartbeat line written on its own connection counts as signal
    engine.add_checkpoint_now(
        s.tenant_id, kind="progress", summary="encoding 40%", task_id=tid, data={"progress": True}
    )
    with db.tenant_conn(s) as conn:
        assert views.task_row(conn, tid)["stale"] is False


def test_long_tool_is_not_stale_before_its_timeout(make_tenant):
    tools.load_all()
    s = make_tenant("Acme")
    long_tool = _long_silent_tool()
    tid = _create(s, spec={"tool": long_tool.name, "args": {}})
    plain = _create(s, spec=ECHO)
    limit = int(long_tool.timeout_seconds // 60) + 1
    with db.tenant_conn(s) as conn:
        db.execute(
            conn,
            "UPDATE tasks SET status = 'running', last_checkpoint_at = now() - interval '630 seconds'"
            " WHERE id = ANY(%s)",
            ([tid, plain],),
        )
        assert views.task_row(conn, plain)["stale"] is True
        assert views.task_row(conn, tid)["stale"] is False
        db.execute(
            conn,
            "UPDATE tasks SET last_checkpoint_at = now() - make_interval(mins => %s + 1)"
            " WHERE id = %s",
            (limit, tid),
        )
        assert views.task_row(conn, tid)["stale"] is True


def test_tick_round_robins_across_tenants(make_tenant):
    a, b = make_tenant("Busy"), make_tenant("Quiet")
    a_tasks = [_create(a, spec=ECHO) for _ in range(3)]
    b_task = _create(b, spec=ECHO)
    assert worker.tick(2) == 2
    assert task(a, a_tasks[0])["status"] == "waiting"
    assert task(b, b_task)["status"] == "waiting"  # not starved behind Busy's backlog
    assert task(a, a_tasks[1])["status"] == "queued"
    assert worker.tick(5) == 2


def test_auto_finding_goes_through_the_audited_tool(make_tenant, monkeypatch):
    s = make_tenant("Acme")
    monkeypatch.setattr(worker, "_research_app", lambda: None)  # generic runner → direct save
    tid = _create(s, kind="research", spec={"instructions": "summarise widgets"},
                  gate_policy={"review": False, "approve": False})  # fmt: skip
    worker.tick(1)
    with db.tenant_conn(s) as conn:
        art = db.query_one(conn, "SELECT run_id, task_id FROM artifacts WHERE kind = 'finding'")
        log = db.query_one(
            conn, "SELECT status, run_id FROM tool_call_log WHERE tool = 'artifacts.save_finding'"
        )
    assert task(s, tid)["status"] == "done"
    assert art["task_id"] == tid and art["run_id"] is not None
    assert log["status"] == "ok" and log["run_id"] == art["run_id"]
