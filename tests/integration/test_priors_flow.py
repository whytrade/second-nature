"""Priors end to end against real Postgres: feed → compile → derived → confirm
→ recompile, contest, forget, decay, onboarding suggestions, RLS, safety."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend import db, engine, packs, priors, tools
from backend.priors import confirm as door
from backend.priors import store
from backend.priors_ai import agent
from backend.session import Session

REPO = Path(__file__).resolve().parents[2]


# --- helpers -----------------------------------------------------------------


def transcode(title="Shrink clip", height=1080):
    return {
        "title": title,
        "kind": "ops",
        "spec": {"tool": "media.transcode", "args": {"input": "in.mp4", "height": height}},
    }


def plan(*tasks):
    return {"milestones": [{"name": "Media", "tasks": list(tasks or [transcode()])}]}


def resolve(conn, session, proposal, decision="accept", final=None):
    out = priors.record_resolution(
        conn, proposal=proposal, decision=decision, final_payload=final, session=session
    )
    status = {"accept": "accepted", "reject": "rejected", "answer": "answered"}[decision]
    db.execute(
        conn,
        "UPDATE proposals SET status = %s, edited = %s, delta = %s, decided_at = now() WHERE id = %s",
        (status, out["edited"], db.Jsonb(out["delta"]), proposal["id"]),
    )
    return out


def resolve_plan(session, before=1080, after=720, decision="accept", tasks=None):
    """One resolution per transaction, like the engine's resolve endpoint."""
    with db.tenant_conn(session) as conn:
        payload = plan(*(tasks or [transcode(height=before)]))
        p = engine.create_proposal(
            conn, kind="plan", title=f"Plan {before}->{after}", payload=payload, source_app="test"
        )
        final = None
        if after != before:
            final = plan(*[{**t, "spec": {**t["spec"], "args": {**t["spec"]["args"], "height": after}}}
                           for t in (tasks or [transcode(height=before)])])
        return p, resolve(conn, session, p, decision, final)


def resolve_gate(session, project_id, decision="accept", edited=False, stage="review", kind="ops"):
    with db.tenant_conn(session) as conn:
        p = engine.create_proposal(
            conn,
            kind="change",
            title=f"Review {kind}",
            payload={"summary": "done"},
            project_id=project_id,
            signature=f"gate:{stage}:{kind}",
            source_app="test",
        )
        final = {"summary": "done, with a fix"} if edited else None
        return resolve(conn, session, p, decision, final)


def engine_resolve(conn, session, proposal_id, decision, final=None):
    from backend.engine.proposals import resolve_proposal  # noqa: PLC0415

    return resolve_proposal(conn, session, proposal_id, decision, final_payload=final)


def compile_now(session, reason="manual"):
    with db.tenant_conn(session) as conn:
        return agent.compile(conn, session, reason=reason)


def field(session, facet="media", name="transcode.height", scope=("org", "")):
    with db.tenant_conn(session) as conn:
        return store.find_field(conn, facet, name, *scope)


def facts(session, status="pending"):
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT * FROM proposals WHERE kind = 'fact' AND status = %s ORDER BY created_at",
            (status,),
        )


def corrections(session, prefix=""):
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT * FROM corrections WHERE starts_with(signature, %s) ORDER BY signature",
            (prefix,),
        )


def tool_confirm(session, field_id, value=None):
    import backend.tools.priors  # noqa: F401 — registers priors.confirm/forget

    payload = {"field_id": str(field_id)}
    if value is not None:
        payload["value"] = value
    with db.tenant_conn(session) as conn:
        return tools.call("priors.confirm", payload, conn=conn, session=session)


def tool_forget(session, field_id):
    import backend.tools.priors  # noqa: F401

    with db.tenant_conn(session) as conn:
        return tools.call("priors.forget", {"field_id": str(field_id)}, conn=conn, session=session)


@pytest.fixture
def a(make_tenant):
    return make_tenant("Acme")


# --- feed ----------------------------------------------------------------------


