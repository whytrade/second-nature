"""/api/settings — the tenant's LLM endpoint, its test, and people.

* ``GET/PUT /settings/llm`` — endpoint, default model, per-app routing, prices.
  The API key is write-only: it is stored in ``secrets`` (key ``llm_api_key``)
  and never returned; responses only carry ``key_set``.
  A key saved for one endpoint is dropped when the endpoint changes without a
  new key: it only ever goes where it was given.
* ``POST /settings/llm/test {base_url?, model?, api_key?} | {cli, model?}`` →
  ``{ok, model, latency_ms, error?, reason?}`` — ONE minimal real completion
  (owner only; the connect screen makes it once a key and a model are in, at
  most ``RATE["test"]`` a minute). ``reason``: wrong_key · no_credit · busy ·
  no_model · down · unreachable · other. Unsaved form values may be tested;
  a stored key is only ever sent to the endpoint it was saved for. ``cli`` runs
  the operator's signed-in vendor CLI instead (``ALLOW_PLAN_CLI``).
* ``POST /settings/llm/key {api_key?, provider?}`` → ``{provider, how,
  problem, listed, models:[{id, name?}], choices, recommended}`` — whose a
  pasted key is, what it can use, the model to start on (``model_pick``;
  owner only, ``RATE["key"]`` a minute). The key goes only to the provider
  list's own endpoints, never to an address from the browser, and never comes
  back. No key: ``provider``'s list with the stored key, only when the
  workspace is saved on that provider.
* ``POST /settings/llm/models {base_url, api_key?}`` → ``{models}`` — what the
  endpoint lists (owner only), so a person picks a model instead of typing it.
* ``provider: "cli"`` (and any ``cli:<adapter>[:model]`` per-app route) needs
  ``ALLOW_PLAN_CLI`` and the owner: the CLI's login is the machine operator's.
* ``POST /settings/people {name, title?}`` → ``{people}`` (via ``people.add``).
* ``PUT /settings/me {name?, color?}`` → ``/auth/me``'s shape: your own name and
  colour (via ``identity.set_own``; anyone, always their own).
* ``PUT /settings/workspace {name?, color?}`` → the same: the workspace's (via
  ``identity.set_workspace``; owner only).
* ``PUT /settings/workspace/logo {png}`` / ``DELETE`` → the same: the workspace's
  logo, one PNG checked by its bytes (``workspace_logo``; via ``identity.set_logo``
  / ``identity.remove_logo``; owner only). ``GET`` it: ``image/png``, to this
  workspace's own signed-in people.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator

from .. import db, model_pick
from ..auth import current_session
from ..config import settings
from ..llm import (
    CliProvider,
    LLMError,
    LLMResult,
    check_base_url,
    llm_config,
    parse_endpoint_route,
    parse_route,
    record_usage,
)
from ..session import Role, Session

router = APIRouter(prefix="/settings", tags=["settings"])

SECRET_KEY = "llm_api_key"


class Price(BaseModel):
    in_: float = Field(default=0, ge=0, alias="in")
    out: float = Field(default=0, ge=0)

    model_config = {"populate_by_name": True}


class LLMSettingsIn(BaseModel):
    provider: Literal["fake", "openai_compat", "cli"] | None = None
    cli: str | None = Field(default=None, max_length=40, description="adapter key (provider cli)")
    base_url: str | None = Field(default=None, max_length=500)
    default_model: str | None = Field(default=None, max_length=200)
    apps: dict[str, str] | None = None
    prices: dict[str, Price] | None = None
    api_key: str | None = Field(default=None, max_length=1000, description="write-only; '' clears")

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        if v:
            check_base_url(v)
        return v

    @field_validator("cli")
    @classmethod
    def _cli(cls, v: str | None) -> str | None:
        from ..llm_cli import ADAPTERS  # noqa: PLC0415

        if v and v not in ADAPTERS:
            raise ValueError(f"unknown CLI {v!r} ({'|'.join(ADAPTERS)})")
        return v

    @field_validator("apps")
    @classmethod
    def _apps(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        from ..llm_cli import ADAPTERS  # noqa: PLC0415

        for app, route in (v or {}).items():
            cli = parse_route(route or "")
            if cli is not None and cli[0] not in ADAPTERS:
                raise ValueError(f"{app}: unknown CLI {cli[0]!r} ({'|'.join(ADAPTERS)})")
            own = parse_endpoint_route(route or "") if cli is None else None
            if own is not None:
                try:
                    check_base_url(own[1])
                except ValueError as e:
                    raise ValueError(f"{app}: {e}") from e
        return v

    def uses_plan(self) -> bool:
        return (
            self.provider == "cli"
            or bool(self.cli)
            or any(parse_route(r or "") for r in (self.apps or {}).values())
        )


def plan_gate(session: Session) -> None:
    """A CLI login belongs to the machine's operator: off unless they enabled it,
    and only a workspace owner may point the workspace at it."""
    if not settings.plan_cli_allowed:
        raise HTTPException(
            status_code=403, detail="Signed-in models are off on this server"
        )
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can use a plan CLI")


def _local(url: str) -> bool:
    """The endpoint is on this machine or the local network (named by address
    or as localhost; nothing is looked up)."""
    import ipaddress  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    host = (urlsplit(url).hostname or "").lower()
    if host in ("localhost",) or host.endswith((".localhost", ".local")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def _connected(conn, cfg: dict[str, Any]) -> bool:
    """A working model is set up: a key, a signed-in CLI, an endpoint on this
    machine or the local network (those need no key), or one that answered
    in the last day."""
    if cfg["provider"] == "fake":
        return False
    if cfg["key_set"] or (cfg["provider"] == "cli" and cfg["cli"]):
        return True
    if cfg.get("default_model") and _local(cfg.get("base_url") or ""):
        return True  # this machine or the local network: no key is what it needs
    row = db.query_one(
        conn,
        "SELECT 1 AS x FROM llm_calls WHERE model = %s AND created_at > now() - interval '1 day' LIMIT 1",
        (cfg.get("default_model") or "",),
    )
    return row is not None


def public_config(conn) -> dict[str, Any]:
    cfg = llm_config(conn)
    return {
        "connected": _connected(conn, cfg),
        "provider": cfg["provider"],
        "cli": cfg["cli"],
        "base_url": cfg["base_url"],
        "default_model": cfg["default_model"],
        "apps": cfg["apps"],
        "prices": cfg["prices"],
        "key_set": cfg["key_set"],
    }


def save_llm_settings(conn, patch: dict[str, Any], api_key: str | None = None) -> dict:
    """Merge ``patch`` (provider/base_url/default_model/apps/prices) into
    ``tenants.settings.llm``; store/clear the key in ``secrets``. Returns the
    public config (never the key)."""
    row = db.query_one(conn, "SELECT settings FROM tenants WHERE id = %s", (conn.tenant_id,))
    current = dict(((row or {}).get("settings") or {}).get("llm") or {})
    was = llm_config(conn)["base_url"]
    current.update({k: v for k, v in patch.items() if v is not None})
    if api_key is None and patch.get("base_url") and not _same(patch["base_url"], was):
        api_key = ""  # a new endpoint and no new key: the old key never goes there
    db.execute(
        conn,
        "UPDATE tenants SET settings = jsonb_set(settings, '{llm}', %s, true) WHERE id = %s",
        (db.Jsonb(current), conn.tenant_id),
    )
    if api_key is not None:
        if api_key.strip():
            db.execute(
                conn,
                """
                INSERT INTO secrets (tenant_id, key, value) VALUES (%s, %s, %s)
                ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value
                """,
                (conn.tenant_id, SECRET_KEY, api_key.strip()),
            )
        else:
            db.execute(conn, "DELETE FROM secrets WHERE key = %s", (SECRET_KEY,))
    return public_config(conn)


@router.get("/llm")
def get_llm_settings(session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return public_config(conn)


@router.put("/llm")
def put_llm_settings(body: LLMSettingsIn, session: Session = Depends(current_session)) -> dict:
    if session.role != Role.OWNER:
        raise HTTPException(
            status_code=403, detail="only the workspace owner can change LLM settings"
        )
    if body.uses_plan():
        plan_gate(session)
    if body.provider == "cli" and not body.cli:
        raise HTTPException(status_code=422, detail="provider cli needs a cli")
    patch: dict[str, Any] = body.model_dump(exclude={"api_key", "prices"}, exclude_none=True)
    if body.prices is not None:
        patch["prices"] = {m: {"in": p.in_, "out": p.out} for m, p in body.prices.items()}
    with db.tenant_conn(session) as conn:
        return save_llm_settings(conn, patch, body.api_key)


# --- the Test button ----------------------------------------------------------

TEST_APP = "connection_test"
# Tests swap in an httpx MockTransport. With APP_ENV=test and none set, the
# probe refuses instead of calling out (tests never reach a real model).
_transport: httpx.BaseTransport | None = None


class LLMTestIn(BaseModel):
    cli: str | None = Field(default=None, max_length=40)
    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(
        default=None, max_length=1000, description="write-only, never stored"
    )


def _same(a: str | None, b: str | None) -> bool:
    return (a or "").strip().rstrip("/").lower() == (b or "").strip().rstrip("/").lower()


def _stored_key(conn) -> str | None:
    row = db.query_one(conn, "SELECT value FROM secrets WHERE key = %s", (SECRET_KEY,))
    return row["value"] if row and row["value"] else None


def _error_text(e: Exception, key: str) -> str:
    from openai import APIConnectionError, APIStatusError, APITimeoutError  # noqa: PLC0415

    if isinstance(e, APITimeoutError):
        text = "timed out"
    elif isinstance(e, APIConnectionError):
        text = f"cannot connect: {e.__cause__ or e}"
    elif isinstance(e, APIStatusError):
        body = e.body if isinstance(e.body, dict) else {}
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        msg = (err or {}).get("message") if isinstance(err, dict) else None
        text = f"{e.status_code} {msg or e.message}"
    else:
        text = f"{type(e).__name__}: {e}"
    if key:
        text = text.replace(key, "••••")
    return " ".join(text.split())[:400]


def _reason(e: Exception) -> str:
    """The plain cause of a failed call (``model_pick.reason``)."""
    from openai import APIConnectionError, APIStatusError  # noqa: PLC0415

    if isinstance(e, APIConnectionError):  # a timeout is one too
        return "unreachable"
    if isinstance(e, APIStatusError):
        body = e.body if isinstance(e.body, dict) else {}
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        msg = (err or {}).get("message") if isinstance(err, dict) else None
        return model_pick.reason(e.status_code, str(msg or e.message or ""))
    return "other"


# At most this many calls a minute, per person, per kind (in this process): the
# connect screen makes them by itself, so a loop or a held key cannot run up calls.
RATE = {"key": 20, "test": 30}
_hits: dict[tuple, deque] = {}
_hits_lock = threading.Lock()


def _rate(session: Session, kind: str) -> None:
    now = time.monotonic()
    with _hits_lock:
        q = _hits.setdefault((session.tenant_id, session.user_id, kind), deque())
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= RATE[kind]:
            raise HTTPException(status_code=429, detail="Too many tries. Wait a minute.",
                                headers={"Retry-After": "30"})  # fmt: skip
        q.append(now)


def probe(base_url: str, api_key: str, model: str) -> dict[str, Any]:
    """One minimal chat completion, shaped exactly like the app's own calls."""
    from openai import OpenAI  # noqa: PLC0415

    if settings.app_env == "test" and _transport is None:
        return {"ok": False, "model": model, "latency_ms": 0,
                "error": "outbound model calls are off under APP_ENV=test"}  # fmt: skip
    client = OpenAI(
        api_key=api_key or "unused",
        base_url=base_url or None,
        timeout=20.0,
        max_retries=0,
        http_client=httpx.Client(transport=_transport) if _transport is not None else None,
    )
    t0 = time.monotonic()
    try:
        resp = client.chat.completions.create(
            model=model,
            max_tokens=8,
            messages=[{"role": "user", "content": "Reply with the word ok."}],
        )
    except Exception as e:  # noqa: BLE001 — every failure is the answer
        return {"ok": False, "model": model, "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": _error_text(e, api_key), "reason": _reason(e)}  # fmt: skip
    usage = getattr(resp, "usage", None)
    return {
        "ok": True,
        "model": getattr(resp, "model", None) or model,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "tokens_in": getattr(usage, "prompt_tokens", 0) or 0,
        "tokens_out": getattr(usage, "completion_tokens", 0) or 0,
    }


