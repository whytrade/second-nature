"""Every press on "What it learned" can be taken back, on the server: confirm,
edit, a contest choice, unconfirm and forget each return an undo id; the undo
restores the field (and what the press closed or zeroed) exactly, is audited,
is a person's act only, stays inside the tenant, and says what it cannot
reverse. A gate a confirmation opened asks again once the confirmation is
taken back."""

from __future__ import annotations

import pytest

from backend import db, engine, packs, priors, tools, worker
from backend.priors import confirm as door
from backend.priors import skills
from backend.priors_ai import agent
from backend.session import Session

from .engine_support import make_prior, pending, task
from .test_priors_api import _learn_gate

FIELD = "auto_pass.review.ops"
ECHO = {"tool": "_test", "args": {"echo": "hi"}}


# --- helpers -----------------------------------------------------------------


def row(session, fid) -> dict:
    """The whole facet_fields row, less the trigger-kept updated_at."""
    with db.tenant_conn(session) as conn:
        r = db.query_one(conn, "SELECT * FROM facet_fields WHERE id = %s", (fid,))
    r.pop("updated_at")
    return r


def facts(session) -> list[dict]:
    with db.tenant_conn(session) as conn:
        out = db.query(conn, "SELECT * FROM proposals WHERE kind = 'fact' ORDER BY created_at")
    for p in out:
        p.pop("updated_at")
    return out


def counts(session) -> list[tuple]:
    with db.tenant_conn(session) as conn:
        return [
            (r["signature"], r["support"], r["total"], r["last_seen_at"])
            for r in db.query(conn, "SELECT * FROM corrections ORDER BY signature")
        ]


def log(session, tool) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn, "SELECT * FROM tool_call_log WHERE tool = %s ORDER BY created_at", (tool,)
        )


def gate_field(client, a) -> dict:
    project, _ = _learn_gate(a)
    (f,) = client.get("/api/priors").json()["fields"]
    assert f["field"] == FIELD and f["trust"] == "derived"
    return {**f, "project": project}


def undo(client, fid, action_id):
    return client.post(f"/api/priors/{fid}/undo", json={"action_id": action_id})


# --- each press, then undo --------------------------------------------------------


def test_confirm_then_undo_restores_exactly_and_reopens_the_fact(client, two_tenants):
    a, _ = two_tenants
    f = gate_field(client, a)
    before, before_facts = row(a, f["id"]), facts(a)
    assert [p["status"] for p in before_facts] == ["pending"]  # "Learned: …" waits

    r = client.post(f"/api/priors/{f['id']}/confirm", json={})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["trust"] == "confirmed" and done["undo"] and done["kept"] == []
    assert [p["status"] for p in facts(a)] == ["accepted"]
    [press] = log(a, "priors.confirm")
    assert press["output"]["undo"]["action_id"] == done["undo"]
    assert press["output"]["undo"]["before"]["confirmed_at"] is None

    r = undo(client, f["id"], done["undo"])
    assert r.status_code == 200, r.text
    back = r.json()
    assert (back["trust"], back["confirmed_value"], back["confirmed_at"]) == ("derived", None, None)
    assert back["undo"] is None and back["kept"] == []
    assert row(a, f["id"]) == before
    assert facts(a) == before_facts  # pending again, exactly as it was
    [u] = log(a, "priors.undo")
    assert u["user_id"] == a.user_id and u["input"]["action_id"] == done["undo"]
    assert u["output"]["undid"] == done["undo"]

    # once only
    r = undo(client, f["id"], done["undo"])
    assert r.status_code == 400 and r.json()["detail"] == "already undone"


def test_edit_then_undo_brings_back_the_earlier_confirmation(client, two_tenants):
    a, _ = two_tenants
    f = gate_field(client, a)
    client.post(f"/api/priors/{f['id']}/confirm", json={})
    first = row(a, f["id"])
    assert first["confirmed_value"] is True

    edit = client.post(f"/api/priors/{f['id']}/confirm", json={"value": False}).json()
    assert edit["value"] is False and edit["trust"] == "confirmed"
    back = undo(client, f["id"], edit["undo"]).json()
    assert back["value"] is True
    assert row(a, f["id"]) == first  # same value, same person, same confirmed_at