def test_feed_dedups_into_one_signature_with_honest_counts(a):
    ids = [resolve_plan(a, 1080, 720)[0]["id"] for _ in range(3)]
    rows = corrections(a, "arg:")
    assert len(rows) == 1
    r = rows[0]
    assert r["signature"] == "arg:media.transcode.height=720"
    assert (r["facet"], r["field"], r["kind"]) == ("media", "transcode.height", "edit")
    assert (r["support"], r["total"], r["from_value"], r["to_value"]) == (3, 3, 1080, 720)
    assert r["evidence"] == [str(i) for i in ids]

    # an unchanged accept of 720 supports it; an unchanged 1080 counts toward N only
    resolve_plan(a, 720, 720)
    resolve_plan(a, 1080, 1080)
    r = corrections(a, "arg:")[0]
    assert (r["support"], r["total"]) == (4, 5)
    # a reject counts toward N only
    resolve_plan(a, 720, 720, decision="reject")
    r = corrections(a, "arg:")[0]
    assert (r["support"], r["total"]) == (4, 6)
    # nothing generic was recorded for arg edits
    assert corrections(a, "edit:") == []


def test_one_plan_with_many_tasks_counts_once(a):
    tasks = [transcode(f"Clip {i}") for i in range(3)]
    resolve_plan(a, 1080, 720, tasks=tasks)
    r = corrections(a, "arg:")[0]
    assert (r["support"], r["total"]) == (1, 1)


def test_reordering_is_not_a_correction(a):
    t1, t2 = transcode("A"), {"title": "B", "kind": "chore"}
    with db.tenant_conn(a) as conn:
        p = engine.create_proposal(conn, kind="plan", title="P", payload=plan(t1, t2))
        out = resolve(conn, a, p, final=plan(t2, t1))
    assert out == {"edited": False, "delta": {}}
    assert corrections(a) == []


def test_other_edits_are_kept_generically(a):
    with db.tenant_conn(a) as conn:
        p = engine.create_proposal(
            conn, kind="plan", title="P", payload=plan({"title": "Draft", "kind": "chore"})
        )
        out = resolve(conn, a, p, final=plan({"title": "Draft", "kind": "research"}))
    assert out["edited"]
    rows = corrections(a, "edit:")
    assert [r["signature"] for r in rows] == ["edit:plan:milestones[].tasks[].kind"]
    assert (rows[0]["facet"], rows[0]["from_value"], rows[0]["to_value"]) == (
        "edits",
        "chore",
        "research",
    )


def test_gate_signals(a):
    with db.tenant_conn(a) as conn:
        project = engine.default_inbox_project(conn)
    pid = project["id"]
    for _ in range(3):
        resolve_gate(a, pid)
    resolve_gate(a, pid, edited=True)
    resolve_gate(a, pid, decision="reject")
    (r,) = corrections(a, "gate:")
    assert r["signature"] == "gate:review:ops:accept_unchanged"
    assert (r["facet"], r["field"]) == ("gates", "auto_pass.review.ops")
    assert (r["scope_kind"], r["scope_ref"]) == ("party", f"project:{pid}")
    assert (r["support"], r["total"], r["to_value"]) == (3, 5, True)


# --- compile → confirm → recompile ---------------------------------------------


