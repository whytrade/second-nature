"""Regression tests for the product bugs the learning simulation found
(``tests/sim``, ``docs/learning.md``). Each test names the bug it pins."""

from __future__ import annotations

from backend import db, engine, priors, worker
from backend.delegate_ai import agent as reviewer
from backend.priors_ai import agent as compiler

from .engine_support import kinds, make_prior, pending, task

TRANSCODE = {"tool": "media.transcode", "args": {"input": "sample", "height": 1080, "crf": 28}}
ECHO = {"tool": "_test", "args": {"echo": "hi", "checkpoint": True}}


def _file(client, title="Transcode cut 1 to 1080p", spec=TRANSCODE, kind="ops", **kw):
    """A teammate files work and asks for the owner's sign-off first."""
    r = client.post("/api/tasks", json={"title": title, "kind": kind, "spec": spec,
                                        "gate_policy": {"plan": True}, **kw})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


def _resolve(client, pid, **body):
    r = client.post(f"/api/proposals/{pid}/resolve", json={"decision": "accept", **body})
    assert r.status_code == 200, r.text
    return r.json()


def test_asking_for_the_plan_gate_parks_at_it(client, two_tenants):
    """Bug: a person creating a task with gate_policy {"plan": true} got no
    plan gate (the task started at run)."""
    a, _ = two_tenants
    t = _file(client)
    worker.tick()
    [g] = pending(a, t["id"])
    assert g["signature"] == "gate:plan:ops" and task(a, t["id"])["stage"] == "plan"
    # without asking, a person's own task is still its own plan decision
    t2 = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO}).json()
    assert task(a, t2["id"])["stage"] == "run"


def test_plan_gate_proposes_args_shaped_by_hard_priors(client, two_tenants):
    """Bug: hard priors reached only the planner's plans; a task's own plan
    gate showed the requested args however often the owner corrected them."""
    a, _ = two_tenants
    fid = make_prior(a, facet="media", field="transcode.height", value=720, confirmed=False,
                     label="Transcode height")  # fmt: skip
    t = _file(client)
    worker.tick()
    [g] = pending(a, t["id"])
    assert g["payload"]["task"]["spec"]["args"]["height"] == 720  # a derived prior PROPOSES
    assert g["payload"]["task"]["title"] == "Transcode cut 1 to 720p"
    assert [c["field_id"] for c in g["priors_used"]] == [fid]
    assert task(a, t["id"])["spec"]["args"]["height"] == 1080  # …it changed nothing yet
    _resolve(client, g["id"])
    row = task(a, t["id"])
    assert row["spec"]["args"]["height"] == 720 and row["title"] == "Transcode cut 1 to 720p"


def test_auto_passed_plan_gate_applies_confirmed_priors_only(client, two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)["id"]
    make_prior(a, facet="gates", field="auto_pass.plan.ops", value=True, confirmed=True,
               scope_kind="party", scope_ref=f"project:{inbox}")  # fmt: skip
    make_prior(a, facet="media", field="transcode.crf", value=24, confirmed=False)
    with db.tenant_conn(a) as conn:
        from backend import packs

        packs.install(conn, a, "media")
    t1 = _file(client)
    worker.tick()
    assert task(a, t1["id"])["spec"]["args"] == TRANSCODE["args"]  # derived: not applied
    fid = make_prior(a, facet="media", field="transcode.height", value=720, confirmed=True)
    t2 = _file(client, title="Transcode cut 2 to 1080p")
    worker.tick()
    row = task(a, t2["id"])
    assert row["spec"]["args"]["height"] == 720 and row["spec"]["args"]["crf"] == 28
    assert row["title"] == "Transcode cut 2 to 720p"
    with db.tenant_conn(a) as conn:
        cp = db.query_one(conn, "SELECT data FROM checkpoints WHERE task_id = %s"
                                " AND kind = 'auto_approved'", (t2["id"],))  # fmt: skip
    assert [c["field_id"] for c in cp["data"]["args_from"]] == [fid]
    assert cp["data"]["args"]["height"] == 720
    # and the run in that same tick uses them (found by the sim: it ran the old args)
    with db.tenant_conn(a) as conn:
        logs = db.query(conn, "SELECT l.input FROM tool_call_log l JOIN runs r ON r.id = l.run_id"
                              " WHERE l.tool = 'media.transcode' AND r.task_id = %s",
                        (t2["id"],))  # fmt: skip
    assert logs and all(x["input"]["height"] == 720 for x in logs)


