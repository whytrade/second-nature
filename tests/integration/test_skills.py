"""Skills end to end (facet ``how``: how a kind of job gets done here) on real
Postgres with the fake model: runs a person accepted as first handed in →
one skill, with nothing raised; the next run of that job gets it in its
prompt (fenced) and records it; revisions add to ``avoid`` and, repeated,
forget it; a skill never changes a gate; tenants never see each other's."""

from __future__ import annotations

import pytest

from backend import db, engine, llm, worker
from backend.engine import gates
from backend.engine.projects import create_project
from backend.engine.proposals import resolve_proposal
from backend.priors import skills
from backend.priors_ai import agent
from backend.priors_ai.skills import compile_skills
from backend.runner_ai import fake as runner_fake

from .engine_support import checkpoints, kinds, make_prior, pending


@pytest.fixture
def prompts(monkeypatch):
    """Every system prompt the runner is given."""
    seen: list[str] = []

    def capture(req):
        seen.append(req.system)
        return runner_fake.handle(req)

    monkeypatch.setitem(llm._fake_handlers, "runner_ai", capture)
    return seen


def project(session, name="Newsletter"):
    with db.tenant_conn(session) as conn:
        return create_project(conn, name=name)


def add_task(session, proj, title="Draft the weekly update", kind="build"):
    with db.tenant_conn(session) as conn:
        return engine.insert_task(
            conn, project_id=proj["id"], title=title, kind=kind, stage="run",
            spec={"instructions": f"{title} for our clients"},
        )  # fmt: skip


def review(session, task_id, decision="accept", note=None):
    """A person decides the task's pending review gate."""
    [p] = [p for p in pending(session, task_id) if (p["signature"] or "").startswith("gate:review:")]
    with db.tenant_conn(session) as conn:
        resolve_proposal(conn, session, p["id"], decision, note=note)
    return p


def smooth_run(session, proj, title="Draft the weekly update", kind="build"):
    t = add_task(session, proj, title, kind)
    worker.tick()
    review(session, t["id"])
    return t


def skill_rows(session):
    with db.tenant_conn(session) as conn:
        return skills.skill_rows(conn)


def the_skill(session):
    [row] = [r for r in skill_rows(session) if r["forgotten_at"] is None]
    return row


def started(session, task_id):
    return [c for c in checkpoints(session, task_id) if c["kind"] == "started"]


def how_proposals(session):
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT * FROM proposals WHERE payload ->> 'facet' = 'how'"
            " OR (source_app = 'priors_ai' AND kind <> 'fact')",
        )


@pytest.fixture
def a(make_tenant):
    return make_tenant("Acme")


# --- learning it ------------------------------------------------------------------


def test_three_smooth_runs_make_one_skill_and_raise_nothing(a, prompts):
    proj = project(a)
    for _ in range(2):
        smooth_run(a, proj)
    assert skill_rows(a) == []  # two are not enough
    smooth_run(a, proj)

    row = the_skill(a)  # compiled by the resolve's own maybe_compile
    # the job by its words, not the task's kind
    assert row["field"] == "job.update" and row["mode"] == "soft" and row["trust"] == "derived"
    assert (row["scope_kind"], row["scope_ref"]) == ("party", f"project:{proj['id']}")
    v = row["derived_value"]
    assert v["when"] == "Draft the weekly update" and v["steps"] and v["avoid"] == []
    assert (v["support"], v["total"]) == (3, 3) and row["confirmed_at"] is None
    assert row["label"] == "Draft the weekly update" and row["derived_support"] == 3
    assert how_proposals(a) == []  # nothing to accept, no question, no notice

    # compiling again with nothing new changes nothing and still raises nothing
    with db.tenant_conn(a) as conn:
        n = db.query_one(conn, "SELECT count(*) AS n FROM proposals")["n"]
        assert compile_skills(conn) == 0
        assert db.query_one(conn, "SELECT count(*) AS n FROM proposals")["n"] == n


