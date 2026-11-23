"""Tool-arg signals: only plan / run-gate decisions count, once per task
(review finding: one task was counted on its plan AND its review)."""

from __future__ import annotations

from backend import db, engine, tools, worker
from backend.engine import proposals as props
from backend.engine.projects import create_project
from backend.session import Session

from .engine_support import pending


def _corrections(s):
    with db.tenant_conn(s) as conn:
        return {
            r["signature"]: (r["support"], r["total"])
            for r in db.query(conn, "SELECT signature, support, total FROM corrections")
            if r["signature"].startswith("arg:")
        }


def test_one_task_counted_once_across_plan_and_review(make_tenant):
    tools.load_all()
    s = make_tenant("Acme")
    spec = {"tool": "_test", "args": {"echo": "draft"}}
    with db.tenant_conn(s) as conn:
        p = create_project(conn, name="Clip work", goal="g")
        plan = {"milestones": [{"name": "M", "tasks": [{"title": "Echo", "kind": "ops", "spec": spec}]}]}
        prop = engine.create_proposal(conn, kind="plan", title="Plan", payload=plan,
                                      project_id=p["id"], signature="plan")  # fmt: skip
        edited = {"milestones": [{"name": "M", "tasks": [{"title": "Echo", "kind": "ops",
                  "spec": {"tool": "_test", "args": {"echo": "final"}}}]}]}  # fmt: skip
        props.resolve_proposal(conn, s, prop["id"], "accept", final_payload=edited)
    assert _corrections(s) == {'arg:_test.echo="final"': (1, 1)}
    worker.tick(5)
    [review] = pending(s)
    assert review["signature"].startswith("gate:review:")
    with db.tenant_conn(s) as conn:
        props.resolve_proposal(conn, s, review["id"], "accept")
    assert _corrections(s) == {'arg:_test.echo="final"': (1, 1)}


def test_plan_gate_then_run_gate_counts_the_task_once(make_tenant):
    tools.load_all()
    s = make_tenant("Acme")
    system = Session.system(s.tenant_id)
    with db.tenant_conn(system) as conn:
        out = tools.call(
            "tasks.create",
            {"title": "Echo", "kind": "ops", "spec": {"tool": "_test", "args": {"echo": "a"}},
             "gate_policy": {"run": True}},
            conn=conn, session=system,
        )  # fmt: skip
    worker.tick(1)
    [plan_gate] = pending(s, out.task_id)
    with db.tenant_conn(s) as conn:
        props.resolve_proposal(
            conn, s, plan_gate["id"], "accept",
            final_payload={"task": {**plan_gate["payload"]["task"],
                                    "spec": {"tool": "_test", "args": {"echo": "b"}}}},
        )  # fmt: skip
    assert _corrections(s) == {'arg:_test.echo="b"': (1, 1)}
    worker.tick(1)
    [run_gate] = pending(s, out.task_id)
    assert run_gate["signature"].startswith("gate:run:")
    with db.tenant_conn(s) as conn:
        props.resolve_proposal(conn, s, run_gate["id"], "accept")
    worker.tick(1)
    [review] = pending(s, out.task_id)
    with db.tenant_conn(s) as conn:
        props.resolve_proposal(conn, s, review["id"], "accept")
    assert _corrections(s) == {'arg:_test.echo="b"': (1, 1)}