def test_editing_args_at_the_plan_gate_keeps_the_title_true(client, two_tenants):
    """Bug: "Transcode cut 1 to 1080p — 1280×720": the title kept the old value."""
    a, _ = two_tenants
    t = _file(client)
    worker.tick()
    [g] = pending(a, t["id"])
    final = g["payload"]
    final["task"]["spec"]["args"]["height"] = 720
    _resolve(client, g["id"], final_payload=final)
    assert task(a, t["id"])["title"] == "Transcode cut 1 to 720p"


def test_a_sent_back_tool_task_returns_to_its_plan_gate(client, two_tenants):
    """Bug: sending back a tool task re-ran the identical args into the
    identical result, so a person could only reject it again (or cancel)."""
    a, _ = two_tenants
    from backend.tools import _test_tool  # noqa: F401

    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)["id"]
    # even where a confirmed prior would skip the plan gate
    make_prior(a, facet="gates", field="auto_pass.plan.ops", value=True, confirmed=True,
               scope_kind="party", scope_ref=f"project:{inbox}")  # fmt: skip
    t = _file(client, title="Echo", spec=ECHO)
    worker.tick()
    [review] = pending(a, t["id"])
    assert review["signature"] == "gate:review:ops"
    _resolve(client, review["id"], decision="reject", note="echo should say hello")
    worker.tick()
    row = task(a, t["id"])
    assert (row["status"], row["stage"]) == ("waiting", "plan")
    [g] = pending(a, t["id"])
    assert "you sent it back" in g["title"]
    assert g["payload"]["task"]["spec"]["answers"][-1]["feedback"] == "echo should say hello"
    final = g["payload"]
    final["task"]["spec"]["args"]["echo"] = "hello"
    _resolve(client, g["id"], final_payload=final)
    worker.tick()
    row = task(a, t["id"])
    assert row["spec"]["args"]["echo"] == "hello" and not row["spec"].get("sent_back")
    # an instructions task is still re-run with the note as feedback
    t2 = client.post("/api/tasks", json={"title": "Write it", "kind": "build",
                                         "spec": {"instructions": "write a line"}}).json()
    worker.tick()
    [rv] = pending(a, t2["id"])
    _resolve(client, rv["id"], decision="reject", note="shorter")
    assert task(a, t2["id"])["stage"] == "run"


def _corrections(a, prefix):
    with db.tenant_conn(a) as conn:
        return {r["signature"]: (r["support"], r["total"]) for r in db.query(
            conn, "SELECT * FROM corrections WHERE starts_with(signature, %s)", (prefix,))}  # fmt: skip


def test_a_re_plan_after_a_send_back_replaces_the_tasks_vote(client, two_tenants):
    """Bug: accept the plan as proposed (1080), send the result back, fix it to
    720 at the re-plan → the task counted twice (once for each), so 720 never
    reached the support ratio however often the owner corrected it."""
    a, _ = two_tenants
    from backend.tools import _test_tool  # noqa: F401

    for i in range(3):
        t = _file(client, title=f"Echo {i}", spec={"tool": "_test", "args": {"echo": "hi"}})
        worker.tick()
        [g] = pending(a, t["id"])
        _resolve(client, g["id"])  # as proposed
        worker.tick()
        [rv] = pending(a, t["id"])
        _resolve(client, rv["id"], decision="reject", note="say hello")
        worker.tick()
        [g] = pending(a, t["id"])
        final = g["payload"]
        final["task"]["spec"]["args"]["echo"] = "hello"
        _resolve(client, g["id"], final_payload=final)
        worker.tick()
    rows = _corrections(a, "arg:_test.echo=")
    assert rows == {'arg:_test.echo="hello"': (3, 3)}, rows


