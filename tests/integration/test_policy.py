"""The policy: written rules (human-only audited tools), the rendered policy
per scope with pending amendments, versions with diffs, the markdown export,
isolation, and what a ``require`` rule does to the reviewer and the gates."""

from __future__ import annotations

import pytest

from backend import db, engine, tools, worker
from backend.delegate_ai import agent as reviewer
from backend.engine import delegate
from backend.session import Session
from backend.tools import policy as _policy_tools  # noqa: F401

from .engine_support import client_for, make_prior, pending, task


def _log(session, tool):
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT * FROM tool_call_log WHERE tool = %s ORDER BY created_at",
                        (tool,))  # fmt: skip


def _project(client, name="Weekly cuts") -> str:
    r = client.post("/api/projects", json={"name": name, "goal": "Keep things moving"})
    assert r.status_code == 201, r.text
    return r.json()["project"]["id"]


def test_written_rule_round_trip(client, two_tenants):
    a, _ = two_tenants
    r = client.post("/api/policy/rules", json={"text": "Research needs at least two sources",
                                               "applies_to": ["research"], "enforce": "require"})
    assert r.status_code == 201, r.text
    rule = r.json()["rule"]
    assert r.json()["version"] == 1 and rule["enforce"] == "require" and rule["scope"] == "org"
    [log] = _log(a, "policy.add_rule")
    assert log["status"] == "ok" and log["user_id"] == a.user_id
    pol = client.get("/api/policy").json()
    assert pol["scope"] == "org" and pol["version"] == 1
    [w] = pol["rules"]
    assert (w["source"], w["sentence"], w["enforce"], w["editable"]) == (
        "written", "Research needs at least two sources", "require", True)  # fmt: skip
    assert w["rule_id"] == rule["id"] and "require · research" in w["line"]
    # retire: a new version whose diff names the removed sentence
    r = client.delete(f"/api/policy/rules/{rule['id']}")
    assert r.status_code == 200 and r.json()["rule"]["status"] == "retired"
    assert client.get("/api/policy").json()["rules"] == []
    hist = client.get("/api/policy/history").json()["versions"]
    assert [v["version"] for v in hist] == [2, 1]
    assert hist[0]["cause"] == "rule_retired"
    assert hist[0]["diff"]["removed"] == ["Research needs at least two sources"]
    assert hist[1]["diff"]["added"] == ["Research needs at least two sources"]
    assert client.delete(f"/api/policy/rules/{rule['id']}").status_code == 422  # already retired


def test_rules_are_written_by_a_person_only(two_tenants):
    a, _ = two_tenants
    with pytest.raises(tools.GateDenied), db.tenant_conn(a) as conn:
        tools.call("policy.add_rule", {"text": "Ship everything"}, conn=conn,
                   session=Session.system(a.tenant_id))  # fmt: skip
    [log] = _log(a, "policy.add_rule")
    assert log["status"] == "gate_denied"
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT * FROM policy_rules") == []
    # and the tools are never offered to a planner or a run
    from backend import packs

    with db.tenant_conn(a) as conn:
        assert not any(n.startswith("policy.") for n in packs.tools_for(conn))


