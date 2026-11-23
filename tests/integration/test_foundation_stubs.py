"""The cross-module interface that FOUNDATION ships before PRIORS/ENGINE/PACKS
replace the bodies: importable, safe defaults, real engine primitives."""

from __future__ import annotations

from backend import db, engine, packs, priors


def test_engine_primitives(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        assert engine.default_inbox_project(conn)["id"] == inbox["id"]
        t1 = engine.create_task(conn, project_id=inbox["id"], title="One", kind="chore")
        t2 = engine.create_task(
            conn, project_id=inbox["id"], title="Two", kind="research", gate_policy={"run": True}
        )
        assert (t1["seq"], t1["ref"], t2["ref"]) == (1, "INBOX-1", "INBOX-2")
        assert t1["status"] == "queued" and t1["stage"] == "plan"
        assert t2["gate_policy"] == {"plan": True, "run": True, "review": True, "approve": False}
        p = engine.create_proposal(
            conn,
            kind="question",
            title="Which?",
            task_id=t1["id"],
            options=[{"key": "a", "label": "A"}],
            source={"label": "planner"},
            source_app="planner_ai",
        )
        assert p["status"] == "pending" and p["options"][0]["key"] == "a" and p["votes"] == []
        cp = engine.add_checkpoint(conn, kind="note", summary="hi", task_id=t1["id"])
        assert cp["project_id"] == inbox["id"] and cp["seq"] > 0


def test_stub_defaults_are_safe(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        assert priors.resolve(conn, "media", "transcode.height") is None
        assert priors.resolve_confirmed(conn, "gates", "auto_pass.review.ops") is None
        assert priors.resolve_all(conn, "media") == []
        assert priors.render_soft(conn, ["media"]) == ("", [])
        assert priors.record_resolution(
            conn, proposal={}, decision="accept", final_payload=None, session=a
        ) == {"edited": False, "delta": {}}
        assert priors.maybe_compile(conn, a, reason="test") is None
        assert isinstance(packs.installed(conn), set)
        assert isinstance(packs.tools_for(conn), list)
    assert isinstance(packs.available(), list)

    @priors.on_confirm("capabilities")
    def hook(*args, **kwargs):
        return None

    assert hook in priors.confirm_hooks("capabilities")
