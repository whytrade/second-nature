"""Gates auto-pass ONLY on confirmed priors (law 4). A derived prior — however
well supported — never opens a gate."""

from __future__ import annotations

from pydantic import BaseModel

from backend import db, engine, tools, worker
from backend.engine import gates

from .engine_support import kinds, make_prior, pending, task

ECHO = {"tool": "_test", "args": {"echo": "hi"}}


def _task(client, **kw) -> dict:
    r = client.post("/api/tasks", json={"title": "Echo", "kind": "ops", "spec": ECHO, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_confirmed_prior_auto_passes_review(client, two_tenants):
    a, _ = two_tenants
    fid = make_prior(a, facet="gates", field="auto_pass.review.ops", value=True, confirmed=True,
                     scope_kind="party_class", scope_ref="kind:ops",
                     label="Ops results skip review")  # fmt: skip
    t = _task(client)
    worker.tick()
    row = task(a, t["id"])
    assert row["status"] == "done" and pending(a, t["id"]) == []
    with db.tenant_conn(a) as conn:
        cp = db.query_one(
            conn,
            "SELECT * FROM checkpoints WHERE task_id = %s AND kind = 'auto_approved'",
            (t["id"],),
        )
    assert cp["data"]["field_id"] == fid and cp["data"]["label"] == "Ops results skip review"
    assert cp["data"]["stage"] == "review" and cp["summary"].endswith("Ops results skip review")
    assert kinds(a, t["id"])[-2:] == ["auto_approved", "finished"]
    [d] = client.get("/api/home").json()["done_today"]
    assert d["auto"] is True and d["summary"].endswith("auto: Ops results skip review")


def test_derived_prior_never_auto_passes(client, two_tenants):
    a, _ = two_tenants
    make_prior(a, facet="gates", field="auto_pass.review.ops", value=True, confirmed=False,
               scope_kind="party_class", scope_ref="kind:ops")  # fmt: skip
    t = _task(client)
    worker.tick()
    row = task(a, t["id"])
    assert row["status"] == "waiting" and row["stage"] == "review"
    [p] = pending(a, t["id"])
    assert p["signature"] == "gate:review:ops"
    assert "auto_approved" not in kinds(a, t["id"])
    with db.tenant_conn(a) as conn:
        g = gates.needs_human(conn, task(a, t["id"]), "review")
    assert g.human and g.prior is None


def test_confirmed_false_or_other_project_does_not_pass(client, two_tenants):
    a, _ = two_tenants
    make_prior(a, facet="gates", field="auto_pass.review.ops", value=False, confirmed=True)
    make_prior(a, facet="gates", field="auto_pass.review.ops", value=True, confirmed=True,
               scope_kind="party", scope_ref="project:00000000-0000-0000-0000-000000000000")  # fmt: skip
    t = _task(client)
    worker.tick()
    assert task(a, t["id"])["stage"] == "review" and len(pending(a, t["id"])) == 1


def test_project_scoped_confirmed_prior(client, two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
    make_prior(a, facet="gates", field="auto_pass.review.ops", value=True, confirmed=True,
               scope_kind="party", scope_ref=f"project:{inbox['id']}")  # fmt: skip
    t = _task(client)
    worker.tick()
    assert task(a, t["id"])["status"] == "done"


class _PubIn(BaseModel):
    where: str = "site"


class _PubOut(BaseModel):
    ok: bool


def _register_publish_tool():
    try:
        tools.get("_eng_publish")
    except tools.ToolNotFound:

        @tools.tool(name="_eng_publish", description="test: publish", effect="publish")
        def _pub(inp: _PubIn) -> _PubOut:
            return _PubOut(ok=True)


def test_gated_tool_needs_confirmed_tool_prior(client, two_tenants):
    _register_publish_tool()
    a, _ = two_tenants
    spec = {"tool": "_eng_publish", "args": {}}
    # derived prior on the exact tool: still gated
    make_prior(a, facet="gates", field="auto_pass.tool._eng_publish", value=True, confirmed=False)
    t1 = _task(client, spec=spec, gate_policy={"review": False})
    worker.tick()
    [g] = pending(a, t1["id"])
    assert g["signature"] == "gate:run:ops"

    # confirmed prior on the exact tool: runs, with a receipt naming the prior
    with db.tenant_conn(a) as conn:
        db.execute(conn, "DELETE FROM facet_fields")
    fid = make_prior(a, facet="gates", field="auto_pass.tool._eng_publish", value=True,
                     confirmed=True, label="Publishing to the site is fine")  # fmt: skip
    t2 = _task(client, spec=spec, gate_policy={"review": False})
    worker.tick()
    assert task(a, t2["id"])["status"] == "done"
    with db.tenant_conn(a) as conn:
        cp = db.query_one(
            conn,
            "SELECT * FROM checkpoints WHERE task_id = %s AND kind = 'auto_approved'",
            (t2["id"],),
        )
    assert cp["data"]["field_id"] == fid and cp["data"]["stage"] == "run"
