"""The ENGINE demo seeder: idempotent, believable, every proposal kind."""

from __future__ import annotations

from backend import db, seed

from .engine_support import client_for


def test_demo_seed(monkeypatch):
    from backend.engine.demo import seed_demo

    monkeypatch.setattr(seed, "SEEDERS", [seed_demo])
    session = seed.run()
    seed.run()  # idempotent
    with db.tenant_conn(session) as conn:
        keys = [r["key"] for r in db.query(conn, "SELECT key FROM projects ORDER BY key")]
        n_tasks = db.query_one(conn, "SELECT count(*) AS n FROM tasks")["n"]
        kinds = {
            r["kind"]: r["n"]
            for r in db.query(
                conn,
                "SELECT kind, count(*) AS n FROM proposals WHERE status = 'pending' GROUP BY kind",
            )
        }
        dests = {
            r["destination"]
            for r in db.query(conn, "SELECT destination FROM proposals WHERE kind = 'scope'")
        }
    assert keys == ["INBOX", "POD", "SLF", "WEB"]
    assert 18 <= n_tasks <= 24
    assert set(kinds) == {"plan", "change", "scope", "insight", "risk", "blocker", "question",
                          "fact"}  # fmt: skip
    assert kinds["scope"] == 4 and len(dests) == 4

    home = client_for(session).get("/api/home").json()
    assert home["counts"]["done_today"] >= 2
    assert any(d["auto"] for d in home["done_today"])
    assert any(not d["auto"] for d in home["done_today"])
    assert any(n["type"] == "stale" for n in home["needs_you"])
    first = home["needs_you"][0]["proposal"]
    assert first["kind"] in ("blocker", "question")
    blocker = next(n["proposal"] for n in home["needs_you"]
                   if n["type"] == "proposal" and n["proposal"]["kind"] == "blocker")  # fmt: skip
    assert blocker["waiting_on"] == "Theo Okafor"
    q = next(n["proposal"] for n in home["needs_you"]
             if n["type"] == "proposal" and n["proposal"]["kind"] == "question")  # fmt: skip
    assert q["leaning"] == "A" and len(q["votes"]) == 2 and len(q["options"]) == 3
    insights = [n["proposal"] for n in home["needs_you"]
                if n["type"] == "proposal" and n["proposal"]["kind"] == "insight"]  # fmt: skip
    assert any("series" in i["payload"] for i in insights)
    assert any("quote" in i["payload"] for i in insights)


def test_reviewer_history_seed(monkeypatch):
    from backend.delegate_ai.demo import seed_history
    from backend.engine.demo import seed_demo

    monkeypatch.setattr(seed, "SEEDERS", [seed_demo, seed_history])
    session = seed.run()
    seed.run()  # idempotent
    c = client_for(session)
    stats = c.get("/api/home").json()["stats"]
    assert len(stats["days"]) == 14 and stats["days"] == sorted(stats["days"])
    for k in ("decided", "done", "needs_you", "spend_micros", "delegated"):
        assert len(stats[k]) == 14
    assert sum(stats["decided"][:-1]) >= 30 and all(x > 0 for x in stats["spend_micros"][:-1])
    assert sum(stats["delegated"]) >= 2
    r = c.get("/api/reviewer").json()
    assert 0.85 <= r["agreement"] <= 0.95 and r["samples"] >= 25
    assert {k["kind"] for k in r["by_kind"]} == {"ops", "research"}
    with db.tenant_conn(session) as conn:
        misses = db.query(
            conn,
            "SELECT * FROM reviewer_predictions WHERE predicted = 'accept' AND actual = 'reject'",
        )
        facts = db.query(
            conn, "SELECT title FROM proposals WHERE kind = 'fact' AND status = 'pending'"
            " AND title LIKE 'Learned: Let the reviewer%%'"
        )
    assert len(misses) == 1 and misses[0]["actual_note"]
    assert [f["title"] for f in facts] == [
        "Learned: Let the reviewer handle ops reviews in Weekly social cuts = yes"
    ]
    assert stats["reviewer"]["agreement"] == r["agreement"]