def test_the_fourth_run_gets_it_fenced_in_its_prompt_and_records_it(a, prompts):
    proj = project(a)
    plain = [smooth_run(a, proj) for _ in range(3)]
    assert all("<<<HOW" not in s for s in prompts)  # nobody had it before it existed
    assert all("skill" not in started(a, t["id"])[0]["data"] for t in plain)
    row = the_skill(a)

    t = add_task(a, proj)
    worker.tick()
    system = prompts[-1]
    assert "HOW THIS KIND OF JOB WAS DONE HERE BEFORE" in system
    fenced = system.split("<<<HOW\n", 1)[1].split("\nHOW>>>", 1)[0]
    assert "Job: Draft the weekly update" in fenced and "- Start from the request as written" in fenced
    assert started(a, t["id"])[0]["data"]["skill"] == str(row["id"])
    # the result is reviewed exactly as without it
    [p] = pending(a, t["id"])
    assert p["signature"] == "gate:review:build"


def test_the_planner_reads_them_fenced_and_never_as_a_chip(a, prompts):
    from backend.planner_ai import agent as planner  # noqa: PLC0415

    proj = project(a)
    for _ in range(3):
        smooth_run(a, proj)
    with db.tenant_conn(a) as conn:
        system, used = planner.build_system(conn, proj, [])
        elsewhere, _ = planner.build_system(conn, create_project(conn, name="Elsewhere"), [])
    fenced = system.split("<<<HOW\n", 1)[1].split("\nHOW>>>", 1)[0]
    assert fenced.startswith("- Draft the weekly update: Start from the request as written")
    assert all(r.facet != "how" for r in used)
    assert "<<<HOW" not in elsewhere  # a project skill stays in its project


def test_another_kind_of_job_does_not_get_it(a, prompts):
    proj = project(a)
    for _ in range(3):
        smooth_run(a, proj)
    t = add_task(a, proj, "Look into venue options", kind="research")
    worker.tick()
    assert "skill" not in started(a, t["id"])[0]["data"]
    other = project(a, "Events")
    t2 = add_task(a, other)  # same kind, another project: that project has no skill
    worker.tick()
    assert "skill" not in started(a, t2["id"])[0]["data"]


def test_revisions_add_to_avoid_and_repeated_revision_forgets_it(a, prompts):
    proj = project(a)
    for _ in range(3):
        smooth_run(a, proj)
    t = add_task(a, proj)
    worker.tick()
    review(a, t["id"], "reject", note="Too formal, use first names")
    row = the_skill(a)
    assert row["trust"] == "derived"
    assert row["derived_value"]["avoid"] == ["Too formal, use first names"]

    worker.tick()  # run 2, made with the skill again (avoid included)
    assert "- Too formal, use first names" in prompts[-1]
    assert started(a, t["id"])[-1]["data"]["skill"] == str(row["id"])
    review(a, t["id"], "reject", note="Still stiff")
    row = the_skill(a)
    assert row["trust"] == "stale"  # 3 smooth − 2 sent back < the stale line: forgotten quietly
    assert how_proposals(a) == []
    with db.tenant_conn(a) as conn:
        assert skills.match(conn, t) is None

    worker.tick()  # run 3: no skill any more
    assert "<<<HOW" not in prompts[-1]
    assert "skill" not in started(a, t["id"])[-1]["data"]


def test_a_removed_skill_needs_fresh_runs_twice_over(a, prompts, client_a):
    proj = project(a)
    for _ in range(3):
        smooth_run(a, proj)
    row = the_skill(a)
    r = client_a.post(f"/api/priors/{row['id']}/forget")
    assert r.status_code == 200 and r.json()["forgotten"] is True
    for _ in range(3):
        smooth_run(a, proj)
    assert skill_rows(a)[0]["forgotten_at"] is not None  # 3 fresh are not enough now
    for _ in range(3):
        smooth_run(a, proj)
    row = the_skill(a)
    assert row["derived_value"]["support"] == 6  # only runs since the removal count


