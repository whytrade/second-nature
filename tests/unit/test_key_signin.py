"""Sign in for a key (backend/key_signin.py) without a database: the PKCE
challenge, the authorize URL, the pending sign-in bound to one session (single
use, short-lived), the code exchange and the model choice. Every HTTP call goes
to an httpx MockTransport — never the real service."""

from __future__ import annotations

import json
import uuid
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from backend import key_signin
from backend.config import settings
from backend.routers import settings as settings_router
from backend.session import Role, Session

KEY = "openrouter"
ME = Session(tenant_id=uuid.uuid4(), user_id=uuid.uuid4(), role=Role.OWNER)
TOKEN = "session-token-of-the-browser-that-pressed-log-in"


@pytest.fixture(autouse=True)
def _clean():
    key_signin.forget()
    yield
    key_signin.forget()


def _start(session=ME, token=TOKEN) -> dict[str, str]:
    url = urlsplit(key_signin.start(KEY, session, token))
    assert (url.scheme, url.netloc, url.path) == ("https", "openrouter.ai", "/auth")
    return {k: v[0] for k, v in parse_qs(url.query).items()}


def test_challenge_is_s256():
    # RFC 7636, appendix B
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert key_signin.challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_authorize_url(monkeypatch):
    monkeypatch.setattr(settings, "public_url", "http://localhost:5173/")
    q = _start()
    assert set(q) == {"callback_url", "code_challenge", "code_challenge_method", "state"}
    assert q["callback_url"] == "http://localhost:5173/api/settings/plans/openrouter/callback"
    assert q["code_challenge_method"] == "S256" and len(q["state"]) >= 40
    (p,) = key_signin._pending.values()
    assert key_signin.challenge(p.verifier) == q["code_challenge"]
    assert 43 <= len(p.verifier) <= 128 and TOKEN not in json.dumps(q)
    assert p.holder != TOKEN  # only a hash of the session token is kept


def test_one_sign_in_per_session_and_never_for_a_key_or_link():
    first, second = _start(), _start()
    assert list(key_signin._pending) == [second["state"]] != [first["state"]]
    with pytest.raises(key_signin.SignInError):
        key_signin.start(KEY, ME, None)
    agent = Session(
        tenant_id=ME.tenant_id, user_id=ME.user_id, role=Role.OWNER, key_id=uuid.uuid4()
    )
    with pytest.raises(key_signin.SignInError):
        key_signin.start(KEY, agent, TOKEN)


@pytest.mark.parametrize(
    "who",
    [
        {"token": "another-session-of-the-same-person"},
        {"session": Session(tenant_id=uuid.uuid4(), user_id=ME.user_id, role=Role.OWNER)},
        {"session": Session(tenant_id=ME.tenant_id, user_id=uuid.uuid4(), role=Role.OWNER)},
        {"key": "another"},
    ],
)
def test_bound_to_the_session_that_pressed_log_in(who):
    state = _start()["state"]
    with pytest.raises(key_signin.SignInError):
        key_signin._take(
            who.get("key", KEY), state, who.get("session", ME), who.get("token", TOKEN)
        )
    with pytest.raises(key_signin.SignInError):  # and it is gone: single use
        key_signin._take(KEY, state, ME, TOKEN)


def test_single_use_and_short_lived(monkeypatch):
    state = _start()["state"]
    assert key_signin._take(KEY, state, ME, TOKEN).key == KEY
    with pytest.raises(key_signin.SignInError):
        key_signin._take(KEY, state, ME, TOKEN)
    monkeypatch.setattr(key_signin, "PENDING_TTL", -1.0)
    state = _start()["state"]
    with pytest.raises(key_signin.SignInError):
        key_signin._take(KEY, state, ME, TOKEN)
    with pytest.raises(key_signin.SignInError):
        key_signin._take(KEY, "", ME, TOKEN)


def _exchange_with(monkeypatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return handler(req)

    monkeypatch.setattr(key_signin, "_transport", httpx.MockTransport(record))
    return seen


def test_exchange(monkeypatch):
    seen = _exchange_with(
        monkeypatch, lambda req: httpx.Response(200, json={"key": "sk-or-v1-issued"})
    )
    url = "https://openrouter.ai/api/v1/auth/keys"
    assert key_signin._exchange(url, "the-code", "the-verifier") == "sk-or-v1-issued"
    (req,) = seen
    assert (req.method, str(req.url)) == ("POST", url)
    assert json.loads(req.content) == {"code": "the-code", "code_verifier": "the-verifier",
                                       "code_challenge_method": "S256"}  # fmt: skip


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(403, json={"key": "sk-or-v1-should-not-be-taken"}),
        httpx.Response(200, json={"error": "invalid code"}),
        httpx.Response(200, json={"key": "has a space"}),
        httpx.Response(200, text="not json"),
        httpx.Response(302, headers={"location": "https://evil.example/keys"}),  # never followed
    ],
)
def test_exchange_failures(monkeypatch, answer):
    seen = _exchange_with(monkeypatch, lambda req: answer)
    with pytest.raises(key_signin.SignInError) as e:
        key_signin._exchange("https://openrouter.ai/api/v1/auth/keys", "c", "v")
    assert "sk-or" not in str(e.value) and len(seen) == 1


def test_never_calls_out_under_test():
    assert settings.app_env == "test" and key_signin._transport is None
    with pytest.raises(key_signin.SignInError, match="off under APP_ENV=test"):
        key_signin._exchange("https://openrouter.ai/api/v1/auth/keys", "c", "v")


@pytest.mark.parametrize(
    ("listed", "chosen"),
    [
        # the provider's own moving alias for the strongest family, when it lists one
        (["x/first", "openai/gpt-9", "~anthropic/claude-opus-latest"], "~anthropic/claude-opus-latest"),
        # none of the families: the newest listed
        ([{"id": "x/first", "created": 1}, {"id": "y/second", "created": 2}], "y/second"),
        ([], ""),  # nothing listed: no name is ever assumed
    ],
)  # fmt: skip
def test_pick_model(monkeypatch, listed, chosen):
    def models(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer sk-or-v1-issued"
        rows = [m if isinstance(m, dict) else {"id": m} for m in listed]
        return httpx.Response(200, json={"data": rows})

    monkeypatch.setattr(settings_router, "_transport", httpx.MockTransport(models))
    conf = key_signin.providers()[KEY]
    assert key_signin.pick_model(conf, "sk-or-v1-issued") == chosen