def test_contest_choices_then_undo(client, two_tenants):
    a, _ = two_tenants
    fid = make_prior(a, facet="media", field="transcode.height", value=1080, confirmed=True)
    with db.tenant_conn(a) as conn:
        from backend.priors import store  # noqa: PLC0415

        _, change = store.upsert_derived(conn, facet="media", field="transcode.height", value=720,
                                         support=4, total=4)  # fmt: skip
        assert change == store.CONTESTED
        engine.create_proposal(conn, kind="fact", title="Learned: height 720",
                               payload={"field_id": fid, "facet": "media",
                                        "field": "transcode.height", "value": 720})  # fmt: skip
    contested, open_facts = row(a, fid), facts(a)
    assert contested["trust"] == "contested"

    # keep what you confirmed → undo → contested again, the fact pending again
    kept = client.post(f"/api/priors/{fid}/confirm", json={"value": 1080}).json()
    assert kept["trust"] == "confirmed" and facts(a)[0]["status"] == "accepted"
    undo(client, fid, kept["undo"])
    assert row(a, fid) == contested and facts(a) == open_facts

    # switch to what was learned → undo → 1080 confirmed and contested again
    took = client.post(f"/api/priors/{fid}/confirm", json={"value": 720}).json()
    assert took["value"] == 720 and took["trust"] == "confirmed"
    back = undo(client, fid, took["undo"]).json()
    assert (back["value"], back["trust"]) == (1080, "contested")
    assert row(a, fid) == contested and facts(a) == open_facts

    # rejecting the "Learned" card keeps the confirmed value; undone, the field is
    # contested again, and the card stays as the engine decided it (not reopened)
    [card] = open_facts
    with db.tenant_conn(a) as conn:
        out = tools.call("priors.forget", {"field_id": fid}, conn=conn, session=a,
                         proposal_id=card["id"])  # fmt: skip
    assert out.trust == "confirmed" and out.undo["facts"] == []
    with db.tenant_conn(a) as conn:
        tools.call("priors.undo", {"action_id": out.undo["action_id"]}, conn=conn, session=a)
    assert row(a, fid)["trust"] == "contested"
    assert facts(a)[0]["status"] == "rejected"


def test_unconfirm_then_undo(client, two_tenants):
    a, _ = two_tenants
    f = gate_field(client, a)
    client.post(f"/api/priors/{f['id']}/confirm", json={})
    confirmed = row(a, f["id"])

    off = client.post(f"/api/priors/{f['id']}/unconfirm").json()
    assert (off["trust"], off["value"], off["confirmed_at"]) == ("derived", True, None)
    assert off["undo"] and off["kept"] == []
    assert client.post(f"/api/priors/{f['id']}/unconfirm").status_code == 400  # nothing left

    undo(client, f["id"], off["undo"])
    assert row(a, f["id"]) == confirmed


def test_forget_then_undo_restores_values_evidence_and_facts(client, two_tenants):
    a, _ = two_tenants
    f = gate_field(client, a)
    client.post(f"/api/priors/{f['id']}/confirm", json={"value": True})
    before, before_facts, before_counts = row(a, f["id"]), facts(a), counts(a)
    assert before_counts[0][1:3] == (3, 3)

    gone = client.post(f"/api/priors/{f['id']}/forget").json()
    assert gone["forgotten"] is True and gone["undo"]
    assert counts(a)[0][1:3] == (0, 0) and row(a, f["id"])["derived_value"] is None
    listed = client.get("/api/priors").json()
    assert listed["fields"] == []
    [fold] = listed["forgotten"]
    assert (fold["id"], fold["undo"], fold["held"]) == (f["id"], gone["undo"], True)
    assert fold["label"] == "Skip the review gate for ops tasks"

    back = undo(client, f["id"], gone["undo"]).json()
    assert back["forgotten"] is False and back["trust"] == "confirmed"
    assert row(a, f["id"]) == before  # evidence, counts, scope, links: all of it
    assert counts(a) == before_counts and facts(a) == before_facts
    listed = client.get("/api/priors").json()
    assert listed["forgotten"] == [] and [x["id"] for x in listed["fields"]] == [f["id"]]


