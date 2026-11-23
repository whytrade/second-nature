"""Plan CLIs through the API: the plan rows on /settings/providers and
/settings/plans, Log in (only from this machine), the ALLOW_PLAN_CLI + owner
gate, selecting a CLI (settings + onboarding), the Test endpoint, per-app
routing, and spend recorded as plan / 0. The only CLI these tests can reach is
the fake one (tests/plan_cli_fake.py)."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from backend import db, llm, llm_cli
from backend.auth import current_session
from backend.config import settings
from backend.llm_cli import login
from backend.main import app
from backend.session import Role, Session
from tests.plan_cli_fake import install


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "allow_plan_cli", True)
    monkeypatch.setattr(settings, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(login, "CHECK_EVERY", 0.2)
    monkeypatch.setattr(llm_cli, "_answered", {})
    login.stop_all()
    yield install(tmp_path, monkeypatch)
    login.stop_all()


AWAY = {"X-Forwarded-For": "203.0.113.9"}  # another device, through a proxy here


@pytest.fixture
def member_client(two_tenants):
    a, _ = two_tenants
    member = Session(tenant_id=a.tenant_id, user_id=a.user_id, role=Role.MEMBER)
    app.dependency_overrides[current_session] = lambda: member
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _tiles(body):
    return {p["key"]: p for p in body["providers"]}


def test_providers_carry_plan_rows(client, fake):
    fake.state(signed_in=False, missing=["gemini"])
    body = client.get("/api/settings/providers").json()
    t = _tiles(body)
    assert body["plan_allowed"] is True and body["plan_here"] is True
    assert {k for k, p in t.items() if "cli" in p} == {"anthropic", "openai", "google", "xai",
                                                       "openrouter"}  # fmt: skip
    assert t["xai"]["plan_only"] is True and t["xai"]["cli"]["key"] == "grok"
    assert t["anthropic"]["cli"] == {"key": "claude", "provider": "anthropic", "state": "log_in",
                                     "link": None, "models": ["opus", "sonnet"]}  # fmt: skip
    assert t["google"]["cli"]["state"] == "log_in"  # not set up: Log in sets it up
    # nothing for a person to type: no commands, binaries, versions or paths
    for p in t.values():
        assert set(p.get("cli", {})) <= {"key", "provider", "state", "link", "models", "plan"}
    fake.state(signed_in=True)
    t = _tiles(client.get("/api/settings/providers?refresh=1").json())
    assert t["anthropic"]["cli"]["state"] == "signed_in" == t["openai"]["cli"]["state"]
    assert fake.calls() == []  # never a model call
    assert client.get("/api/settings/providers", headers=AWAY).json()["plan_here"] is False


def test_a_signed_in_plan_says_which_plan_and_nothing_else_of_the_account(client, fake):
    fake.state(signed_in=True, subscription="max")
    for path in ("/api/settings/providers?refresh=1", "/api/settings/plans"):
        r = client.get(path)
        assert "owner@example.test" not in r.text and "Example Org" not in r.text
        assert "org-0000" not in r.text
    rows = {r["key"]: r for r in client.get("/api/settings/plans").json()["plans"]}
    assert rows["claude"]["plan"] == "Max"  # as the client's own status reports it
    assert "plan" not in rows["codex"]  # a client that reports none: never guessed
    fake.state(signed_in=False, subscription="max")
    rows = {r["key"]: r for r in client.get("/api/settings/providers?refresh=1").json()["providers"]}
    assert "plan" not in rows["anthropic"]["cli"]
    assert fake.calls() == []


def test_flag_off_means_absent_and_refused(client, fake, monkeypatch):
    monkeypatch.setattr(settings, "allow_plan_cli", False)
    body = client.get("/api/settings/providers").json()
    assert body["plan_allowed"] is False
    assert not any("cli" in p for p in body["providers"])
    for payload in ({"provider": "cli", "cli": "claude"}, {"apps": {"planner_ai": "cli:codex"}}):
        r = client.put("/api/settings/llm", json=payload)
        assert r.status_code == 403 and "off on this server" in r.json()["detail"]
    assert client.post("/api/settings/llm/test", json={"cli": "claude"}).status_code == 403
    assert client.post("/api/onboarding/key", json={"cli": "claude"}).status_code == 403
    assert client.get("/api/settings/plans").status_code == 403
    assert client.post("/api/settings/plans/claude/login").status_code == 403
    assert client.get("/api/settings/llm").json()["provider"] == "fake"
    assert fake.calls(headless_only=False) == []


def test_prod_default_is_off(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(settings, "allow_plan_cli", None)
    assert settings.plan_cli_allowed is False
    monkeypatch.setattr(settings, "app_env", "dev")
    assert settings.plan_cli_allowed is True


def test_member_never_sees_or_selects(member_client, fake):
    body = member_client.get("/api/settings/providers").json()
    assert body["plan_allowed"] is False and not any("cli" in p for p in body["providers"])
    assert (
        member_client.put(
            "/api/settings/llm", json={"provider": "cli", "cli": "claude"}
        ).status_code
        == 403
    )
    assert member_client.post("/api/settings/llm/test", json={"cli": "claude"}).status_code == 403
    assert member_client.get("/api/settings/plans").status_code == 403
    assert member_client.post("/api/settings/plans/claude/login").status_code == 403
    assert fake.logins() == []


def test_select_validate_and_test(client, two_tenants, fake):
    a, b = two_tenants
    assert (
        client.put("/api/settings/llm", json={"provider": "cli", "cli": "nope"}).status_code == 422
    )
    assert client.put("/api/settings/llm", json={"provider": "cli"}).status_code == 422
    assert (
        client.put("/api/settings/llm", json={"apps": {"planner_ai": "cli:nope:m"}}).status_code
        == 422
    )
    r = client.put(
        "/api/settings/llm", json={"provider": "cli", "cli": "claude", "default_model": "opus"}
    )
    assert r.status_code == 200
    assert {k: r.json()[k] for k in ("provider", "cli", "default_model")} == {
        "provider": "cli", "cli": "claude", "default_model": "opus",
    }  # fmt: skip

    fake.state(text="ok")
    body = client.post("/api/settings/llm/test", json={}).json()  # the saved CLI
    assert body["ok"] is True and body["provider"] == "cli" and body["model"] == "claude-sonnet-4-5"
    (rec,) = fake.calls()
    assert rec["cli"] == "claude" and rec["argv"][-2:] == ["--model", "opus"]
    assert "Reply with the word ok." in rec["stdin"]
    with db.tenant_conn(a) as conn:
        row = db.query_one(conn, "SELECT app, billing, cost_micros, tokens_in FROM llm_calls")
        assert row == {
            "app": "connection_test",
            "billing": "plan",
            "cost_micros": 0,
            "tokens_in": 13,
        }
        assert db.query(conn, "SELECT key FROM secrets") == []  # nothing of the plan is stored
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM llm_calls") == []

    fake.state(mode="signed_out")
    body = client.post("/api/settings/llm/test", json={"cli": "codex"}).json()
    assert body["ok"] is False and "not signed in" in body["error"]


def test_test_button_refuses_without_the_fake(client, monkeypatch):
    monkeypatch.setattr(llm_cli, "search_path", None)
    body = client.post("/api/settings/llm/test", json={"cli": "claude"}).json()
    assert body["ok"] is False and "APP_ENV=test" in body["error"]


def test_onboarding_selects_a_plan(client, fake):
    r = client.post("/api/onboarding/key", json={"cli": "gemini", "model": "gemini-2.5-pro"})
    assert r.status_code == 200
    cfg = client.get("/api/settings/llm").json()
    assert (cfg["provider"], cfg["cli"], cfg["default_model"]) == (
        "cli",
        "gemini",
        "gemini-2.5-pro",
    )
    assert client.post("/api/onboarding/key", json={"cli": "nope"}).status_code == 422


def test_onboarding_plan_without_a_model_gets_the_strongest(client, fake):
    assert client.post("/api/onboarding/key", json={"cli": "claude"}).status_code == 200
    cfg = client.get("/api/settings/llm").json()
    assert (cfg["provider"], cfg["cli"], cfg["default_model"]) == ("cli", "claude", "opus")


def _poll(client, key: str, *, until, timeout: float = 20.0) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        body = client.get("/api/settings/plans").json()
        row = next(r for r in body["plans"] if r["key"] == key)
        if row["state"] in until:
            return row
        time.sleep(0.1)
    raise AssertionError(f"{key}: still {row['state']}")


def test_log_in_from_this_machine(client, two_tenants, fake):
    a, b = two_tenants
    fake.state(signed_in=False)
    body = client.post("/api/settings/plans/claude/login").json()
    assert body["here"] is True
    assert {r["key"]: r["state"] for r in body["plans"]}["claude"] in ("checking", "signing_in")
    row = _poll(client, "claude", until=("signed_in", "not_answering", "log_in"))
    assert row["state"] == "signed_in"
    # the workspace that pressed Log in now runs on that plan, strongest model
    cfg = client.get("/api/settings/llm").json()
    assert (cfg["provider"], cfg["cli"], cfg["default_model"]) == ("cli", "claude", "opus")
    assert len(fake.logins()) == 1 and len(fake.calls()) == 1  # one sign-in, one check
    with db.tenant_conn(a) as conn:
        r = db.query_one(conn, "SELECT app, billing, cost_micros FROM llm_calls")
        assert r == {"app": "connection_test", "billing": "plan", "cost_micros": 0}
        assert db.query(conn, "SELECT key FROM secrets") == []  # nothing of the plan is stored
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT id FROM llm_calls") == []
    # polling afterwards makes no further model call
    for _ in range(3):
        client.get("/api/settings/plans")
    assert len(fake.calls()) == 1


def test_log_in_only_from_this_machine(client, fake):
    fake.state(signed_in=False, login="hang")
    r = client.post("/api/settings/plans/claude/login", headers=AWAY)
    assert r.status_code == 403
    body = client.get("/api/settings/plans", headers=AWAY).json()
    assert body["here"] is False
    assert fake.logins() == []
    # one started here: another device sees it under way, never its sign-in link
    client.post("/api/settings/plans/claude/login")
    _poll(client, "claude", until=("signing_in",))
    end = time.monotonic() + 10
    while time.monotonic() < end and not _row(client.get("/api/settings/plans"))["link"]:
        time.sleep(0.05)
    assert _row(client.get("/api/settings/plans"))["link"].startswith("https://claude.ai/")
    away = client.get("/api/settings/plans", headers=AWAY).json()
    assert _row_of(away)["state"] == "signing_in" and _row_of(away)["link"] is None
    tiles = _tiles(client.get("/api/settings/providers", headers=AWAY).json())
    assert tiles["anthropic"]["cli"]["link"] is None
    assert client.post("/api/settings/plans/nope/login").status_code == 404


def _row_of(body: dict, key: str = "claude") -> dict:
    return next(r for r in body["plans"] if r["key"] == key)


def _row(resp, key: str = "claude") -> dict:
    return _row_of(resp.json(), key)


def test_per_app_routing_plan_and_key(two_tenants, fake):
    a, _ = two_tenants
    from backend.routers.settings import save_llm_settings

    with db.tenant_conn(a) as conn:
        save_llm_settings(
            conn,
            {"provider": "openai_compat", "base_url": "https://llm.example.com/v1",
             "default_model": "small-1",
             "apps": {"planner_ai": "cli:claude:opus", "priors_ai": "cli:gemini"}},
            api_key="sk-tenant",
        )  # fmt: skip
        planner = llm.get_llm("planner_ai", conn)
        assert isinstance(planner, llm.CliProvider)
        assert (planner.adapter.key, planner.model) == ("claude", "opus")
        priors = llm.get_llm("priors_ai", conn)
        assert (priors.adapter.key, priors.model) == ("gemini", "")
        reviewer = llm.get_llm("delegate_ai", conn)  # API key (fake under APP_ENV=test)
        assert isinstance(reviewer, llm.FakeProvider) and reviewer.model == "small-1"

        # a plan as the default, one app on an API model id
        save_llm_settings(conn, {"provider": "cli", "cli": "codex", "default_model": "",
                                 "apps": {"research_ai": "big-1"}})  # fmt: skip
        assert llm.get_llm("planner_ai", conn).adapter.key == "codex"
        research = llm.get_llm("research_ai", conn)
        assert isinstance(research, llm.FakeProvider) and research.model == "big-1"

        # spend: the plan call is recorded at 0 with billing plan
        fake.state(text="a plan")
        result = llm.get_llm("planner_ai", conn).complete("s", "u")
        assert llm.record_usage(conn, "planner_ai", result) == 0
        row = db.query_one(conn, "SELECT model, billing, cost_micros FROM llm_calls")
        assert row == {"model": "codex", "billing": "plan", "cost_micros": 0}


def test_record_usage_never_bills_a_plan(two_tenants):
    a, _ = two_tenants
    with db.tenant_conn(a) as conn:
        r = llm.LLMResult(
            text="", model="m", tokens_in=5, tokens_out=5, cost_micros=999, billing="plan"
        )
        assert llm.record_usage(conn, "planner_ai", r) == 0
        api = llm.LLMResult(text="", model="m", cost_micros=7)
        assert llm.record_usage(conn, "planner_ai", api) == 7
        rows = db.query(conn, "SELECT billing, cost_micros FROM llm_calls ORDER BY cost_micros")
        assert rows == [{"billing": "plan", "cost_micros": 0}, {"billing": "api", "cost_micros": 7}]


def test_plan_off_at_call_time(two_tenants, fake, monkeypatch):
    a, _ = two_tenants
    from backend.routers.settings import save_llm_settings

    with db.tenant_conn(a) as conn:
        save_llm_settings(conn, {"provider": "cli", "cli": "claude"})
        monkeypatch.setattr(settings, "allow_plan_cli", False)  # operator turned it off later
        with pytest.raises(llm.LLMError, match="off on this server"):
            llm.get_llm("planner_ai", conn)
    assert fake.calls() == []