@router.post("/llm/test")
def test_llm(body: LLMTestIn, session: Session = Depends(current_session)) -> dict:
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can test the model")
    _rate(session, "test")
    with db.tenant_conn(session) as conn:
        cfg = llm_config(conn)
        if body.cli or (body.base_url is None and cfg["provider"] == "cli"):
            return _test_cli(conn, session, body.cli or cfg["cli"],
                             body.model if body.model is not None else cfg["default_model"])  # fmt: skip
        base = (body.base_url if body.base_url is not None else cfg["base_url"]) or ""
        model = (body.model or cfg["default_model"] or "").strip()
        base = base.strip()
        if not base and not model and cfg["provider"] == "fake":
            return {"ok": True, "model": "fake", "latency_ms": 0, "provider": "fake"}
        if not base or not model:
            raise HTTPException(status_code=422, detail="base URL and model are both needed")
        if not base.startswith(("http://", "https://")):
            raise HTTPException(
                status_code=422, detail="base URL must start with http:// or https://"
            )
        try:
            check_base_url(base)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        key = (body.api_key or "").strip()
        if not key and _same(base, cfg["base_url"]):
            # The stored key only ever goes to the endpoint it was saved with.
            key = _stored_key(conn) or ""
        if not key and _same(base, settings.llm_base_url):
            key = settings.llm_api_key
        out = probe(base, key, model)
        if out["ok"]:
            record_usage(
                conn,
                TEST_APP,
                LLMResult(text="", model=out["model"], tokens_in=out.pop("tokens_in", 0),
                          tokens_out=out.pop("tokens_out", 0), duration_ms=out["latency_ms"]),
            )  # fmt: skip
        return {"provider": "openai_compat", **out}