def test_put_back_later_keeps_fresh_evidence_and_the_removal_does_not_count(client, two_tenants):
    a, _ = two_tenants
    f = gate_field(client, a)
    before = row(a, f["id"])
    gone = client.post(f"/api/priors/{f['id']}/forget").json()
    # one fresh resolution after the forget: not enough to bring it back by itself
    with db.tenant_conn(a) as conn:
        p = engine.create_proposal(conn, kind="change", title="Review VID-new", payload={},
                                   project_id=f["project"]["id"], signature="gate:review:ops")  # fmt: skip
        priors.record_resolution(conn, proposal=p, decision="accept", final_payload=None, session=a)
        agent.compile(conn, a, reason="manual")
    assert row(a, f["id"])["forgotten_at"] is not None
    with db.tenant_conn(a) as conn:
        assert skills.forget_counts(conn) == {f["id"]: 1}

    [fold] = client.get("/api/priors").json()["forgotten"]
    r = undo(client, f["id"], fold["undo"])
    assert r.status_code == 200, r.text
    assert row(a, f["id"]) == before
    assert counts(a)[0][1:3] == (4, 4)  # the 3 it rested on, and the one since
    with db.tenant_conn(a) as conn:
        assert skills.forget_counts(conn) == {}  # taken back: not a removal
    assert gone["undo"] == fold["undo"]


def test_undo_refused_when_changed_since_or_learned_again(client, two_tenants):
    a, _ = two_tenants
    f = gate_field(client, a)
    first = client.post(f"/api/priors/{f['id']}/confirm", json={}).json()
    second = client.post(f"/api/priors/{f['id']}/confirm", json={"value": False}).json()
    r = undo(client, f["id"], first["undo"])
    assert r.status_code == 400 and r.json()["detail"].startswith("changed since")
    # the latest first, then the one before it
    assert undo(client, f["id"], second["undo"]).status_code == 200
    assert undo(client, f["id"], first["undo"]).status_code == 200
    assert row(a, f["id"])["trust"] == "derived"

    gone = client.post(f"/api/priors/{f['id']}/forget").json()
    for i in range(6):  # fresh evidence brings it back (twice as much: it was declined)
        with db.tenant_conn(a) as conn:
            p = engine.create_proposal(conn, kind="change", title=f"Review again {i}", payload={},
                                       project_id=f["project"]["id"], signature="gate:review:ops")  # fmt: skip
            priors.record_resolution(conn, proposal=p, decision="accept", final_payload=None,
                                     session=a)  # fmt: skip
    with db.tenant_conn(a) as conn:
        agent.compile(conn, a, reason="manual")
    assert row(a, f["id"])["forgotten_at"] is None
    r = undo(client, f["id"], gone["undo"])
    assert r.status_code == 400 and r.json()["detail"].startswith("learned again since")
    assert client.get("/api/priors").json()["forgotten"] == []


def test_undo_across_tenants_and_by_the_system_is_refused(client, two_tenants):
    import backend.tools.priors  # noqa: F401, PLC0415

    a, b = two_tenants
    f = gate_field(client, a)
    mine = client.post(f"/api/priors/{f['id']}/confirm", json={}).json()
    _learn_gate(b)
    with db.tenant_conn(b) as conn:
        bf = db.query_one(conn, "SELECT id FROM facet_fields")["id"]
        theirs = tools.call("priors.confirm", {"field_id": str(bf)}, conn=conn, session=b)
    their_id = theirs.undo["action_id"]

    # A cannot see B's field, nor reach B's press through its own field
    assert undo(client, bf, their_id).status_code == 404
    assert undo(client, f["id"], their_id).status_code == 404
    with db.tenant_conn(b) as conn:
        assert db.query_one(conn, "SELECT trust FROM facet_fields")["trust"] == "confirmed"
    # B cannot take A's press back either
    with db.tenant_conn(b) as conn, pytest.raises(tools.ToolError) as err:
        tools.call("priors.undo", {"action_id": mine["undo"]}, conn=conn, session=b)
    assert isinstance(err.value.original, LookupError)

    # the worker/compiler (system session) never undoes, nor unconfirms
    system = Session.system(a.tenant_id)
    with db.tenant_conn(a) as conn, pytest.raises(PermissionError):
        door.undo(conn, system, mine["undo"])
    for name, payload in (("priors.undo", {"action_id": mine["undo"]}),
                          ("priors.unconfirm", {"field_id": f["id"]})):  # fmt: skip
        with db.tenant_conn(a) as conn, pytest.raises(tools.ToolError) as err:
            tools.call(name, payload, conn=conn, session=system)
        assert isinstance(err.value.original, PermissionError)
    assert row(a, f["id"])["trust"] == "confirmed"
    assert [x["status"] for x in log(a, "priors.undo")] == ["tool_error", "tool_error"]


