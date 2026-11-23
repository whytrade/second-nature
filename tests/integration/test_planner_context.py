"""The planner uses what is known before it asks: a question that declares
the field it settles is silenced by a CONFIRMED prior, leans to a DERIVED (or
inferred) one, and is asked plainly when nothing is known. Answers teach."""

from __future__ import annotations

from backend import db, llm
from backend.planner_ai import fake

from .engine_support import make_prior

GOAL = "Cut the launch film for social, with captions"
TITLE = "Burn captions in, or ship a sidecar file?"


def _project(client, name="Reel", goal=GOAL) -> tuple[str, dict]:
    r = client.post("/api/projects", json={"name": name, "goal": goal})
    assert r.status_code in (200, 201), r.text
    body = r.json()
    return body["project"]["id"], body["proposal"]


def _questions(session, pid) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            "SELECT * FROM proposals WHERE project_id = %s AND kind = 'question' ORDER BY created_at",
            (pid,),
        )


def _answer(client, q, answer="A", decision="answer"):
    body = {"decision": decision, **({"answer": answer} if answer else {})}
    r = client.post(f"/api/proposals/{q['id']}/resolve", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _corrections(session) -> dict[tuple, tuple]:
    with db.tenant_conn(session) as conn:
        rows = db.query(conn, "SELECT * FROM corrections WHERE starts_with(signature, 'answer:')")
    return {(r["signature"], r["scope_kind"]): (r["support"], r["total"], r["kind"]) for r in rows}


def _field(session, field="captions") -> dict | None:
    with db.tenant_conn(session) as conn:
        return db.query_one(
            conn,
            """
            SELECT ff.* FROM facet_fields ff JOIN facets f ON f.id = ff.facet_id
            WHERE f.key = 'delivery' AND ff.field = %s AND ff.scope_kind = 'org'
            """,
            (field,),
        )


# --- the three cases -----------------------------------------------------------


def test_nothing_known_asks_plainly(client, two_tenants):
    a, _ = two_tenants
    pid, plan = _project(client)
    [q] = _questions(a, pid)
    assert q["title"] == TITLE and q["status"] == "pending"
    assert q["leaning"] is None and q["priors_used"] == []
    assert q["payload"] == {"plan_proposal_id": plan["id"], "settles": "delivery.captions"}
    assert [(o["key"], o["value"]) for o in q["options"]] == [("A", "burn-in"), ("B", "sidecar")]
    assert plan["priors_used"] == []


def test_derived_prior_asks_with_leaning(client, two_tenants):
    a, _ = two_tenants
    fid = make_prior(a, facet="delivery", field="captions", value="sidecar", confirmed=False,
                     label="Captions")  # fmt: skip
    pid, plan = _project(client)
    [q] = _questions(a, pid)  # a derived value never silences the question
    assert q["status"] == "pending" and q["leaning"] == "B"
    assert q["priors_used"] == [
        {"field_id": fid, "facet": "delivery", "field": "captions", "label": "Captions",
         "value": "sidecar", "trust": "derived"}
    ]  # fmt: skip
    lf = q["payload"]["leaning_from"]
    assert (lf["state"], lf["suggests"], lf["field_id"]) == ("derived", "sidecar", fid)
    assert (lf["support"], lf["total"]) == (5, 5) and lf["reason"]
    assert q["body"].startswith("Leaning Sidecar file: ")
    assert "settled" not in (plan["source"] or {})


def test_confirmed_prior_is_not_asked_and_explains_itself(client, two_tenants):
    a, _ = two_tenants
    fid = make_prior(a, facet="delivery", field="captions", value="burn-in", confirmed=True,
                     label="Captions")  # fmt: skip
    pid, plan = _project(client)
    assert _questions(a, pid) == []
    assert {"field_id": fid, "facet": "delivery", "field": "captions", "label": "Captions",
            "value": "burn-in", "trust": "confirmed"} in plan["priors_used"]  # fmt: skip
    first = plan["payload"]["milestones"][0]["tasks"][0]
    assert first["description"].startswith("Captions: burn-in.")


def test_code_not_the_model_silences_a_confirmed_question(client, two_tenants):
    """A model that asks anyway: the question is dropped by code and the plan
    is made again with the confirmed value as the answer."""
    a, _ = two_tenants
    fid = make_prior(a, facet="delivery", field="captions", value="burn-in", confirmed=True)
    seen: list[str] = []

    def stubborn(req):
        seen.append(req.last_user)
        out = fake.handle(req)
        if "ANSWERS the owner already gave" not in req.last_user:
            out["question"] = {**fake.CAPTIONS_QUESTION, "leaning": "B"}
        return out

    llm.register_fake("planner_ai", stubborn)
    try:
        pid, plan = _project(client)
    finally:
        llm.register_fake("planner_ai", fake.handle)
    assert _questions(a, pid) == []
    assert len(seen) == 2 and f"- {TITLE} → Burn in" in seen[1]
    assert plan["source"]["settled"] == [
        {"question": TITLE, "field": "delivery.captions", "value": "burn-in", "label": "Burn in"}
    ]
    assert fid in [c["field_id"] for c in plan["priors_used"]]
    first = plan["payload"]["milestones"][0]["tasks"][0]
    assert "Burn in" in first["description"]


def test_confirmed_for_another_project_does_not_cover_this_one(client, two_tenants):
    a, _ = two_tenants
    other, _ = _project(client, name="Other", goal="Write the brief")
    make_prior(a, facet="delivery", field="captions", value="burn-in", confirmed=True,
               scope_kind="party", scope_ref=f"project:{other}")  # fmt: skip
    pid, _ = _project(client)
    [q] = _questions(a, pid)
    assert q["leaning"] is None and q["priors_used"] == []


def test_confirmed_format_only_suggests_captions(client, two_tenants):
    """Inference between fields is a leaning, never an answer — even from a
    confirmed source."""
    a, _ = two_tenants
    fid = make_prior(a, facet="delivery", field="format", value="short-form vertical",
                     confirmed=True, label="Format")  # fmt: skip
    pid, plan = _project(client)
    [q] = _questions(a, pid)
    assert q["status"] == "pending" and q["leaning"] == "A"
    lf = q["payload"]["leaning_from"]
    assert (lf["state"], lf["field"], lf["suggests"]) == ("inferred", "format", "burn-in")
    assert [c["field_id"] for c in q["priors_used"]] == [fid]
    assert "short-form" in q["body"]


def test_where_it_is_published_suggests_captions(client, two_tenants):
    a, _ = two_tenants
    make_prior(a, facet="delivery", field="platform", value="Social feeds", confirmed=False)
    pid, _ = _project(client)
    [q] = _questions(a, pid)
    lf = q["payload"]["leaning_from"]
    assert q["leaning"] == "A" and (lf["state"], lf["field"]) == ("inferred", "platform")
    # a direct, unconfirmed value for the field itself outranks the suggestion
    make_prior(a, facet="delivery", field="captions", value="sidecar", confirmed=False)
    pid, _ = _project(client, name="Next")
    [q] = _questions(a, pid)
    assert q["leaning"] == "B" and q["payload"]["leaning_from"]["state"] == "derived"


def test_question_that_settles_nothing_known_stays_ordinary(client, two_tenants):
    a, _ = two_tenants

    def invents(req):
        out = fake.handle(req)
        out["question"] = {**fake.CAPTIONS_QUESTION, "settles": "gates.auto_pass.review.ops"}
        return out

    llm.register_fake("planner_ai", invents)
    try:
        pid, plan = _project(client)
    finally:
        llm.register_fake("planner_ai", fake.handle)
    [q] = _questions(a, pid)
    assert q["payload"] == {"plan_proposal_id": plan["id"]}
    assert all("value" not in o for o in q["options"])
    _answer(client, q, "A")
    assert _corrections(a) == {}


# --- answers teach ---------------------------------------------------------------


def test_answers_teach_then_lean_then_settle(client, two_tenants):
    a, _ = two_tenants
    for i in range(3):
        pid, _ = _project(client, name=f"Reel {i}")
        [q] = _questions(a, pid)
        assert q["leaning"] is None
        out = _answer(client, q, "A")
        assert out["proposal"]["status"] == "answered"

    got = _corrections(a)
    assert got[('answer:delivery.captions="burn-in"', "org")] == (3, 3, "answer")
    assert got[('answer:delivery.captions="burn-in"', "party")] == (1, 1, "answer")

    f = _field(a)  # compiled: derived, never confirmed by the compiler
    assert f["derived_value"] == "burn-in" and f["trust"] == "derived" and f["mode"] == "soft"
    assert f["confirmed_at"] is None and f["confirmed_value"] is None
    assert (f["derived_support"], f["derived_total"]) == (3, 3)
    assert f["derived_reason"] == "You answered Captions with burn-in in 3 of 3 questions."
    with db.tenant_conn(a) as conn:
        [fact] = db.query(
            conn, "SELECT * FROM proposals WHERE kind = 'fact' AND status = 'pending'"
        )
    assert fact["payload"]["field_id"] == str(f["id"]) and fact["payload"]["value"] == "burn-in"

    # derived: still asked, now leaning to what was learned
    pid, _ = _project(client, name="Reel 3")
    [q] = _questions(a, pid)
    assert q["leaning"] == "A" and q["payload"]["leaning_from"]["state"] == "derived"
    assert q["body"] == (
        "Leaning Burn in: You answered Captions with burn-in in 3 of 3 questions."
    )

    # the person confirms the fact (the confirm door): no longer asked
    r = client.post(f"/api/proposals/{fact['id']}/resolve", json={"decision": "accept"})
    assert r.status_code == 200, r.text
    assert _field(a)["trust"] == "confirmed"
    pid, plan = _project(client, name="Reel 4")
    assert _questions(a, pid) == []
    assert str(f["id"]) in [c["field_id"] for c in plan["priors_used"]]


def test_mixed_answers_do_not_compile(client, two_tenants):
    a, _ = two_tenants
    for i, key in enumerate(["A", "B", "A", "B"]):
        pid, _ = _project(client, name=f"Reel {i}")
        [q] = _questions(a, pid)
        _answer(client, q, key)
    got = _corrections(a)
    assert got[('answer:delivery.captions="burn-in"', "org")] == (2, 4, "answer")
    assert got[('answer:delivery.captions="sidecar"', "org")] == (2, 3, "answer")
    assert _field(a) is None


def test_dismissed_or_unlisted_text_teaches_nothing(client, two_tenants):
    a, _ = two_tenants
    pid, _ = _project(client, name="One")
    [q] = _questions(a, pid)
    _answer(client, q, None, decision="reject")
    pid, _ = _project(client, name="Two")
    [q] = _questions(a, pid)
    _answer(client, q, "ask the client first")
    assert _corrections(a) == {}
    # typed, but a listed value of the field: it counts
    pid, _ = _project(client, name="Three")
    [q] = _questions(a, pid)
    _answer(client, q, "burned in")
    assert _corrections(a)[('answer:delivery.captions="burn-in"', "org")] == (1, 1, "answer")