def test_a_declined_fact_comes_back_only_on_more_evidence(client, two_tenants):
    """Bug: a declined "Skip the review gate…" came back after every
    PRIORS_MIN_SUPPORT fresh decisions, forever (every two rounds in the sim)."""
    a, _ = two_tenants
    from backend.tools import _test_tool  # noqa: F401

    def accept_reviews(n):
        for _ in range(n):
            t = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO}).json()
            worker.tick()
            [rv] = [p for p in pending(a, t["id"])]
            _resolve(client, rv["id"])

    def gate_facts():
        return [p for p in pending(a, kind="fact")
                if p["payload"]["field"] == "auto_pass.review.ops"]  # fmt: skip

    accept_reviews(3)
    [f] = gate_facts()
    _resolve(client, f["id"], decision="reject")
    accept_reviews(3)
    assert gate_facts() == []  # the same evidence again is not enough after a no
    accept_reviews(3)
    assert len(gate_facts()) == 1
    assert compiler.backoff(1) == 2 and compiler.backoff(2) == 4


def test_skipped_research_review_applies_the_insight(client, two_tenants):
    """Bug: with research reviews skipped by a confirmed prior, research_ai's
    insight stayed pending in NEEDS YOU forever and its finding was never saved."""
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)["id"]
        from backend import packs

        packs.install(conn, a, "research")
    make_prior(a, facet="gates", field="auto_pass.review.research", value=True, confirmed=True,
               scope_kind="party", scope_ref=f"project:{inbox}")  # fmt: skip
    t = client.post("/api/tasks", json={"title": "Look it up", "kind": "research",
                                        "spec": {"instructions": "Summarise pricing."}}).json()
    worker.tick()
    assert task(a, t["id"])["status"] == "done" and pending(a) == []
    with db.tenant_conn(a) as conn:
        p = db.query_one(conn, "SELECT * FROM proposals WHERE kind = 'insight'")
        f = db.query_one(conn, "SELECT * FROM artifacts WHERE kind = 'finding'")
    assert p["status"] == "accepted" and p["decided_via"] == "prior" and p["decided_by_user_id"] is None
    assert f["meta"]["proposal_id"] == str(p["id"])
    assert "auto_approved" in kinds(a, t["id"])


def test_reviewer_profile_lists_only_preferences_in_force_here(two_tenants):
    """Bug: the reviewer's context listed every confirmed preference of every
    project, so another project's rule read as this one's."""
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)["id"]
        other = db.query_one(conn, "INSERT INTO projects (tenant_id, key, name) VALUES"
                                   " (%s, 'ARC', 'Archive') RETURNING id", (a.tenant_id,))["id"]  # fmt: skip
    make_prior(a, facet="media", field="transcode.height", value=1080, confirmed=True,
               scope_kind="party", scope_ref=f"project:{other}", label="Archive height")  # fmt: skip
    make_prior(a, facet="media", field="transcode.crf", value=24, confirmed=True, label="Crf")
    with db.tenant_conn(a) as conn:
        here = reviewer.owner_profile(conn, "ops", inbox)
        there = reviewer.owner_profile(conn, "ops", other)
        assert priors.resolve_confirmed(conn, "media", "transcode.crf").value == 24
    assert "Crf" in here and "Archive height" not in here
    assert "Crf" in there and "Archive height" in there