# --- what already acted on a confirmation ------------------------------------


def _ops_task(client) -> dict:
    r = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO})
    assert r.status_code == 201, r.text
    return r.json()


def test_gate_asks_again_after_the_confirmation_is_undone(client, two_tenants):
    a, _ = two_tenants
    fid = make_prior(a, facet="gates", field=FIELD, value=True, confirmed=False,
                     scope_kind="party_class", scope_ref="kind:ops",
                     label="Ops results skip review")  # fmt: skip
    press = client.post(f"/api/priors/{fid}/confirm", json={}).json()

    passed = _ops_task(client)
    worker.tick()
    assert task(a, passed["id"])["status"] == "done"  # went through without asking

    r = undo(client, fid, press["undo"])
    assert r.status_code == 200, r.text
    assert r.json()["kept"] == ["1 already passed without asking"]
    assert task(a, passed["id"])["status"] == "done"  # what went through stays done

    asks = _ops_task(client)
    worker.tick()
    t = task(a, asks["id"])
    assert (t["status"], t["stage"]) == ("waiting", "review")
    [p] = pending(a, asks["id"])
    assert p["signature"] == "gate:review:ops"
    # the policy reads as it did before the press; history keeps both versions
    with db.tenant_conn(a) as conn:
        versions = db.query(
            conn, "SELECT rules FROM policy_versions WHERE scope_kind = 'org' ORDER BY version"
        )
    said = [[r["trust"] for r in v["rules"] if r.get("field_id") == fid] for v in versions]
    assert said[-2:] == [["confirmed"], []]  # a derived prior is no rule in force


def test_undo_turns_off_the_pack_a_confirm_turned_on(client, two_tenants):
    a, _ = two_tenants
    assert "media" in {p.key for p in packs.available()}
    fid = make_prior(a, facet="capabilities", field="pack.media",
                     value={"suggested": True}, confirmed=False)  # fmt: skip
    with db.tenant_conn(a) as conn:
        assert "media" not in packs.installed(conn)
    press = client.post(f"/api/priors/{fid}/confirm", json={}).json()
    with db.tenant_conn(a) as conn:
        assert "media" in packs.installed(conn)
    assert log(a, "priors.confirm")[0]["output"]["undo"]["effects"] == {"packs": ["media"]}

    back = undo(client, fid, press["undo"]).json()
    assert back["trust"] == "derived" and back["kept"] == []
    with db.tenant_conn(a) as conn:
        assert "media" not in packs.installed(conn)

    # unconfirm (later, from the row) leaves the pack on, and says so
    client.post(f"/api/priors/{fid}/confirm", json={})
    off = client.post(f"/api/priors/{fid}/unconfirm").json()
    assert off["kept"] == ["Media stays on"]
    with db.tenant_conn(a) as conn:
        assert "media" in packs.installed(conn)


def test_undo_puts_the_workspace_name_back(client, two_tenants):
    a, _ = two_tenants
    import backend.onboarding  # noqa: F401, PLC0415 — registers the identity hook

    fid = make_prior(a, facet="identity", field="org_name", value="Acme Studio", confirmed=False)
    with db.tenant_conn(a) as conn:
        was = db.query_one(conn, "SELECT name FROM tenants")["name"]
    press = client.post(f"/api/priors/{fid}/confirm", json={}).json()
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == "Acme Studio"
    undo(client, fid, press["undo"])
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == was
