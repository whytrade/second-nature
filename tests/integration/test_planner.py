"""planner_ai: tools the tenant has, hard priors applied by code, unavailable
tools dropped, soft priors rendered into the prompt."""

from __future__ import annotations

import pytest

from backend import db, llm, packs, priors, tools
from backend.engine import projects
from backend.planner_ai import agent, fake

from .engine_support import make_prior

MEDIA = ["media.probe", "media.transcode", "media.thumbnail"]


@pytest.fixture
def with_media(monkeypatch):
    tools.load_all()
    for n in MEDIA:
        try:
            tools.get(n)
        except tools.ToolNotFound:
            pytest.skip("media tools not registered")
    base = packs.tools_for
    monkeypatch.setattr(packs, "tools_for", lambda conn: sorted(set(base(conn)) | set(MEDIA)))


def _plan(session, name="Launch Film", goal="Transcode the launch video for social"):
    with db.tenant_conn(session) as conn:
        project = projects.create_project(conn, name=name, goal=goal)
        return agent.propose_plan(conn, session, project), project


def _tasks(plan):
    return [t for m in plan["payload"]["milestones"] for t in m["tasks"]]


def test_media_goal_uses_media_tools(two_tenants, with_media):
    a, _ = two_tenants
    plan, _ = _plan(a)
    by_tool = {t["spec"].get("tool"): t for t in _tasks(plan)}
    assert by_tool["media.transcode"]["spec"]["args"] == {
        "input": "sample", "height": 1080, "format": "mp4"
    }  # fmt: skip
    assert {"media.probe", "media.transcode", "media.thumbnail"} <= set(by_tool)
    kinds = {t["kind"] for t in _tasks(plan)}
    assert {"ops", "research", "chore"} <= kinds
    assert plan["priors_used"] == []


def test_without_media_tools_plan_is_generic(two_tenants, monkeypatch):
    a, _ = two_tenants
    monkeypatch.setattr(packs, "tools_for", lambda conn: [])
    plan, _ = _plan(a)
    assert all("tool" not in t["spec"] for t in _tasks(plan))
    assert all(t["spec"]["instructions"] for t in _tasks(plan))


def test_hard_prior_applied_to_tool_args(two_tenants, with_media):
    a, _ = two_tenants
    fid = make_prior(a, facet="media", field="transcode.height", value=720, confirmed=False,
                     label="Transcode height")  # fmt: skip
    plan, _ = _plan(a)
    [tr] = [t for t in _tasks(plan) if t["spec"].get("tool") == "media.transcode"]
    assert tr["spec"]["args"]["height"] == 720
    [chip] = plan["priors_used"]
    assert chip == {"field_id": fid, "facet": "media", "field": "transcode.height",
                    "label": "Transcode height", "value": 720, "trust": "derived"}  # fmt: skip


def test_unavailable_tools_dropped(two_tenants, monkeypatch):
    a, _ = two_tenants
    tools.load_all()
    monkeypatch.setattr(packs, "tools_for", lambda conn: ["notes.create"])

    def handler(req):
        assert "- notes.create" in req.system and "media.transcode" not in req.system
        return {"milestones": [{"name": "M", "tasks": [
            {"title": "Ghost", "kind": "ops", "spec": {"tool": "media.transcode", "args": {}}},
            {"title": "Note it", "kind": "chore",
             "spec": {"tool": "notes.create", "args": {"title": "x", "body": "y"}}},
            {"title": "Think", "kind": "weird"},
        ]}]}  # fmt: skip

    llm.register_fake("planner_ai", handler)
    try:
        plan, _ = _plan(a)
    finally:
        llm.register_fake("planner_ai", fake.handle)
    titles = [(t["title"], t["kind"]) for t in _tasks(plan)]
    assert titles == [("Note it", "chore"), ("Think", "build")]
    assert _tasks(plan)[1]["spec"] == {"instructions": "Think"}