@pytest.fixture
def client_a(a):
    from .engine_support import client_for

    return client_for(a)


def test_same_job_in_two_projects_becomes_one_org_skill(a, prompts):
    p1, p2 = project(a, "Newsletter"), project(a, "Clients")
    for _ in range(3):
        smooth_run(a, p1)
    for _ in range(3):
        smooth_run(a, p2)
    live = [r for r in skill_rows(a) if r["trust"] != "stale" and r["forgotten_at"] is None]
    assert [(r["scope_kind"], r["field"]) for r in live] == [("org", "job.update")]
    assert live[0]["derived_value"]["support"] == 6
    t = add_task(a, project(a, "Third"))  # the organisation's skill covers a new project too
    worker.tick()
    assert started(a, t["id"])[0]["data"]["skill"] == str(live[0]["id"])


def live_rows(session):
    return [r for r in skill_rows(session) if r["trust"] != "stale" and r["forgotten_at"] is None]


def test_runs_spread_over_projects_pool_into_one_org_skill(a, prompts):
    p1, p2 = project(a, "Newsletter"), project(a, "Clients")
    for _ in range(2):
        smooth_run(a, p1)
    assert skill_rows(a) == []  # two in one project are not enough
    for _ in range(2):
        smooth_run(a, p2)
    [row] = live_rows(a)  # 2 + 2 count together, toward the workspace's skill
    assert (row["scope_kind"], row["field"]) == ("org", "job.update")
    assert row["derived_value"]["support"] == 4 and row["derived_value"]["total"] == 4
    assert how_proposals(a) == []  # still nothing to accept
    t = add_task(a, project(a, "Third"))  # it covers a project that had none of the runs
    worker.tick()
    assert started(a, t["id"])[0]["data"]["skill"] == str(row["id"])


def test_a_project_doing_it_its_own_way_keeps_its_own_skill(a, prompts, monkeypatch):
    from backend.priors_ai import fake as priors_fake  # noqa: PLC0415

    def apart(req):  # the model says no shape is the same job as another
        out = priors_fake.handle(req)
        for s in out.get("skills") or []:
            s["same_as"] = None
        return out

    monkeypatch.setitem(llm._fake_handlers, "priors_ai", apart)
    p1, p2, p3 = project(a, "Newsletter"), project(a, "Clients"), project(a, "Events")
    for _ in range(3):
        smooth_run(a, p1)  # enough alone: its own skill
    smooth_run(a, p2)
    smooth_run(a, p3)
    smooth_run(a, p2)  # 2 + 1 elsewhere pool
    by_scope = {(r["scope_kind"], r["scope_ref"]): r for r in live_rows(a)}
    own, org = by_scope[("party", f"project:{p1['id']}")], by_scope[("org", "")]
    assert len(by_scope) == 2
    assert own["derived_value"]["support"] == 3 and org["derived_value"]["support"] == 3
    t1, t3 = add_task(a, p1), add_task(a, p3)
    worker.tick()
    assert started(a, t1["id"])[0]["data"]["skill"] == str(own["id"])
    assert started(a, t3["id"])[0]["data"]["skill"] == str(org["id"])


def test_the_cap_drops_the_least_supported(a, prompts, monkeypatch):
    monkeypatch.setenv("PRIORS_SKILL_CAP", "1")
    p1, p2 = project(a, "Newsletter"), project(a, "Events")
    for _ in range(3):
        smooth_run(a, p1, "Draft the weekly update")
    for _ in range(4):
        smooth_run(a, p2, "Look into venues", kind="research")
    live = [r for r in skill_rows(a) if r["trust"] != "stale" and r["forgotten_at"] is None]
    assert [(r["field"], r["derived_support"]) for r in live] == [("job.look-venue", 4)]


# --- it can never gate -------------------------------------------------------------