class LLMModelsIn(BaseModel):
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str | None = Field(default=None, max_length=1000, description="write-only, never stored")


MODELS_MAX = 200


def list_models(base_url: str, api_key: str, limit: int = MODELS_MAX) -> list[str]:
    """The models an OpenAI-compatible endpoint lists (``GET …/models``), in its
    order (the first ``limit``); [] when it lists none or does not answer.
    Never raises."""
    if settings.app_env == "test" and _transport is None:
        return []
    try:
        with httpx.Client(transport=_transport, timeout=8.0, follow_redirects=False) as c:
            r = c.get(base_url.rstrip("/") + "/models",
                      headers={"Authorization": f"Bearer {api_key}"} if api_key else {})  # fmt: skip
        data = r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001 — no list is the answer
        return []
    data = data if isinstance(data, dict) else {}
    rows = [x for x in data.get("data") or data.get("models") or [] if isinstance(x, dict)]
    ids = [str(x.get("id") or x.get("name") or x.get("model") or "").strip() for x in rows]
    return list(dict.fromkeys(i for i in ids if i and len(i) <= 200))[:limit]


@router.post("/llm/models")
def llm_models(body: LLMModelsIn, session: Session = Depends(current_session)) -> dict:
    """``{models}``: what the endpoint itself lists, so a person picks a model
    instead of knowing its name (owner only: it may carry the key). The stored
    key only ever goes to the endpoint it was saved for."""
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can list models")
    base = body.base_url.strip()
    if not base.startswith(("http://", "https://")):
        raise HTTPException(status_code=422, detail="base URL must start with http:// or https://")
    try:
        check_base_url(base)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    with db.tenant_conn(session) as conn:
        cfg = llm_config(conn)
        key = (body.api_key or "").strip()
        if not key and _same(base, cfg["base_url"]):
            key = _stored_key(conn) or ""
    if not key and _same(base, settings.llm_base_url):
        key = settings.llm_api_key
    return {"models": list_models(base, key)}