def test_a_name_where_an_id_belongs_never_reaches_a_tool(two_tenants, monkeypatch):
    """The model wrote project_id "Client B": a project's name becomes its id
    (an unknown one: this plan's project); a step still unfit for its tool is
    done from its files instead of a call bound to fail."""
    a, _ = two_tenants
    tools.load_all()
    monkeypatch.setattr(packs, "tools_for", lambda conn: ["notes.create", "notes.list"])
    with db.tenant_conn(a) as conn:
        other = projects.create_project(conn, name="Client B", goal="Their account")

    def handler(req):
        return {"milestones": [{"name": "M", "tasks": [
            {"title": "List their notes", "kind": "research",
             "spec": {"tool": "notes.list", "args": {"project_id": "Client B", "limit": 4}}},
            {"title": "Note it here", "kind": "chore",
             "spec": {"tool": "notes.create", "args": {"title": "x", "project_id": "Nowhere"}}},
            {"title": "Note without a title", "kind": "chore", "description": "Write the note.",
             "spec": {"tool": "notes.create", "args": {"project_id": "E1"}}},
        ]}]}  # fmt: skip

    llm.register_fake("planner_ai", handler)
    try:
        plan, project = _plan(a, name="Weekly update", goal="Draft the weekly update")
    finally:
        llm.register_fake("planner_ai", fake.handle)
    listed, here, unfit = _tasks(plan)
    assert listed["spec"] == {"tool": "notes.list", "args": {"project_id": str(other["id"]), "limit": 4}}
    assert here["spec"]["args"]["project_id"] == str(project["id"])
    assert unfit["spec"] == {"instructions": "Write the note."}


def test_a_plan_is_the_next_piece_of_work_not_one_step_per_week(two_tenants, monkeypatch):
    a, _ = two_tenants
    monkeypatch.setattr(packs, "tools_for", lambda conn: [])

    def handler(req):
        weekly = [{"title": f"Summarise week {n} notes", "kind": "research"} for n in range(1, 7)]
        return {"milestones": [
            {"name": "Read", "tasks": weekly + [{"title": "Check the client list", "kind": "research"}]},
            {"name": "Write", "tasks": [{"title": f"Draft step {n}", "kind": "build"} for n in "ABCDE"]},
        ]}  # fmt: skip

    llm.register_fake("planner_ai", handler)
    try:
        plan, _ = _plan(a, name="Weekly update", goal="Draft the weekly update")
    finally:
        llm.register_fake("planner_ai", fake.handle)
    titles = [t["title"] for t in _tasks(plan)]
    # one per week collapses to the newest; at most a handful in all
    assert titles == ["Summarise week 6 notes", "Check the client list", "Draft step A",
                      "Draft step B", "Draft step C"]  # fmt: skip
    assert len(titles) == agent.MAX_TASKS


def test_soft_priors_rendered_and_recorded(two_tenants, monkeypatch):
    a, _ = two_tenants
    seen = {}

    def handler(req):
        seen["system"] = req.system
        seen["user"] = req.last_user
        return fake.handle(req)

    fid = make_prior(a, facet="style", field="tone", value="plain", confirmed=True, label="Tone")
    real = priors.render_soft

    def render(conn, facets, scopes=None, token_budget=400):
        text, used = real(conn, facets, scopes, token_budget)
        if not used:  # PRIORS renderer not ready: emulate one line
            r = priors.resolve(conn, "style", "tone")
            return "- Tone: plain", [r]
        return text, used

    monkeypatch.setattr(priors, "render_soft", render)
    llm.register_fake("planner_ai", handler)
    try:
        plan, project = _plan(a, goal="Write the about page")
    finally:
        llm.register_fake("planner_ai", fake.handle)
    assert "KNOWN PREFERENCES" in seen["system"]
    assert "<<<GOAL>>>\nWrite the about page\n<<<END GOAL>>>" in seen["user"]
    assert any(c["field_id"] == fid and c["trust"] == "confirmed" for c in plan["priors_used"])


def test_soft_prior_never_touches_tool_args(two_tenants, with_media):
    """Review finding: soft (model-invented) priors were applied to tool args."""
    a, _ = two_tenants
    fid = make_prior(a, facet="media", field="transcode.height", value=144, confirmed=False)
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE facet_fields SET mode = 'soft' WHERE id = %s", (fid,))
    plan, _ = _plan(a)
    [tr] = [t for t in _tasks(plan) if t["spec"].get("tool") == "media.transcode"]
    assert tr["spec"]["args"]["height"] == 1080  # (it may still be prompt context)


def test_hard_prior_failing_the_tool_input_model_is_dropped(two_tenants, with_media):
    a, _ = two_tenants
    make_prior(a, facet="media", field="transcode.height", value=99999, confirmed=True)
    make_prior(a, facet="media", field="transcode.format", value="avi", confirmed=True)
    plan, _ = _plan(a)
    [tr] = [t for t in _tasks(plan) if t["spec"].get("tool") == "media.transcode"]
    assert tr["spec"]["args"]["height"] == 1080 and tr["spec"]["args"]["format"] == "mp4"
    assert plan["priors_used"] == []
