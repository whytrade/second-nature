"""The plumbing demo tenant: seeds, is idempotent, and is invisible from the studio demo."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import db, seed
from backend.config import settings
from backend.main import app

from .engine_support import client_for

COUNTED = ("projects", "milestones", "tasks", "runs", "proposals", "checkpoints", "people",
           "facet_fields", "reviewer_predictions", "llm_calls")  # fmt: skip


@pytest.fixture(autouse=True)
def _default_names(monkeypatch):
    """A developer's own PLUMBING_ORG / PLUMBING_OWNER in .env must not reach these tests."""
    monkeypatch.setattr(settings, "plumbing_org", "")
    monkeypatch.setattr(settings, "plumbing_owner", "")


def _counts(session) -> dict[str, int]:
    with db.tenant_conn(session) as conn:
        return {
            t: db.query_one(conn, f"SELECT count(*) AS n FROM {t}")["n"]  # noqa: S608
            for t in COUNTED
        }


def test_plumbing_seed_is_rich_and_idempotent():
    session = seed.run_plumbing()
    first = _counts(session)
    again = seed.run_plumbing()
    assert again == session and _counts(session) == first

    with db.tenant_conn(session) as conn:
        tenant = db.query_one(conn, "SELECT name, onboarded_at FROM tenants")
        keys = [r["key"] for r in db.query(conn, "SELECT key FROM projects ORDER BY key")]
        pending = {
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
        task_kinds = {r["kind"] for r in db.query(conn, "SELECT DISTINCT kind FROM tasks")}
        tools_named = db.query(conn, "SELECT 1 AS x FROM tasks WHERE spec ? 'tool'")
        n_tasks = db.query_one(conn, "SELECT count(*) AS n FROM tasks")["n"]
        jobs = [
            r["name"]
            for r in db.query(
                conn,
                "SELECT m.name FROM milestones m JOIN projects p ON p.id = m.project_id"
                " WHERE p.key = 'JOB' ORDER BY m.position",
            )
        ]
        busy = db.query(
            conn,
            "SELECT m.name FROM milestones m JOIN tasks t ON t.milestone_id = m.id"
            " JOIN projects p ON p.id = m.project_id WHERE p.key = 'JOB'"
            " AND t.status IN ('queued', 'running', 'waiting') GROUP BY m.name",
        )
        names = [r["name"] for r in db.query(conn, "SELECT name FROM projects")]
        scopes = {
            (f["key"], ff["field"]): ff["scope_ref"]
            for ff in db.query(conn, "SELECT * FROM facet_fields")
            for f in db.query(conn, "SELECT key FROM facets WHERE id = %s", (ff["facet_id"],))
        }
        job_id = db.query_one(conn, "SELECT id FROM projects WHERE key = 'JOB'")["id"]
        titles = {r["title"] for r in db.query(conn, "SELECT title FROM people")}
        fields = {
            (r["facet"], r["field"]): r
            for r in db.query(
                conn,
                "SELECT f.key AS facet, ff.field, ff.trust, ff.confirmed_value, ff.derived_value"
                " FROM facet_fields ff JOIN facets f ON f.id = ff.facet_id",
            )
        }
        packs = {k[1] for k in fields if k[0] == "capabilities"}
    assert tenant["name"] == seed.PLUMBING_ORG and tenant["onboarded_at"] is not None
    # projects are continuing streams; each booked job is a milestone inside Jobs
    assert keys == ["COS", "INBOX", "JOB", "QIN", "STK"]
    assert not any(ch.isdigit() for name in names for ch in name)  # none named after an address
    assert len(jobs) == 4 and len(busy) == 3  # three jobs live at once, one finished
    # a month of reviewed work, this week's office work and the week on site
    assert 115 <= n_tasks <= 140
    assert scopes[("gates", "auto_pass.review.chore")] == f"project:{job_id}"
    assert scopes[("suppliers", "preferred")] == ""
    assert set(pending) == {"plan", "change", "scope", "insight", "risk", "blocker", "question",
                            "fact"}  # fmt: skip
    assert pending["scope"] == 2 and len(dests) == 2
    assert task_kinds <= {"research", "build", "ops", "chore"} and not tools_named
    assert {"Lead plumber", "Office and accounts", "Apprentice"} <= titles
    assert packs == {"pack.research"}  # no media pack for a plumber

    fee = fields[("pricing", "callout.fee")]
    assert fee["trust"] == "confirmed" and fee["confirmed_value"] == 85
    assert fields[("pricing", "quote.validity_days")]["confirmed_value"] == 30
    assert fields[("style", "tone")]["trust"] == "confirmed"
    supplier = fields[("suppliers", "preferred")]
    assert supplier["trust"] == "derived" and supplier["confirmed_value"] is None
    chores = fields[("gates", "auto_pass.review.chore")]
    assert chores["trust"] == "derived" and chores["confirmed_value"] is None

    c = client_for(session)
    home = c.get("/api/home").json()
    # its own figures, not the studio's: a busier day, a shorter queue, a longer silence
    assert 7 <= home["counts"]["done_today"] <= 9
    stale = [n for n in home["needs_you"] if n["type"] == "stale"]
    assert len(stale) == 1 and 115 <= stale[0]["minutes_silent"] <= 125
    assert home["needs_you"][0]["proposal"]["kind"] in ("blocker", "question")
    insights = [n["proposal"] for n in home["needs_you"]
                if n["type"] == "proposal" and n["proposal"]["kind"] == "insight"]  # fmt: skip
    assert any("series" in i["payload"] for i in insights)
    assert 9 <= home["counts"]["needs_you"] <= 11
    asked = [n["proposal"] for n in home["needs_you"] if n["type"] == "proposal"]
    assert len({p["project"]["key"] for p in asked if p.get("project")}) >= 3  # several streams
    assert len({p["milestone"]["name"] for p in asked
                if p.get("milestone") and p["project"]["key"] == "JOB"}) >= 3  # three jobs
    series = next(i["payload"]["series"] for i in insights if "series" in i["payload"])
    assert len(series["points"]) == 8
    assert sum(home["stats"]["decided"][:-1]) >= 30
    # its work happens on days, at places, by people: looked at as a week, not a list
    assert home["lens"] == "schedule" and home["lenses"] == ["list", "schedule", "places"]
    by_key = {p["key"]: p["id"] for p in c.get("/api/projects").json()["projects"]}
    jobs_view = c.get(f"/api/projects/{by_key['JOB']}").json()
    assert jobs_view["lens"] == "schedule" and jobs_view["lenses"] == ["list", "schedule", "places"]
    assert [m["place"] for m in jobs_view["milestones"]] == [
        "9 Orchard Close", "14 Mill Lane", "22 Harbour Street", "Unit 5, Dock Road"]  # fmt: skip
    assert c.get(f"/api/projects/{by_key['COS']}").json()["lens"] == "schedule"
    # streams with no days or places are offered nothing but the list
    for key in ("QIN", "STK"):
        view = c.get(f"/api/projects/{by_key[key]}").json()
        assert view["lens"] == "list" and view["lenses"] == ["list"]
    today = datetime.now(UTC).date()  # the seed's own day
    monday = today - timedelta(days=today.weekday())
    week = c.get("/api/lens/schedule", params={"start": monday.isoformat()}).json()["tasks"]
    assert len(week) == 17 and all(t["place"] for t in week)
    assert {t["who"]["name"] for t in week if t["who"]} == {"Callum Reyes", "Dan Whitlock"}
    assert sum(1 for t in week if t["who"] is None) == 1  # the bin collection is nobody's yet
    assert len({t["day"] for t in week}) == 5  # Monday to Friday
    tuesday = [t for t in week if t["day"] == (monday + timedelta(days=1)).isoformat()
               and t["who"] and t["who"]["name"] == "Callum Reyes"]  # fmt: skip
    assert len({t["place"] for t in tuesday}) == 2  # due at two jobs at once
    assert all((t["status"] == "done") == (t["day"] < today.isoformat()) for t in week)
    spots = c.get("/api/lens/places").json()["places"]
    assert {"14 Mill Lane", "Unit 5, Dock Road", "22 Harbour Street", "9 Orchard Close",
            "31 Station Road", "Elm Court"} <= {g["place"] for g in spots}  # fmt: skip
    jobs_spots = c.get("/api/lens/places", params={"project_id": by_key["JOB"]}).json()["places"]
    assert len(jobs_spots) == 4 and jobs_spots[-1]["place"] == "9 Orchard Close"
    assert jobs_spots[-1]["tasks"] == [] and jobs_spots[-1]["done"] == 2  # finished job

    r = c.get("/api/reviewer").json()
    # an older, steadier record: sure about chores, visibly less sure about price checks
    assert 0.91 <= r["agreement"] <= 0.95 and 75 <= r["samples"] <= 95
    by_kind = {k["kind"]: k for k in r["by_kind"]}
    assert set(by_kind) == {"chore", "research"}
    assert 0.94 <= by_kind["chore"]["agreement"] <= 0.98
    assert 0.6 <= by_kind["research"]["agreement"] <= 0.85
    assert sum(home["stats"]["delegated"]) >= 3


def test_plumbing_names_can_be_overridden_locally(monkeypatch):
    monkeypatch.setattr(settings, "plumbing_org", "Example Pipes Co.")
    monkeypatch.setattr(settings, "plumbing_owner", "Alex Example")
    session = seed.run_plumbing()
    assert session.email == seed.PLUMBING_EMAIL and session.name == "Alex Example"
    with db.tenant_conn(session) as conn:
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == "Example Pipes Co."
        assert db.query(conn, "SELECT 1 AS x FROM people WHERE name = 'Alex Example'")
        waiting = {r["waiting_on"] for r in db.query(
            conn, "SELECT waiting_on FROM tasks WHERE stage = 'review' AND status = 'waiting'")}
        assert waiting == {"Alex Example"}
        assert not db.query(conn, "SELECT 1 AS x FROM tasks WHERE waiting_on = 'Demo Owner'")
    # the tenant is found by its login, not its name: a later rename adds no second tenant
    monkeypatch.setattr(settings, "plumbing_org", "Renamed Co.")
    assert seed.run_plumbing().tenant_id == session.tenant_id
    with db.admin_conn() as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"] == 1


def test_plumbing_owner_can_dev_login():
    seed.run_plumbing()
    anon = TestClient(app)
    r = anon.post("/api/auth/dev-login", json={"email": seed.PLUMBING_EMAIL})
    assert r.status_code == 200
    names = {p["name"] for p in anon.get("/api/projects").json()["projects"]}
    assert {"Jobs", "Call-outs and servicing", "Quotes and invoices",
            "Suppliers and van stock"} <= names  # fmt: skip


def test_plumbing_data_is_invisible_from_the_studio(monkeypatch):
    from backend.engine.demo import seed_demo

    monkeypatch.setattr(seed, "SEEDERS", [seed_demo])
    studio = seed.run()
    before = _counts(studio)
    plumbing = seed.run_plumbing()
    assert plumbing.tenant_id != studio.tenant_id
    assert _counts(studio) == before  # seeding one tenant adds nothing to the other

    with db.tenant_conn(plumbing) as conn:
        project = db.query_one(conn, "SELECT id FROM projects WHERE key = 'JOB'")
        task = db.query_one(conn, "SELECT id FROM tasks WHERE project_id = %s", (project["id"],))
        proposal = db.query_one(conn, "SELECT id FROM proposals WHERE kind = 'question'")

    with db.tenant_conn(studio) as conn:
        assert {r["key"] for r in db.query(conn, "SELECT key FROM projects")} == {
            "INBOX", "POD", "SLF", "WEB"}  # fmt: skip
        assert db.query(conn, "SELECT 1 AS x FROM tenants WHERE id = %s",
                        (plumbing.tenant_id,)) == []  # fmt: skip
        for table, row in (("projects", project), ("tasks", task), ("proposals", proposal)):
            assert db.query(conn, f"SELECT 1 AS x FROM {table} WHERE id = %s",  # noqa: S608
                            (row["id"],)) == []  # fmt: skip
        assert db.query(conn, "SELECT 1 AS x FROM people WHERE name = 'Callum Reyes'") == []
        assert db.query(
            conn,
            "SELECT 1 AS x FROM facet_fields ff JOIN facets f ON f.id = ff.facet_id"
            " WHERE f.key IN ('pricing', 'suppliers')",
        ) == []
        # a write aimed at the other tenant's row changes nothing
        with conn.raw.cursor() as cur:
            cur.execute("UPDATE projects SET name = 'x' WHERE id = %s", (project["id"],))
            assert cur.rowcount == 0

    c = client_for(studio)
    # the studio's work is not day-and-place work: it stays a list; its one dated
    # delivery only makes the week available, and nothing there has a place
    studio_home = c.get("/api/home").json()
    assert studio_home["lens"] == "list" and studio_home["lenses"] == ["list", "schedule"]
    assert c.get("/api/lens/places").json() == {"places": []}
    assert c.get(f"/api/projects/{project['id']}").status_code == 404
    assert "Jobs" not in {p["name"] for p in c.get("/api/projects").json()["projects"]}
    titles = [n["proposal"]["title"] for n in c.get("/api/home").json()["needs_you"]
              if n["type"] == "proposal"]  # fmt: skip
    assert not any("towel rail" in t or "Shower tray" in t for t in titles)