class LLMKeyIn(BaseModel):
    api_key: str | None = Field(default=None, max_length=1000,
                                description="write-only: never stored, never returned")  # fmt: skip
    provider: str | None = Field(default=None, max_length=40, description="a hint, or the saved one")


@router.post("/llm/key")
def llm_key(body: LLMKeyIn, session: Session = Depends(current_session)) -> dict:
    """Whose a pasted key is, the models it can use and the one to start on
    (``model_pick``). With no key: ``provider``'s list with the stored key, only
    when the workspace is saved on that provider's endpoint."""
    from .connections import MODEL_SKIP, key_tiles  # noqa: PLC0415

    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can connect a model")
    _rate(session, "key")
    tiles = key_tiles()
    tile = next((t for t in tiles if t["key"] == body.provider), None)
    offline = settings.app_env == "test" and _transport is None
    key = (body.api_key or "").strip()
    if key:
        return model_pick.recognise(key, tiles, hint=tile["key"] if tile else None,
                                    transport=_transport, offline=offline, skip=MODEL_SKIP)  # fmt: skip
    if tile is None:
        raise HTTPException(status_code=422, detail="a key or a provider is needed")
    with db.tenant_conn(session) as conn:
        cfg = llm_config(conn)
        stored = _stored_key(conn) if _same(tile["base_url"], cfg["base_url"]) else None
    if not stored and _same(tile["base_url"], settings.llm_base_url):
        stored = settings.llm_api_key or None
    public = bool((tile.get("list") or {}).get("public"))
    if offline or not (stored or public):
        return model_pick.answer(tile, "stored" if stored else None, "ok", [])
    why, rows = model_pick.fetch(tile, stored or "", transport=_transport, skip=MODEL_SKIP)
    return model_pick.answer(tile, "stored" if stored else None, why, rows)


CLI_TEST_TIMEOUT = 90