def test_a_skill_never_changes_a_gate(a, prompts):
    import backend.tools.priors  # noqa: F401, PLC0415 — registers priors.confirm
    from backend import tools  # noqa: PLC0415

    proj = project(a)
    probe = {"id": None, "project_id": proj["id"], "kind": "build", "title": "Draft the weekly update",
             "description": "", "spec": {"instructions": "Draft it"}, "gate_policy": None}  # fmt: skip

    def outcomes():
        with db.tenant_conn(a) as conn:
            return [(s, bool(gates.needs_human(conn, probe, s)), gates.needs_human(conn, probe, s).prior)
                    for s in ("plan", "run", "review", "approve")]  # fmt: skip

    without = outcomes()
    for _ in range(3):
        smooth_run(a, proj)
    row = the_skill(a)
    assert outcomes() == without
    # even confirmed through the door, and even under a gate's field name
    with db.tenant_conn(a) as conn:
        tools.call("priors.confirm", {"field_id": str(row["id"])}, conn=conn, session=a)
    make_prior(a, facet="how", field="auto_pass.review.build", value=True, confirmed=True)
    make_prior(a, facet="how", field="auto_pass.plan.build", value=True, confirmed=True)
    assert outcomes() == without

    t = add_task(a, proj)
    worker.tick()  # made with the confirmed skill … and its result still waits for a person
    assert started(a, t["id"])[0]["data"]["skill"] == str(row["id"])
    [p] = pending(a, t["id"])
    assert p["signature"] == "gate:review:build"
    assert "delegated" not in kinds(a, t["id"]) and "auto_approved" not in kinds(a, t["id"])
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT status FROM tasks WHERE id = %s", (t["id"],))["status"] == "waiting"


# --- tenants -------------------------------------------------------------------------


def test_tenants_never_see_each_others_skills(two_tenants, prompts):
    a, b = two_tenants
    pa = project(a)
    for _ in range(3):
        smooth_run(a, pa)
    assert the_skill(a)
    pb = project(b)  # same name, same kind of job
    t = add_task(b, pb)
    worker.tick()
    assert "<<<HOW" not in prompts[-1] and "skill" not in started(b, t["id"])[0]["data"]
    assert skill_rows(b) == []
    with db.tenant_conn(b) as conn:
        assert skills.load_outcomes(conn, _long_ago()) == []
        assert compile_skills(conn) == 0
        assert agent.compile(conn, b)["changed"] == 0
    assert skill_rows(b) == []


def _long_ago():
    from datetime import UTC, datetime  # noqa: PLC0415

    return datetime(2000, 1, 1, tzinfo=UTC)


# --- what people asked for, at once and across projects -------------------------------


@pytest.mark.parametrize("model_says_nothing", [False, True])
def test_a_send_back_then_accept_shapes_the_next_run_of_the_same_job_anywhere(
    a, prompts, monkeypatch, model_says_nothing
):
    if model_says_nothing:  # a small model that gives nothing usable: code writes it
        monkeypatch.setitem(llm._fake_handlers, "priors_ai", lambda req: {"skills": []})
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
    t = add_task(a, inbox, "Write this week's update for Client A")  # typed on Home
    worker.tick()
    review(a, t["id"], "reject", note="Client A likes short bullet points, not a letter")
    worker.tick()
    review(a, t["id"])  # accepted after it was sent back with words

    [row] = live_rows(a)
    assert (row["scope_kind"], row["field"]) == ("org", "job.client-update")
    assert "Client A likes short bullet points, not a letter" in row["derived_value"]["avoid"]
    assert row["trust"] == "derived" and row["confirmed_at"] is None
    assert how_proposals(a) == []  # nothing to accept or rate

    # the same job in a project, for another client, made in another kind: it gets the words
    t2 = add_task(a, project(a, "Clients"), "Write this week's update for Client C", kind="chore")
    worker.tick()
    assert "- Client A likes short bullet points, not a letter" in prompts[-1]
    assert started(a, t2["id"])[0]["data"]["skill"] == str(row["id"])
    [p] = pending(a, t2["id"])
    assert p["signature"] == "gate:review:chore"  # still reviewed by a person