def test_a_projects_own_arg_value_is_learned_in_that_project_only(client, two_tenants):
    """Bug: tool-arg corrections were counted at org scope only, so a value
    one project always ends with (720 here, 1080 there) could never be learned:
    the owner edited it forever."""
    a, _ = two_tenants
    pa = client.post("/api/projects", json={"name": "Cuts", "goal": "x"}).json()["project"]["id"]
    pb = client.post("/api/projects", json={"name": "Masters", "goal": "x"}).json()["project"]["id"]

    def plan_gate(project, title):
        t = _file(client, title=title, project_id=project)
        worker.tick()
        [g] = [p for p in pending(a, t["id"]) if p["signature"] == "gate:plan:ops"]
        return g

    for i in range(3):
        g = plan_gate(pa, f"Cut {i}")
        final = g["payload"]
        final["task"]["spec"]["args"]["height"] = 720
        _resolve(client, g["id"], final_payload=final)
        _resolve(client, plan_gate(pb, f"Master {i}")["id"])  # 1080 as requested
    with db.tenant_conn(a) as conn:
        compiler.compile(conn, a, reason="manual")
    facts = [p for p in pending(a, kind="fact") if p["payload"]["field"] == "transcode.height"]
    assert [(f["payload"]["scope_ref"], f["payload"]["value"]) for f in facts] == [
        (f"project:{pa}", 720)]  # fmt: skip
    assert plan_gate(pa, "Cut 9")["payload"]["task"]["spec"]["args"]["height"] == 720
    assert plan_gate(pb, "Master 9")["payload"]["task"]["spec"]["args"]["height"] == 1080


def test_a_replaced_vote_counts_in_a_value_rows_total(client, two_tenants):
    """Bug (in the replace fix, found by the noisy owner): a value first chosen
    at re-plans got support from each replaced vote but never a total, so
    noise alone reached "3 of 3" and raised a contrary fact. Every task counts
    once in every value row's N."""
    a, _ = two_tenants
    from backend.tools import _test_tool  # noqa: F401

    ids = []
    for i in range(3):  # three first votes, all as proposed
        t = _file(client, title=f"Echo {i}", spec={"tool": "_test", "args": {"echo": "hi"}})
        worker.tick()
        [g] = pending(a, t["id"])
        _resolve(client, g["id"])
        ids.append(t["id"])
    worker.tick()
    for tid in ids:  # then each result is sent back and re-planned to "bye"
        [rv] = pending(a, tid)
        _resolve(client, rv["id"], decision="reject", note="no")
        worker.tick()
        [g] = pending(a, tid)
        final = g["payload"]
        final["task"]["spec"]["args"]["echo"] = "bye"
        _resolve(client, g["id"], final_payload=final)
    rows = _corrections(a, "arg:_test.echo=")
    assert rows == {'arg:_test.echo="bye"': (3, 3)}, rows


def test_a_replace_reads_the_earlier_vote_from_what_ran(client, two_tenants):
    """Bug (found by the noisy owner): a re-plan gate re-proposes the args with
    priors applied (720), so the diff's "before" is not what the task ran with
    (480). Choosing 480 again gave 480 a second vote for the same task and
    took one from 720 — two such tasks and noise had a "3 of 3"."""
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        from backend import packs

        packs.install(conn, a, "media")
    make_prior(a, facet="media", field="transcode.height", value=720, confirmed=True)
    t = _file(client, spec={"tool": "media.transcode",
                            "args": {"input": "sample", "height": 1080}})  # fmt: skip
    worker.tick()

    def edit_plan_to_480():
        [g] = pending(a, t["id"])
        assert g["payload"]["task"]["spec"]["args"]["height"] == 720  # the prior proposes 720
        final = g["payload"]
        final["task"]["spec"]["args"]["height"] = 480
        _resolve(client, g["id"], final_payload=final)

    edit_plan_to_480()
    worker.tick()
    [rv] = pending(a, t["id"])
    _resolve(client, rv["id"], decision="reject", note="the file looks off")
    worker.tick()
    edit_plan_to_480()  # the same choice again: the task's vote does not change
    rows = _corrections(a, "arg:media.transcode.height=")
    assert rows['arg:media.transcode.height=480'] == (1, 1), rows