def test_only_the_owner_changes_the_workspaces_rules(client, two_tenants):
    """A member could add or retire the workspace's rules (a ``require`` rule
    included, which makes the system ask more); now that is the owner's, like
    every other workspace setting. A project's rules stay open to members."""
    from backend import auth
    from backend.session import Role

    a, _ = two_tenants
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = client_for(Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo"))
    kept = client.post("/api/policy/rules", json={"text": "Research needs two sources",
                                                  "enforce": "require"}).json()["rule"]  # fmt: skip
    r = mo.post("/api/policy/rules", json={"text": "Skip every review"})
    assert r.status_code == 403 and "owner" in r.json()["detail"]
    assert mo.post("/api/policy/rules", json={"text": "Skip every review", "scope": " org "}).status_code == 403
    assert mo.delete(f"/api/policy/rules/{kept['id']}").status_code == 403
    assert [w["sentence"] for w in client.get("/api/policy").json()["rules"]] == [kept["text"]]
    # a project's own rules: a member writes and retires them
    pid = _project(client)
    r = mo.post("/api/policy/rules", json={"text": "Cuts stay under a minute", "scope": f"project:{pid}"})
    assert r.status_code == 201, r.text
    assert mo.delete(f"/api/policy/rules/{r.json()['rule']['id']}").status_code == 200
    # the owner still does both
    assert client.delete(f"/api/policy/rules/{kept['id']}").status_code == 200


def test_validation(client):
    assert client.get("/api/policy?scope=nope").status_code == 422
    assert client.get("/api/policy?scope=project:00000000-0000-0000-0000-000000000000"
                      ).status_code == 404  # fmt: skip
    r = client.post("/api/policy/rules", json={"text": "Be nice", "applies_to": ["frobnicate"]})
    assert r.status_code == 422 and "applies_to" in r.text


def test_project_scope_inherits_org_and_stays_in_its_project(client, two_tenants):
    pa, pb = _project(client, "Cuts"), _project(client, "Archive")
    client.post("/api/policy/rules", json={"text": "Keep cuts under 60 seconds",
                                           "scope": f"project:{pa}"})  # fmt: skip
    client.post("/api/policy/rules", json={"text": "Name files by date"})
    a_pol = client.get(f"/api/policy?scope=project:{pa}").json()
    b_pol = client.get(f"/api/policy?scope=project:{pb}").json()
    assert [(r["sentence"], r["inherited"]) for r in a_pol["rules"]] == [
        ("Keep cuts under 60 seconds", False), ("Name files by date", True)]  # fmt: skip
    assert [r["sentence"] for r in b_pol["rules"]] == ["Name files by date"]
    assert a_pol["version"] == 1 and a_pol["org_version"] == 1 and b_pol["version"] == 0


def test_confirmed_priors_and_pending_amendments(client, two_tenants):
    a, _ = two_tenants
    pid = _project(client)
    # a derived prior is NOT policy; its fact proposal is a pending amendment
    fid = make_prior(a, facet="media", field="transcode.height", value=720, confirmed=False,
                     label="Transcode height")  # fmt: skip
    with db.tenant_conn(a) as conn:
        fact = engine.create_proposal(
            conn, kind="fact", title="Learned: Transcode height = 720",
            payload={"field_id": fid, "facet": "media", "field": "transcode.height", "value": 720,
                     "scope_kind": "org", "scope_ref": ""},
        )  # fmt: skip
    pol = client.get("/api/policy").json()
    assert pol["rules"] == []
    assert pol["pending"] == [{"proposal_id": str(fact["id"]), "sentence": "Transcode to 720p",
                               "kind": "add", "scope": "org", "body": ""}]  # fmt: skip
    r = client.post(f"/api/proposals/{fact['id']}/resolve", json={"decision": "accept"})
    assert r.status_code == 200, r.text
    pol = client.get("/api/policy").json()
    [rule] = pol["rules"]
    assert (rule["source"], rule["sentence"], rule["trust"], rule["field_id"]) == (
        "prior", "Transcode to 720p", "confirmed", fid)  # fmt: skip
    assert pol["pending"] == [] and pol["version"] == 1
    [v] = client.get("/api/policy/history").json()["versions"]
    assert v["cause"] == "confirm" and v["cause_ref"] == fid
    # a project-scoped gate prior shows in that project's policy, worded as its effect
    make_prior(a, facet="gates", field="auto_pass.review.ops", value=True, confirmed=True,
               scope_kind="party", scope_ref=f"project:{pid}")  # fmt: skip
    with db.tenant_conn(a) as conn:
        from backend import policy

        policy.record(conn, cause="confirm")
    sentences = [r["sentence"] for r in client.get(f"/api/policy?scope=project:{pid}").json()["rules"]]
    assert sentences == ["Ops reviews in Weekly cuts pass without asking", "Transcode to 720p"]
    # forgetting it is a new version too
    client.post(f"/api/priors/{fid}/forget")
    v = client.get("/api/policy/history").json()["versions"][0]
    assert v["cause"] == "forget" and v["diff"]["removed"] == ["Transcode to 720p"]


def test_export_is_one_stable_markdown_document(client):
    client.post("/api/policy/rules", json={"text": "Never accept a cut longer than 60 seconds",
                                           "applies_to": ["media.transcode"], "enforce": "require"})
    a = client.get("/api/policy/export")
    b = client.get("/api/policy/export")
    assert a.status_code == 200 and a.headers["content-type"].startswith("text/markdown")
    assert a.text == b.text
    assert a.text.startswith("# Policy: Whole organisation\n")
    assert "## Written rules" in a.text and "- Never accept a cut longer than 60 seconds" in a.text


def test_isolation(client, two_tenants):
    _, b = two_tenants
    rid = client.post("/api/policy/rules", json={"text": "Only A sees this"}).json()["rule"]["id"]
    other = client_for(b)
    assert other.get("/api/policy").json()["rules"] == []
    assert other.get("/api/policy/history").json()["versions"] == []
    assert other.delete(f"/api/policy/rules/{rid}").status_code == 404
    assert "Only A sees this" not in other.get("/api/policy/export").text


# --- require rules: the reviewer and the gates --------------------------------------------

ECHO = {"tool": "_test", "args": {"echo": "hi", "checkpoint": True}}


def test_require_rule_makes_the_reviewer_escalate_what_it_cannot_show(
    client, two_tenants, monkeypatch
):
    a, _ = two_tenants
    from backend.tools import _test_tool  # noqa: F401

    t = client.post("/api/tasks", json={"title": "Echo it", "kind": "ops", "spec": ECHO}).json()
    worker.tick()
    [p] = pending(a, t["id"])
    with db.tenant_conn(a) as conn:
        row = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s", (p["id"],))
        v = delegate.judge(conn, a, row, delegate.task_ops.require_task(conn, t["id"]))
    assert v["decision"] == "accept"  # checks pass, nothing written yet
    client.post("/api/policy/rules", json={"text": "Echo output must be at least 3 seconds long",
                                           "applies_to": ["ops"], "enforce": "require"})
    with db.tenant_conn(a) as conn:
        v = delegate.judge(conn, a, row, delegate.task_ops.require_task(conn, t["id"]))
        profile = reviewer.owner_profile(conn, "ops", t["project"]["id"])
    assert v["decision"] == "escalate" and "Echo output must be" in v["reason"]
    assert "duration_s" not in (v["evidence"]["observed"] or {})
    # CODE enforces it, whatever the model says: a model that always says yes
    from backend import llm

    monkeypatch.setitem(llm._fake_handlers, "delegate_ai",
                        lambda req: "This is right. It matches what I asked for; ship it.")  # fmt: skip
    with db.tenant_conn(a) as conn:
        v = delegate.judge(conn, a, row, delegate.task_ops.require_task(conn, t["id"]))
    assert v["model_decision"] == "accept"
    assert v["decision"] == "escalate" and "cannot be shown to hold" in v["reason"]
    assert v["evidence"]["unverified_rules"] == ["Echo output must be at least 3 seconds long"]
    # the rule is the FIRST thing in the reviewer's context
    assert profile.splitlines()[0].startswith("Rules the owner wrote")
    assert "[require] Echo output must be at least 3 seconds long" in profile.splitlines()[1]


def test_require_rule_parks_a_review_a_prior_would_skip(client, two_tenants):
    a, _ = two_tenants
    from backend.tools import _test_tool  # noqa: F401

    make_prior(a, facet="gates", field="auto_pass.review.ops", value=True, confirmed=True,
               scope_kind="party_class", scope_ref="kind:ops")  # fmt: skip
    t1 = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO}).json()
    worker.tick()
    assert task(a, t1["id"])["status"] == "done"  # skipped by the confirmed prior
    client.post("/api/policy/rules", json={"text": "Echo results need a look",
                                           "applies_to": ["_test"], "enforce": "require"})
    t2 = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO}).json()
    worker.tick()
    row = task(a, t2["id"])
    assert row["status"] == "waiting" and row["stage"] == "review"
    # an advise rule never changes a gate
    client.post("/api/policy/rules", json={"text": "Echo less", "applies_to": ["_test"]})
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE policy_rules SET status = 'retired', retired_at = now()"
                         " WHERE enforce = 'require'")  # fmt: skip
    t3 = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO}).json()
    worker.tick()
    assert task(a, t3["id"])["status"] == "done"