def _test_cli(conn, session: Session, key: str, model: str | None) -> dict:
    from .. import llm_cli  # noqa: PLC0415

    plan_gate(session)
    if key not in llm_cli.ADAPTERS:
        raise HTTPException(status_code=422, detail=f"unknown CLI {key!r}")
    model = (model or "").strip()
    if settings.app_env == "test" and llm_cli.search_path is None:
        return {"provider": "cli", "ok": False, "model": model or key, "latency_ms": 0,
                "error": "outbound model calls are off under APP_ENV=test"}  # fmt: skip
    t0 = time.monotonic()
    p = CliProvider(TEST_APP, adapter=key, model=model,
                    timeout=min(CLI_TEST_TIMEOUT, settings.plan_cli_timeout))  # fmt: skip
    try:
        r = p.complete("", "Reply with the word ok.")
    except LLMError as e:
        return {"provider": "cli", "ok": False, "model": model or key,
                "latency_ms": int((time.monotonic() - t0) * 1000), "error": str(e)[:400]}  # fmt: skip
    record_usage(conn, TEST_APP, r)
    return {"provider": "cli", "ok": True, "model": r.model, "latency_ms": r.duration_ms}


# --- who you are, and the workspace -----------------------------------------------


def _identity(tool_name: str, body: dict, session: Session) -> dict:
    from .. import tools  # noqa: PLC0415
    from ..tools import identity  # noqa: F401, PLC0415 — registers identity.*
    from .auth import me_payload  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        try:
            tools.call(tool_name, body, conn=conn, session=session)
        except tools.ToolValidationError as e:
            raise HTTPException(status_code=422, detail="name or colour not accepted") from e
        except tools.GateDenied as e:
            raise HTTPException(status_code=403, detail=e.reason) from None
    return me_payload(session)


class IdentityIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    color: str | None = Field(default=None, max_length=20)


@router.put("/me")
def put_me(body: IdentityIn, session: Session = Depends(current_session)) -> dict:
    """Your own name and colour (always your own row). → ``/auth/me``'s shape."""
    return _identity("identity.set_own", body.model_dump(exclude_none=True), session)


@router.put("/workspace")
def put_workspace(body: IdentityIn, session: Session = Depends(current_session)) -> dict:
    """The workspace's name and colour. Owner only. → ``/auth/me``'s shape."""
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner changes this")
    return _identity("identity.set_workspace", body.model_dump(exclude_none=True), session)


class LogoIn(BaseModel):
    png: str = Field(min_length=8, max_length=280_000)


def _logo(tool_name: str, body: dict, session: Session) -> dict:
    from .. import tools, workspace_logo  # noqa: PLC0415
    from ..tools import identity  # noqa: F401, PLC0415 — registers identity.*
    from .auth import me_payload  # noqa: PLC0415

    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner changes this")
    with db.tenant_conn(session) as conn:
        try:
            tools.call(tool_name, body, conn=conn, session=session)
        except tools.ToolValidationError as e:
            raise HTTPException(status_code=422, detail="not a picture") from e
        except tools.GateDenied as e:
            raise HTTPException(status_code=403, detail=e.reason) from None
        except tools.ToolError as e:
            if isinstance(e.original, workspace_logo.NotAPicture):
                raise HTTPException(status_code=422, detail=str(e.original)) from None
            raise
    return me_payload(session)


@router.put("/workspace/logo")
def put_logo(body: LogoIn, session: Session = Depends(current_session)) -> dict:
    """The workspace's logo: one PNG (checked by its bytes). Owner only. → ``/auth/me``."""
    return _logo("identity.set_logo", {"png": body.png}, session)


@router.delete("/workspace/logo")
def delete_logo(session: Session = Depends(current_session)) -> dict:
    """No logo: the mark is made from the name again. Owner only. → ``/auth/me``."""
    return _logo("identity.remove_logo", {}, session)


@router.get("/workspace/logo")
def get_logo(session: Session = Depends(current_session)) -> Response:
    """This workspace's logo, to its own signed-in people (tenant from the session)."""
    from .. import workspace_logo  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        row = workspace_logo.read(conn)
    if row is None:
        raise HTTPException(status_code=404, detail="no logo")
    return Response(content=bytes(row["png"]), media_type="image/png", headers=PICTURE_HEADERS)


PICTURE_HEADERS = {
    "Cache-Control": "private, max-age=31536000, immutable",  # the URL carries the version
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}


# --- people ---------------------------------------------------------------------


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=200)


@router.post("/people")
def add_person(body: PersonIn, session: Session = Depends(current_session)) -> dict:
    from ..engine.projects import list_people  # noqa: PLC0415
    from ..onboarding import add_people  # noqa: PLC0415

    with db.tenant_conn(session) as conn:
        add_people(conn, session, [body.model_dump()])
        return {"people": list_people(conn)}
