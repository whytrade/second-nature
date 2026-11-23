"""Per-app model routing (tenant settings → env) and usage accounting."""

from __future__ import annotations

from backend import db, llm


def test_routing_from_tenant_settings_and_record_usage(two_tenants):
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        db.execute(
            conn,
            "UPDATE tenants SET settings = %s",
            (
                {
                    "llm": {
                        "provider": "openai_compat",
                        "default_model": "small-1",
                        "apps": {"planner_ai": "big-1"},
                        "prices": {"big-1": {"in": 3, "out": 15}},
                    }
                },
            ),
        )
        db.execute(
            conn,
            "INSERT INTO secrets (tenant_id, key, value) VALUES (%s, 'llm_api_key', 'sk-test')",
            (a.tenant_id,),
        )
        cfg = llm.llm_config(conn)
        planner = llm.get_llm("planner_ai", conn)
        other = llm.get_llm("research_ai", conn)
        # APP_ENV=test forces the fake provider even when a tenant configured a real one.
        assert isinstance(planner, llm.FakeProvider)
        assert (planner.model, other.model) == ("big-1", "small-1")
        assert cfg["key_set"] is True and "sk-test" not in str(cfg)

        result = planner.complete("sys", "x" * 400)
        cost = llm.record_usage(conn, "planner_ai", result)
        assert cost == result.tokens_in * 3 + result.tokens_out * 15 > 0
        row = db.query_one(conn, "SELECT app, model, cost_micros FROM llm_calls")
        assert row == {"app": "planner_ai", "model": "big-1", "cost_micros": cost}

    with db.tenant_conn(b) as conn:
        assert llm.get_llm("planner_ai", conn).model == "fake"
        assert db.query(conn, "SELECT id FROM llm_calls") == []