def test_compile_confirm_recompile_keeps_confirmed(a):
    for _ in range(2):
        resolve_plan(a)
    assert compile_now(a) == {"changed": 0}  # below the support threshold
    resolve_plan(a)
    assert compile_now(a)["changed"] == 1

    f = field(a)
    assert (f["trust"], f["derived_value"], f["confirmed_value"]) == ("derived", 720, None)
    assert (f["derived_support"], f["derived_total"], f["source"], f["mode"]) == (
        3,
        3,
        "compiler",
        "hard",
    )
    (fact,) = facts(a)
    assert fact["title"] == f"Learned: {f['label']} = 720"
    assert fact["source_app"] == "priors_ai"
    assert fact["payload"]["field_id"] == str(f["id"])
    assert {k: fact["payload"][k] for k in ("facet", "field", "value", "support", "total")} == {
        "facet": "media",
        "field": "transcode.height",
        "value": 720,
        "support": 3,
        "total": 3,
    }
    # recompiling the same evidence raises nothing new
    assert compile_now(a) == {"changed": 0}
    assert len(facts(a)) == 1

    with db.tenant_conn(a) as conn:
        r = priors.resolve(conn, "media", "transcode.height")
        assert (r.value, r.trust) == (720, "derived")
        # safety: a derived value is invisible to gates
        assert priors.resolve_confirmed(conn, "media", "transcode.height") is None

    out = tool_confirm(a, f["id"])
    assert (out.trust, out.value) == ("confirmed", 720)
    assert facts(a) == [] and len(facts(a, "accepted")) == 1

    compile_now(a)
    f = field(a)
    assert (f["trust"], f["confirmed_value"]) == ("confirmed", 720)
    with db.tenant_conn(a) as conn:
        assert priors.resolve_confirmed(conn, "media", "transcode.height").value == 720
        audit = db.query(conn, "SELECT * FROM tool_call_log WHERE tool = 'priors.confirm'")
        assert len(audit) == 1 and audit[0]["status"] == "ok"