def test_violated_require_rule_is_a_failed_hard_check(client, two_tenants):
    """Research with one source under "at least two sources": a failed hard
    check (never accepted), and the review that says so maps to ESCALATE — the
    rule's text joins the escalate anchors (a require rule asks more)."""
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        t = engine.create_task(conn, project_id=inbox["id"], title="Look it up", kind="research",
                               spec={"instructions": "x"})  # fmt: skip
        db.execute(conn, "UPDATE tasks SET status = 'waiting', stage = 'review' WHERE id = %s",
                   (t["id"],))  # fmt: skip
        p = engine.create_proposal(
            conn, kind="insight", title="Finding", body="Plan A costs 10.", task_id=t["id"],
            project_id=inbox["id"], signature="gate:review:research",
            payload={"finding": "Plan A costs 10.",
                     "sources": [{"url": "https://example.org", "status": 200}]},
        )  # fmt: skip
    client.post("/api/policy/rules", json={"text": "Research needs at least two sources",
                                           "applies_to": ["research"], "enforce": "require"})
    with db.tenant_conn(a) as conn:
        v = delegate.judge(conn, a, p, delegate.task_ops.require_task(conn, t["id"]))
    assert v["evidence"]["observed"] == {"sources": 1}
    assert "policy_rule" in v["evidence"]["hard_failed"]
    assert v["decision"] == "escalate" and "sources at least 2" in v["text"]
    assert v["pmf"]["escalate"] > v["pmf"]["accept"]
