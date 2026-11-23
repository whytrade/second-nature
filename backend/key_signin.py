"""Sign in for a key: a provider's own OAuth PKCE sign-in made for third-party
apps, which issues the person a key. A tile with ``sign_in`` in
``routers.connections.PROVIDERS`` has such a row; it sits with the plans.

1. **Log in** (``start``; the owner, on the machine the server runs on — the
   plan rule, ``routers.plans``): a random ``state`` and PKCE
   ``code_verifier`` are kept in memory, bound to the browser session that
   pressed it (tenant, user and a hash of its session token), single use, for
   ``PENDING_TTL`` s. The browser goes to the provider's authorize page with
   ``code_challenge`` (S256), ``state`` and a callback on this app,
   ``PUBLIC_URL/api/settings/plans/<key>/callback``.
2. **Callback** (``complete``): the pending entry is taken (removed) by its
   ``state`` and must belong to the session the callback arrives with; the
   ``code`` is exchanged, with the verifier, for a key (one POST, no
   redirects followed). The key is stored exactly as a pasted one
   (``save_llm_settings``: ``secrets``, tenant-scoped, never returned, never
   logged), and the workspace runs on the OpenAI-compatible endpoint at the
   tile's ``base_url`` with the first model of ``prefer`` the endpoint lists
   (else the first it lists; nothing listed: ``prefer[0]``). Settings may
   change the model.
3. **Row** (``rows``): ``signed_in`` while the workspace runs on that endpoint
   with a stored key, otherwise ``log_in``. No network call.

Tests swap in an httpx MockTransport (``_transport`` here; the model list goes
through ``routers.settings._transport``). Under APP_ENV=test without one
nothing is sent.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlencode
from uuid import UUID

import httpx

from . import db
from .config import settings
from .session import Session

log = logging.getLogger(__name__)

PENDING_TTL = 600.0  # the provider's own code lasts 10 minutes too
MAX_PENDING = 64
EXCHANGE_TIMEOUT = 20.0
MODELS_LIMIT = 5000
_transport: httpx.BaseTransport | None = None


class SignInError(RuntimeError):
    pass


def providers() -> dict[str, dict]:
    """``{key: tile}`` for every tile with a sign-in for apps."""
    from .routers.connections import PROVIDERS  # noqa: PLC0415

    return {p["key"]: p for p in PROVIDERS if p.get("sign_in")}


def callback_url(key: str) -> str:
    return f"{settings.public_url.rstrip('/')}/api/settings/plans/{key}/callback"


@dataclass(frozen=True)
class _Pending:
    key: str
    tenant_id: UUID
    user_id: UUID | None
    holder: str  # sha256 of the session token that pressed Log in
    verifier: str
    expires: float


_pending: dict[str, _Pending] = {}
_lock = threading.Lock()


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def challenge(verifier: str) -> str:
    """S256: base64url(sha256(verifier)), no padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start(key: str, session: Session, token: str | None) -> str:
    """A new sign-in for this browser session (its earlier one for ``key`` is
    dropped). Returns the provider's authorize URL."""
    conf = providers()[key]
    if not token or session.user_id is None or session.is_agent or session.link_id is not None:
        raise SignInError("only a person signed in here can log in")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)  # 86 characters, all unreserved
    holder = _hash(token)
    now = time.monotonic()
    with _lock:
        for s, p in list(_pending.items()):
            if p.expires <= now or (p.holder == holder and p.key == key):
                del _pending[s]
        while len(_pending) >= MAX_PENDING:
            del _pending[next(iter(_pending))]  # the oldest
        _pending[state] = _Pending(key, session.tenant_id, session.user_id, holder, verifier,
                                   now + PENDING_TTL)  # fmt: skip
    query = urlencode({
        "callback_url": callback_url(key),
        "code_challenge": challenge(verifier),
        "code_challenge_method": "S256",
        "state": state,
    })  # fmt: skip
    return f"{conf['sign_in']['authorize']}?{query}"


def _take(key: str, state: str, session: Session, token: str | None) -> _Pending:
    with _lock:
        p = _pending.pop(state, None) if state else None  # single use, whatever follows
    if (
        p is None
        or p.expires <= time.monotonic()
        or p.key != key
        or p.tenant_id != session.tenant_id
        or p.user_id != session.user_id
        or not hmac.compare_digest(p.holder, _hash(token or ""))
    ):
        raise SignInError("not a sign-in started from this session, or it was used or expired")
    return p


def _exchange(url: str, code: str, verifier: str) -> str:
    if settings.app_env == "test" and _transport is None:
        raise SignInError("outbound calls are off under APP_ENV=test")
    try:
        with httpx.Client(
            transport=_transport, timeout=EXCHANGE_TIMEOUT, follow_redirects=False
        ) as c:
            r = c.post(
                url,
                json={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"},
            )
        status = r.status_code
        data = r.json() if status == 200 else {}
    except (httpx.HTTPError, ValueError):
        raise SignInError("the key exchange did not answer") from None
    key = data.get("key") if isinstance(data, dict) else None
    key = key.strip() if isinstance(key, str) else ""
    if not 8 <= len(key) <= 1000 or any(ch.isspace() for ch in key):
        raise SignInError(f"the key exchange answered {status} without a key")
    return key


def pick_model(conf: dict, api_key: str) -> str:
    """The model to start on: the recommended one from the provider's own live
    list (``model_pick`` rules). No name is ever assumed: "" when nothing lists."""
    from . import model_pick  # noqa: PLC0415
    from .routers import settings as settings_router  # noqa: PLC0415
    from .routers.connections import MODEL_SKIP  # noqa: PLC0415

    transport = settings_router._transport
    if settings.app_env == "test" and transport is None:
        return ""  # tests never call out
    why, rows = model_pick.fetch(conf, api_key, transport=transport, skip=MODEL_SKIP)
    return model_pick.rank(conf, rows)["recommended"] if why == "ok" else ""


def complete(key: str, *, state: str, code: str, session: Session, token: str | None) -> None:
    """The callback: take the pending sign-in, exchange the code, store the key
    and point the workspace at the endpoint. Raises SignInError."""
    from .routers.settings import save_llm_settings  # noqa: PLC0415

    conf = providers()[key]
    pending = _take(key, state, session, token)
    code = (code or "").strip()
    if not code or len(code) > 2048:
        raise SignInError("no code")
    api_key = _exchange(conf["sign_in"]["exchange"], code, pending.verifier)
    model = pick_model(conf, api_key)
    with db.tenant_conn(session) as conn:
        save_llm_settings(
            conn,
            {"provider": "openai_compat", "base_url": conf["base_url"], "default_model": model},
            api_key,
        )
    log.info("sign-in for a key to %s finished for a workspace", key)


def _norm(u: str | None) -> str:
    return (u or "").strip().rstrip("/").lower()


def rows(session: Session) -> list[dict]:
    """One row per sign-in for a key, the shape of ``llm_cli.login.plans``."""
    from .llm import llm_config  # noqa: PLC0415

    found = providers()
    if not found:
        return []
    with db.tenant_conn(session) as conn:
        cfg = llm_config(conn)
    out = []
    for key, p in found.items():
        on = (cfg["provider"] == "openai_compat" and bool(cfg["key_set"])
              and _norm(cfg["base_url"]) == _norm(p["base_url"]))  # fmt: skip
        out.append({"key": key, "provider": key, "state": "signed_in" if on else "log_in",
                    "link": None, "models": []})  # fmt: skip
    return out


def forget() -> None:
    """Drop every sign-in under way (tests)."""
    with _lock:
        _pending.clear()