def test_disagreeing_recompile_contests_and_parks_a_fact(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    tool_confirm(a, field(a)["id"])
    # the habit moves to 480
    for _ in range(4):
        resolve_plan(a, 720, 480)
    assert compile_now(a)["changed"] == 1
    f = field(a)
    assert (f["trust"], f["confirmed_value"], f["derived_value"]) == ("contested", 720, 480)
    (fact,) = facts(a)
    assert fact["payload"]["value"] == 480 and fact["payload"]["contested"] is True
    with db.tenant_conn(a) as conn:
        r = priors.resolve(conn, "media", "transcode.height")
        assert (r.value, r.trust) == (720, "contested")  # the human value still wins

    # rejecting the fact (through the engine's resolve) keeps the confirmed
    # value; the same recompile does not re-contest
    with db.tenant_conn(a) as conn:
        engine_resolve(conn, a, fact["id"], "reject")
    f = field(a)
    assert (f["trust"], f["confirmed_value"]) == ("confirmed", 720)
    assert compile_now(a) == {"changed": 0}
    assert facts(a) == []


def test_contest_accepted_adopts_derived(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    tool_confirm(a, field(a)["id"])
    for _ in range(4):
        resolve_plan(a, 720, 480)
    compile_now(a)
    out = tool_confirm(a, field(a)["id"])  # confirm as-is = adopt the new derived value
    assert (out.trust, out.value) == ("confirmed", 480)
    assert facts(a) == []


def test_edit_then_confirm(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    out = tool_confirm(a, field(a)["id"], value=540)
    assert (out.trust, out.value) == ("confirmed", 540)
    (closed,) = facts(a, "accepted")
    assert closed["edited"] is True and closed["final_payload"]["value"] == 540
    # derived 720 was already seen and overridden: no contest on recompile
    compile_now(a)
    assert field(a)["trust"] == "confirmed" and facts(a) == []


def test_forget_needs_fresh_evidence(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    f = field(a)
    out = tool_forget(a, f["id"])
    assert out.forgotten and out.value is None
    assert facts(a) == [] and len(facts(a, "rejected")) == 1
    with db.tenant_conn(a) as conn:
        assert priors.resolve(conn, "media", "transcode.height") is None
    # recompiling the old evidence does not bring it back
    assert compile_now(a) == {"changed": 0}
    assert field(a)["forgotten_at"] is not None
    # fresh evidence does — twice as much, because a person declined it once
    for _ in range(3):
        resolve_plan(a)
    assert compile_now(a) == {"changed": 0}
    for _ in range(3):
        resolve_plan(a)
    assert compile_now(a)["changed"] == 1
    f = field(a)
    assert f["forgotten_at"] is None and f["derived_value"] == 720 and f["trust"] == "derived"
    assert len(facts(a)) == 1


def test_rejecting_a_derived_fact_forgets_it(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    (fact,) = facts(a)
    with db.tenant_conn(a) as conn:
        engine_resolve(conn, a, fact["id"], "reject")
        assert priors.resolve(conn, "media", "transcode.height") is None
    assert field(a)["forgotten_at"] is not None
    assert facts(a, "rejected")[0]["id"] == fact["id"]


def test_accepting_a_fact_through_the_engine_confirms(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    (fact,) = facts(a)
    with db.tenant_conn(a) as conn:
        engine_resolve(conn, a, fact["id"], "accept", {**fact["payload"], "value": 540})
        r = priors.resolve_confirmed(conn, "media", "transcode.height")
        assert (r.value, r.trust) == (540, "confirmed")
    assert facts(a, "accepted")[0]["id"] == fact["id"]


def test_gate_prior_only_auto_passes_once_confirmed(a):
    with db.tenant_conn(a) as conn:
        pid = engine.default_inbox_project(conn)["id"]
    for _ in range(3):
        resolve_gate(a, pid)
    compile_now(a)
    scope = ("party", f"project:{pid}")
    f = field(a, "gates", "auto_pass.review.ops", scope)
    assert (f["trust"], f["derived_value"]) == ("derived", True)
    (fact,) = facts(a)
    assert str(fact["project_id"]) == str(pid)
    with db.tenant_conn(a) as conn:
        assert priors.resolve_confirmed(conn, "gates", "auto_pass.review.ops", [scope]) is None
        assert priors.resolve(conn, "gates", "auto_pass.review.ops", [scope]).value is True
    tool_confirm(a, f["id"])
    with db.tenant_conn(a) as conn:
        r = priors.resolve_confirmed(conn, "gates", "auto_pass.review.ops", [scope])
        assert (r.value, r.trust, r.scope_kind) == (True, "confirmed", "party")
        # other projects are not covered
        assert priors.resolve_confirmed(conn, "gates", "auto_pass.review.ops") is None


def test_confirmed_at_org_beats_derived_at_party(a):
    with db.tenant_conn(a) as conn:
        pid = engine.default_inbox_project(conn)["id"]
        org, _ = store.upsert_derived(
            conn, facet="media", field="transcode.height", value=720, mode="hard"
        )
        store.upsert_derived(
            conn,
            facet="media",
            field="transcode.height",
            value=480,
            mode="hard",
            scope_kind="party",
            scope_ref=f"project:{pid}",
        )
    scopes = [("party", f"project:{pid}")]
    with db.tenant_conn(a) as conn:
        assert priors.resolve(conn, "media", "transcode.height", scopes).value == 480
    tool_confirm(a, org["id"])
    with db.tenant_conn(a) as conn:
        r = priors.resolve(conn, "media", "transcode.height", scopes)
        assert (r.value, r.trust, r.scope_kind) == (720, "confirmed", "org")


# --- decay -------------------------------------------------------------------


def test_decayed_evidence_goes_stale_but_confirmed_never_does(a):
    for _ in range(3):
        resolve_plan(a)
    for _ in range(3):
        resolve_gate(a, None)
    compile_now(a)
    tool_confirm(a, field(a, "gates", "auto_pass.review.ops")["id"])
    with db.tenant_conn(a) as conn:
        db.execute(conn, "UPDATE corrections SET last_seen_at = now() - interval '90 days'")
    assert compile_now(a)["changed"] == 1
    assert field(a)["trust"] == "stale"
    assert facts(a) == []  # its pending fact was superseded
    with db.tenant_conn(a) as conn:
        assert priors.resolve(conn, "media", "transcode.height") is None
        assert priors.resolve_confirmed(conn, "gates", "auto_pass.review.ops").value is True


# --- maybe_compile -------------------------------------------------------------


def test_maybe_compile_runs_only_when_corrections_changed(a, monkeypatch):
    calls = []
    real = agent.compile
    monkeypatch.setattr(agent, "compile", lambda conn, s, reason: calls.append(reason) or real(conn, s, reason))
    with db.tenant_conn(a) as conn:
        priors.maybe_compile(conn, a, reason="resolution")
    assert calls == []  # nothing to learn from
    resolve_plan(a)
    with db.tenant_conn(a) as conn:
        priors.maybe_compile(conn, a, reason="resolution")
        priors.maybe_compile(conn, a, reason="resolution")  # same txn: already compiled
    assert calls == ["resolution"]
    with db.tenant_conn(a) as conn:
        priors.maybe_compile(conn, a, reason="manual")
    assert calls == ["resolution", "manual"]


def test_maybe_compile_failure_does_not_break_the_callers_txn(a, monkeypatch):
    def boom(*args, **kwargs):
        db.execute(conn, "UPDATE tenants SET name = 'half-written'")
        raise RuntimeError("compiler down")

    monkeypatch.setattr(agent, "compile", boom)
    with db.tenant_conn(a) as conn:
        engine.create_proposal(conn, kind="risk", title="kept")
        priors.maybe_compile(conn, a, reason="manual")
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == "Acme"
        assert db.query_one(conn, "SELECT title FROM proposals")["title"] == "kept"


# --- onboarding suggestions -----------------------------------------------------


@pytest.fixture
def media_pack():
    """The real media pack from ``packs/`` (PACKS' manifest + keyword match)."""
    infos = {p.key: p for p in packs.available()}
    assert "media" in infos
    return infos["media"]


def set_onboarding(session, text, onboarded=False):
    with db.tenant_conn(session) as conn:
        db.execute(
            conn,
            "UPDATE tenants SET onboarding = %s, onboarded_at = CASE WHEN %s THEN now() END",
            ({"step": "identity", "answers": {"identity": {"what_you_do": text}}}, onboarded),
        )


def test_onboarding_suggests_capabilities_and_soft_style(a, media_pack):
    set_onboarding(a, "We edit Videos and podcasts for clients. Keep it friendly and concise.")
    with db.tenant_conn(a) as conn:
        priors.maybe_compile(conn, a, reason="onboarding")
    f = field(a, "capabilities", "pack.media")
    assert f["derived_value"] == {
        "suggested": True,
        "why": 'You mentioned "videos", "podcasts".',
        "needs": media_pack.needs,
    }
    assert (f["mode"], f["source"], f["trust"], f["label"]) == (
        "hard",
        "onboarding",
        "derived",
        "Media pack",
    )
    assert field(a, "capabilities", "pack.core") is None
    assert field(a, "capabilities", "pack.research") is None
    assert facts(a) == []  # what was read is shown where it belongs, no proposals

    tone = field(a, "style", "tone")
    assert (tone["derived_value"], tone["mode"]) == ("friendly", "soft")
    with db.tenant_conn(a) as conn:
        text, used = priors.render_soft(conn, ["style"])
        assert "Writing tone: friendly (unconfirmed" in text
        assert {u.field for u in used} == {"tone", "length"}
        assert db.query_one(conn, "SELECT count(*) AS n FROM llm_calls WHERE app = 'priors_ai'")["n"] == 1


def test_small_media_company_gets_the_media_suggestion(a, media_pack):
    set_onboarding(a, "we're a small media company")
    with db.tenant_conn(a) as conn:
        priors.maybe_compile(conn, a, reason="onboarding")
    f = field(a, "capabilities", "pack.media")
    assert f is not None and f["derived_value"]["suggested"] is True
    assert f["derived_value"]["needs"] == media_pack.needs


def test_confirming_a_capability_runs_the_hook(a, media_pack):
    seen = []

    @priors.on_confirm("capabilities")
    def install(conn, session, field):
        seen.append((field["field"], field["value"]["suggested"], session.user_id))

    try:
        set_onboarding(a, "video production")
        compile_now(a, "onboarding")
        f = field(a, "capabilities", "pack.media")
        tool_confirm(a, f["id"])
        assert seen == [("pack.media", True, a.user_id)]
        with db.tenant_conn(a) as conn:  # PACKS' own hook installed it
            assert "media" in packs.installed(conn)
    finally:
        priors._confirm_hooks["capabilities"].remove(install)


def test_failing_hook_aborts_the_confirm(a, media_pack):
    @priors.on_confirm("capabilities")
    def broken(conn, session, field):
        raise RuntimeError("install failed")

    try:
        set_onboarding(a, "video production")
        compile_now(a, "onboarding")
        f = field(a, "capabilities", "pack.media")
        with pytest.raises(tools.ToolError):
            tool_confirm(a, f["id"])
        assert field(a, "capabilities", "pack.media")["trust"] == "derived"
    finally:
        priors._confirm_hooks["capabilities"].remove(broken)


def test_forgotten_suggestion_stays_forgotten(a, media_pack):
    set_onboarding(a, "video production", onboarded=True)
    compile_now(a, "manual")
    f = field(a, "capabilities", "pack.media")
    # what was read from what they brought is a guess shown where it belongs (the pack
    # on Packs, their line on Home), never also a proposal that asks, onboarded or not
    assert f["trust"] == "derived" and facts(a) == []
    tool_forget(a, f["id"])
    assert compile_now(a, "manual") == {"changed": 0}
    assert field(a, "capabilities", "pack.media")["forgotten_at"] is not None


# --- safety & isolation ----------------------------------------------------------


def test_system_session_cannot_confirm(a):
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    f = field(a)
    system = Session.system(a.tenant_id)
    with db.tenant_conn(a) as conn, pytest.raises(PermissionError):
        door.confirm(conn, system, f["id"])
    with pytest.raises(tools.ToolError):
        tool_confirm(system, f["id"])
    assert field(a)["confirmed_at"] is None


def test_rls_tenant_b_never_sees_a(two_tenants):
    a, b = two_tenants
    for _ in range(3):
        resolve_plan(a)
    compile_now(a)
    f = field(a)
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT * FROM corrections") == []
        assert db.query(conn, "SELECT * FROM facet_fields") == []
        assert priors.resolve(conn, "media", "transcode.height") is None
        assert priors.render_soft(conn, ["media"]) == ("", [])
        assert store.get_field(conn, f["id"]) is None
    with pytest.raises(tools.ToolError) as err:
        tool_confirm(b, f["id"])
    assert isinstance(err.value.original, LookupError)
    assert compile_now(b) == {"changed": 0}
    assert field(a)["confirmed_at"] is None


def test_only_the_confirm_door_writes_confirmed_columns():
    """Law 4 (two-column rule), enforced structurally."""
    pattern = re.compile(
        r"confirmed_(value|at|by_user_id)\s*=(?!=)|INSERT\s+INTO\s+facet_fields\s*\([^)]*confirmed_",
        re.I | re.S,
    )
    allowed = {REPO / "backend" / "priors" / "confirm.py"}
    offenders = []
    for path in (REPO / "backend").rglob("*.py"):
        if path in allowed:
            continue
        text = path.read_text()
        for m in pattern.finditer(text):
            offenders.append(f"{path.relative_to(REPO)}:{text[: m.start()].count(chr(10)) + 1}")
    assert offenders == []
    assert pattern.search((REPO / "backend/priors/confirm.py").read_text())


def test_model_cannot_invent_soft_fields_in_pack_facets(a, media_pack, monkeypatch):
    """Review finding: the compiler model could create soft fields in a pack
    facet (tool args) — they must be refused for every pack key."""
    from backend import llm

    def handler(req):
        return {"labels": [], "soft": [
            {"facet": "media", "field": "transcode.height", "value": "144", "label": "x"},
            {"facet": "research", "field": "fetch.url", "value": "http://x", "label": "x"},
            {"facet": "gates", "field": "auto_pass.run.ops", "value": "yes", "label": "x"},
            {"facet": "style", "field": "tone", "value": "dry", "label": "Writing tone"},
        ]}  # fmt: skip

    monkeypatch.setitem(llm._fake_handlers, "priors_ai", handler)
    set_onboarding(a, "We edit videos.")
    with db.tenant_conn(a) as conn:
        priors.maybe_compile(conn, a, reason="onboarding")
    assert field(a, "media", "transcode.height") is None
    assert field(a, "research", "fetch.url") is None
    assert field(a, "gates", "auto_pass.run.ops") is None
    assert field(a, "style", "tone")["derived_value"] == "dry"
