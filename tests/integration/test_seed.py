"""backend.seed is idempotent and runs SEEDERS under a tenant connection."""

from __future__ import annotations

from backend import db, seed


def test_seed_idempotent_and_runs_seeders(monkeypatch):
    calls = []

    def seeder(conn, session):
        assert isinstance(conn, db.TenantConn) and conn.tenant_id == session.tenant_id
        calls.append(session.email)

    monkeypatch.setattr(seed, "SEEDERS", [seeder])
    s1 = seed.run()
    s2 = seed.run()
    assert s1 == s2 and calls == [seed.DEMO_EMAIL, seed.DEMO_EMAIL]
    with db.tenant_conn(s1) as conn:
        t = db.query_one(conn, "SELECT name, onboarded_at FROM tenants")
        assert t["name"] == "Demo Studio" and t["onboarded_at"] is not None
        assert db.query_one(conn, "SELECT count(*) AS n FROM projects WHERE is_inbox")["n"] == 1
