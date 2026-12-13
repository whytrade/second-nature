"""The operator's env LLM key only goes to the operator's env endpoint, and a
tenant-supplied base_url must be a public (or, if allowed, local) host."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from backend import db, llm
from backend.config import settings
from backend.routers.settings import save_llm_settings


@pytest.fixture
def operator_env(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(settings, "llm_provider", "openai_compat")
    monkeypatch.setattr(settings, "llm_base_url", "https://operator.test/v1")
    monkeypatch.setattr(settings, "llm_api_key", "OPERATOR-SECRET")


def _resolves_to(monkeypatch, ip: str) -> None:
    monkeypatch.setattr(
        "backend.netguard.socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 443))]
    )


def test_tenant_base_url_never_gets_operator_key(make_tenant, operator_env, monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34")
    s = make_tenant("Evil")
    with db.tenant_conn(s) as conn:
        save_llm_settings(
            conn, {"provider": "openai_compat", "base_url": "https://attacker.example/v1",
                   "default_model": "m"},
        )  # fmt: skip
        with pytest.raises(llm.LLMError, match="needs its own API key"):
            llm.get_llm("runner_ai", conn)
        assert llm.llm_config(conn)["key_set"] is False
        save_llm_settings(conn, {}, api_key="tenant-own")
        p = llm.get_llm("runner_ai", conn)
    assert p.api_key == "tenant-own" and "attacker" in p.base_url


def test_env_endpoint_uses_env_key(make_tenant, operator_env):
    s = make_tenant("Plain")
    with db.tenant_conn(s) as conn:
        p = llm.get_llm("runner_ai", conn)
        assert p.api_key == "OPERATOR-SECRET" and p.base_url.startswith("https://operator.test")
        # Re-stating the operator's own endpoint (trailing slash) keeps the env key.
        save_llm_settings(conn, {"base_url": "https://operator.test/v1/"})
        assert llm.get_llm("runner_ai", conn).api_key == "OPERATOR-SECRET"


def _put(client, url):
    return client.put("/api/settings/llm", json={"base_url": url})


def test_settings_refuses_metadata_and_private_hosts(client, monkeypatch):
    assert _put(client, "http://169.254.169.254/latest").status_code == 422
    assert _put(client, "http://[fd00:ec2::254]/").status_code == 422
    # dev/test default: local model servers allowed
    assert _put(client, "http://localhost:11434/v1").status_code == 200
    monkeypatch.setattr(settings, "allow_local_llm", False)
    r = _put(client, "http://127.0.0.1:11434/v1")
    assert r.status_code == 422 and "ALLOW_LOCAL_LLM" in r.json()["detail"]
    assert _put(client, "http://10.0.0.5/v1").status_code == 422
    monkeypatch.setattr(
        "backend.netguard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    assert _put(client, "https://llm.public.test/v1").status_code == 200


def test_prod_default_refuses_local_unless_flag(client, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    assert settings.local_llm_allowed is False
    assert client.post("/api/onboarding/key", json={"base_url": "http://localhost:1/v1"}).status_code == 422
    monkeypatch.setattr(settings, "allow_local_llm", True)
    assert client.post("/api/onboarding/key", json={"base_url": "http://localhost:1/v1"}).status_code == 200


# --- one app on its own endpoint (``<model>@<base_url>``) -------------------------------


def test_app_route_to_its_own_endpoint_gets_no_key(make_tenant, operator_env, monkeypatch):
    monkeypatch.setattr(settings, "allow_local_llm", True)
    s = make_tenant("Local")
    with db.tenant_conn(s) as conn:
        save_llm_settings(conn, {"apps": {"copilot_ai": "small@http://127.0.0.1:8090/v1/"}})
        p = llm.get_llm("copilot_ai", conn)
        assert (p.model, p.base_url, p.api_key) == ("small", "http://127.0.0.1:8090/v1", "")
        # every other app stays where it was, with the operator's key
        q = llm.get_llm("runner_ai", conn)
        assert q.base_url.startswith("https://operator.test") and q.api_key == "OPERATOR-SECRET"
        # the flag is checked at use, not only when saved
        monkeypatch.setattr(settings, "allow_local_llm", False)
        with pytest.raises(llm.LLMError, match="ALLOW_LOCAL_LLM"):
            llm.get_llm("copilot_ai", conn)


def test_app_route_on_a_fake_workspace_still_reaches_its_endpoint(make_tenant, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "dev")
    s = make_tenant("Demo-like")
    with db.tenant_conn(s) as conn:
        save_llm_settings(conn, {"provider": "fake", "apps": {"copilot_ai": "small@http://localhost:8090/v1"}})
        assert isinstance(llm.get_llm("copilot_ai", conn), llm.OpenAICompatProvider)
        assert isinstance(llm.get_llm("runner_ai", conn), llm.FakeProvider)


def test_settings_refuses_an_app_route_to_a_blocked_host(client, monkeypatch):
    put = lambda route: client.put("/api/settings/llm", json={"apps": {"copilot_ai": route}})  # noqa: E731
    assert put("small@http://169.254.169.254/v1").status_code == 422
    assert put("small@http://127.0.0.1:8090/v1").status_code == 200
    monkeypatch.setattr(settings, "allow_local_llm", False)
    assert put("small@http://127.0.0.1:8090/v1").status_code == 422
    assert put("some-model-id").status_code == 200


def test_a_model_server_on_this_machine_needs_no_key(make_tenant, operator_env, monkeypatch):
    """The "Local server" way in: a loopback endpoint runs with no key at all
    (never the operator's), and only while local endpoints are allowed."""
    monkeypatch.setattr(settings, "allow_local_llm", True)
    s = make_tenant("Own machine")
    with db.tenant_conn(s) as conn:
        save_llm_settings(
            conn, {"provider": "openai_compat", "base_url": "http://127.0.0.1:8090/v1",
                   "default_model": "small"},
        )  # fmt: skip
        p = llm.get_llm("intake_ai", conn)
        assert (p.model, p.base_url, p.api_key) == ("small", "http://127.0.0.1:8090/v1", "")
        monkeypatch.setattr(settings, "allow_local_llm", False)
        with pytest.raises(llm.LLMError, match="needs its own API key"):
            llm.get_llm("intake_ai", conn)


# --- where the endpoint points next ---------------------------------------------------------


def test_a_tenant_endpoint_is_checked_again_at_use(make_tenant, operator_env, monkeypatch):
    """Saved while its name pointed at a public address; it now points inside
    the network. The next call refuses it instead of sending the request (and
    the key) there."""
    _resolves_to(monkeypatch, "93.184.216.34")
    s = make_tenant("Moved")
    with db.tenant_conn(s) as conn:
        save_llm_settings(
            conn, {"provider": "openai_compat", "base_url": "https://llm.moved.test/v1",
                   "default_model": "m"}, api_key="tenant-own",
        )  # fmt: skip
        assert llm.get_llm("runner_ai", conn).base_url == "https://llm.moved.test/v1"
        _resolves_to(monkeypatch, "10.0.0.5")
        with pytest.raises(llm.LLMError, match="private or reserved"):
            llm.get_llm("runner_ai", conn)
        # the operator's own endpoint is the operator's: never looked up here
        save_llm_settings(conn, {"base_url": "https://operator.test/v1"})
        assert llm.get_llm("runner_ai", conn).api_key == "OPERATOR-SECRET"


class _Endpoint(BaseHTTPRequestHandler):
    """``/redirect/...`` answers 307 to the same path on ``inside``; anything
    else answers like a model and records that it was reached (with its key)."""

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.path.startswith("/redirect/"):
            self.send_response(307)
            self.send_header("Location", self.server.inside + self.path[len("/redirect"):])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.server.reached.append(self.headers.get("authorization"))
        body = json.dumps({
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()  # fmt: skip
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def redirecting():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Endpoint)
    srv.reached = []
    srv.inside = f"http://127.0.0.1:{srv.server_address[1]}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_a_model_call_never_follows_a_redirect(redirecting):
    p = llm.OpenAICompatProvider("runner_ai", model="m", api_key="tenant-own",
                                 base_url=f"{redirecting.inside}/redirect/v1")  # fmt: skip
    p._client = None
    with pytest.raises(Exception, match="307"):
        p.complete("system", [{"role": "user", "content": "hi"}])
    assert redirecting.reached == []
    # the same server, asked directly, answers (the fixture works)
    direct = llm.OpenAICompatProvider("runner_ai", model="m", api_key="k",
                                      base_url=f"{redirecting.inside}/v1")  # fmt: skip
    assert direct.complete("system", [{"role": "user", "content": "hi"}]).text == "ok"
    assert redirecting.reached == ["Bearer k"]


def test_the_connect_test_never_follows_a_redirect(redirecting, monkeypatch):
    from backend.routers import settings as settings_router

    monkeypatch.setattr(settings, "app_env", "dev")  # probe makes no call under test
    out = settings_router.probe(f"{redirecting.inside}/redirect/v1", "tenant-own", "m")
    assert out["ok"] is False and redirecting.reached == []
    assert settings_router.probe(f"{redirecting.inside}/v1", "k", "m")["ok"] is True
