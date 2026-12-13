"""LLM layer — provider-neutral shapes, the provider contract, and three
providers: ``OpenAICompatProvider`` (any OpenAI-compatible endpoint + API key),
``CliProvider`` (a vendor's official CLI signed in with the operator's plan;
``backend/llm_cli/``) and ``FakeProvider`` (deterministic, dispatches on the AI
app's name).

Two methods make a provider:

* ``complete(system, messages, *, json_schema=None, max_tokens=…)``
* ``complete_with_tools(system, messages, tools, *, max_tokens=…)``

One request, one response — there is no streaming surface. Callers go through
``get_llm(app, conn)`` so swapping providers/models is configuration (tenant
``settings.llm`` → env), not code.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .config import settings

# ---------------------------------------------------------------------------
# Provider-neutral shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LLMTool:
    """A tool the model can invoke. ``input_schema`` is a JSON schema."""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class LLMToolCall:
    """One tool invocation produced by the model; ``arguments`` already parsed."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMMessage:
    """A conversation turn. ``tool_calls`` on assistant turns that called
    tools; ``tool_call_id`` on a ``tool`` turn names the call it answers."""

    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    tool_call_id: str | None = None


Messages = str | list[LLMMessage] | list[dict[str, Any]]


@dataclass
class LLMResult:
    text: str
    data: Any | None = None  # parsed JSON when json_schema was given
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    app: str = ""
    duration_ms: int = 0
    cost_micros: int = 0
    billing: Literal["api", "plan"] = "api"  # plan = the operator's CLI plan: cost 0


class Provider(Protocol):
    app: str
    model: str

    def complete(
        self,
        system: str,
        messages: Messages,
        *,
        json_schema: dict | None = None,
        max_tokens: int = 1024,
    ) -> LLMResult: ...

    def complete_with_tools(
        self, system: str, messages: Messages, tools: list[LLMTool], *, max_tokens: int = 2048
    ) -> LLMResult: ...


class LLMError(RuntimeError):
    pass


class LLMNotSupported(LLMError):
    """The provider cannot do this kind of call (e.g. tool calling through a CLI)."""


def normalize_messages(messages: Messages) -> list[LLMMessage]:
    """Accept a bare string (one user turn), dicts ({role, content}) or LLMMessages."""
    if isinstance(messages, str):
        return [LLMMessage(role="user", content=messages)]
    out: list[LLMMessage] = []
    for m in messages:
        if isinstance(m, LLMMessage):
            out.append(m)
        else:
            out.append(
                LLMMessage(
                    role=m.get("role", "user"),
                    content=m.get("content", "") or "",
                    tool_call_id=m.get("tool_call_id"),
                )
            )
    return out


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _cost_micros(prices: dict[str, Any], model: str, tokens_in: int, tokens_out: int) -> int:
    # prices are USD per million tokens, so micro-USD per token == the price.
    p = prices.get(model) or {}
    return round(tokens_in * float(p.get("in", 0)) + tokens_out * float(p.get("out", 0)))


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json(text: str) -> Any | None:
    """Parse model output as JSON, tolerating a ```json fence. None on failure."""
    try:
        return json.loads(_FENCE.sub("", text.strip()))
    except (json.JSONDecodeError, TypeError):
        return None


def extract_json(text: str) -> Any | None:
    """``parse_json``, else the first balanced JSON object found in prose."""
    data = parse_json(text)
    if data is not None:
        return data
    dec = json.JSONDecoder()
    for i, ch in enumerate(text or ""):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text, i)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    return None


# ---------------------------------------------------------------------------
# OpenAI-compatible provider
# ---------------------------------------------------------------------------


class OpenAICompatProvider:
    def __init__(
        self,
        app: str,
        *,
        model: str,
        base_url: str = "",
        api_key: str = "",
        prices: dict[str, Any] | None = None,
        timeout: float = 120.0,
    ):
        self.app = app
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.prices = prices or {}
        self.timeout = timeout
        self._client = None

    @property
    def client(self):
        if not self.model:
            raise LLMError(
                f"no model configured for app {self.app!r}: set LLM_MODEL or the tenant's LLM settings"
            )
        if self._client is None:
            from openai import OpenAI  # noqa: PLC0415 — keep import cost off the fake path

            # Local endpoints often need no key; the SDK insists on a non-empty one.
            # Redirects are never followed: the endpoint was checked (``check_base_url``),
            # where it points next was not, and the key would go along.
            self._client = OpenAI(
                api_key=self.api_key or "unused",
                base_url=self.base_url or None,
                timeout=self.timeout,
                http_client=no_redirects_client(),
            )
        return self._client

    def complete(
        self,
        system: str,
        messages: Messages,
        *,
        json_schema: dict | None = None,
        max_tokens: int = 1024,
    ) -> LLMResult:
        if json_schema is not None:
            system = (
                f"{system}\n\nRespond with a single JSON object only, matching this JSON schema:\n"
                f"{json.dumps(json_schema)}"
            )
        kwargs: dict[str, Any] = {}
        if json_schema is not None:
            kwargs["response_format"] = {"type": "json_object"}
        t0 = time.monotonic()
        resp = self.client.chat.completions.create(
            model=self.model,
            max_tokens=max_tokens,
            messages=_to_openai(system, normalize_messages(messages)),
            **kwargs,
        )
        text = resp.choices[0].message.content or ""
        return self._result(
            resp, text, t0, data=parse_json(text) if json_schema is not None else None
        )

    def complete_with_tools(
        self, system: str, messages: Messages, tools: list[LLMTool], *, max_tokens: int = 2048
    ) -> LLMResult:
        api_tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in tools
        ]
        t0 = time.monotonic()
        resp = self.client.chat.completions.create(
            model=self.model,
            max_tokens=max_tokens,
            messages=_to_openai(system, normalize_messages(messages)),
            tools=api_tools or None,
            tool_choice="auto" if api_tools else None,
        )
        msg = resp.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                # Pass malformed JSON through; the caller reports it back to the
                # model as a tool error, which is the right repair path.
                args = {"_raw": tc.function.arguments}
            calls.append(LLMToolCall(id=tc.id, name=tc.function.name, arguments=args))
        result = self._result(resp, msg.content or "", t0)
        result.tool_calls = calls
        return result

    def _result(self, resp: Any, text: str, t0: float, data: Any | None = None) -> LLMResult:
        usage = getattr(resp, "usage", None)
        tin = getattr(usage, "prompt_tokens", 0) or 0
        tout = getattr(usage, "completion_tokens", 0) or 0
        model = getattr(resp, "model", None) or self.model
        return LLMResult(
            text=text,
            data=data,
            tokens_in=tin,
            tokens_out=tout,
            model=model,
            app=self.app,
            duration_ms=int((time.monotonic() - t0) * 1000),
            cost_micros=_cost_micros(self.prices, self.model, tin, tout),
        )


def _to_openai(system: str, messages: list[LLMMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        if m.role == "assistant" and m.tool_calls:
            out.append(
                {
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                        }
                        for tc in m.tool_calls
                    ],
                }
            )
        elif m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content})
        else:
            out.append({"role": m.role, "content": m.content})
    return out


# ---------------------------------------------------------------------------
# Plan CLI provider (the vendor's own client, signed in by the operator)
# ---------------------------------------------------------------------------

_JSON_ASK = "Respond with a single JSON object only, matching this JSON schema:\n{schema}"
_JSON_RETRY = (
    "\n\nYour previous reply was not a JSON object. Reply again with ONLY the JSON object: "
    "no prose, no code fence."
)


def render_prompt(system: str, messages: list[LLMMessage], json_schema: dict | None) -> str:
    """One stdin prompt: instructions, the turns (labelled when there are several),
    and the JSON request last."""
    parts = [system.strip()] if system.strip() else []
    if len(messages) == 1 and messages[0].role == "user":
        parts.append(messages[0].content)
    elif messages:
        turns = []
        for m in messages:
            label = {"tool": "tool result"}.get(m.role, m.role)
            body = m.content
            if m.tool_calls:
                body += "".join(
                    f"\n[called {c.name} {json.dumps(c.arguments)}]" for c in m.tool_calls
                )
            turns.append(f"### {label}\n{body}")
        parts.append("The conversation so far:\n\n" + "\n\n".join(turns))
    if json_schema is not None:
        parts.append(_JSON_ASK.format(schema=json.dumps(json_schema)))
    return "\n\n".join(parts)


class CliProvider:
    """``complete`` through a vendor CLI: one request → one subprocess → one
    answer, text only. Billed to the operator's plan, so ``cost_micros`` is 0
    and ``billing`` is ``plan``. Tool calling is not offered."""

    def __init__(self, app: str, *, adapter: str, model: str = "", timeout: float | None = None):
        from . import llm_cli  # noqa: PLC0415

        try:
            self.adapter = llm_cli.get_adapter(adapter)
        except llm_cli.CliError as e:
            raise LLMError(str(e)) from None
        self.app = app
        self.model = model or ""
        self.timeout = timeout

    def _call(self, prompt: str):
        from . import llm_cli  # noqa: PLC0415

        if not settings.plan_cli_allowed:
            raise LLMError("Signed-in models are off on this server")
        try:
            return llm_cli.call(self.adapter.key, prompt, model=self.model, timeout=self.timeout)
        except llm_cli.CliError as e:
            raise LLMError(str(e)) from None

    def complete(
        self,
        system: str,
        messages: Messages,
        *,
        json_schema: dict | None = None,
        max_tokens: int = 1024,  # the CLIs take no output cap; the prompt stays the cap
    ) -> LLMResult:
        prompt = render_prompt(system, normalize_messages(messages), json_schema)
        t0 = time.monotonic()
        out = self._call(prompt)
        tin = out.tokens_in if out.tokens_in is not None else estimate_tokens(prompt)
        tout = out.tokens_out if out.tokens_out is not None else estimate_tokens(out.text)
        text, data = out.text, None
        if json_schema is not None:
            data = extract_json(text)
            if data is None:  # one bounded retry
                again = self._call(prompt + _JSON_RETRY)
                tin += again.tokens_in if again.tokens_in is not None else estimate_tokens(prompt)
                tout += (
                    again.tokens_out
                    if again.tokens_out is not None
                    else estimate_tokens(again.text)
                )
                text, data = again.text, extract_json(again.text)
        return LLMResult(
            text=text,
            data=data,
            tokens_in=tin,
            tokens_out=tout,
            model=out.model or self.model or self.adapter.key,
            app=self.app,
            duration_ms=int((time.monotonic() - t0) * 1000),
            cost_micros=0,
            billing="plan",
        )

    def complete_with_tools(
        self, system: str, messages: Messages, tools: list[LLMTool], *, max_tokens: int = 2048
    ) -> LLMResult:
        raise LLMNotSupported(
            f"tool calling is not available through a plan CLI ({self.adapter.key}): "
            f"route {self.app!r} to an API model"
        )


# ---------------------------------------------------------------------------
# Fake provider (tests, demos, no key configured)
# ---------------------------------------------------------------------------


@dataclass
class FakeRequest:
    app: str
    system: str
    messages: list[LLMMessage]
    json_schema: dict | None = None
    tools: list[LLMTool] | None = None
    model: str = ""

    @property
    def last_user(self) -> str:
        for m in reversed(self.messages):
            if m.role == "user":
                return m.content
        return ""


FakeHandler = Callable[[FakeRequest], "str | dict"]
_fake_handlers: dict[str, FakeHandler] = {}


def register_fake(app: str, handler: FakeHandler) -> None:
    """Register the deterministic handler for an AI app (``backend/<app>/fake.py``).
    Re-registering replaces the previous handler (tests may override)."""
    _fake_handlers[app] = handler


def _default_fake(req: FakeRequest) -> str | dict:
    # Harmless default for apps without a handler: empty object for JSON
    # requests, a short echo otherwise. Never calls a tool.
    if req.json_schema is not None:
        return {}
    return f"[fake:{req.app}] {req.last_user[:200]}"


class FakeProvider:
    def __init__(self, app: str, *, model: str = "", prices: dict[str, Any] | None = None):
        self.app = app
        self.model = model or "fake"
        self.prices = prices or {}

    def _run(self, system, messages, json_schema=None, tools=None) -> tuple[Any, list[LLMMessage]]:
        msgs = normalize_messages(messages)
        handler = _fake_handlers.get(self.app, _default_fake)
        req = FakeRequest(
            app=self.app,
            system=system,
            messages=msgs,
            json_schema=json_schema,
            tools=tools,
            model=self.model,
        )
        return handler(req), msgs

    def _result(self, system: str, msgs: list[LLMMessage], text: str, **kw: Any) -> LLMResult:
        tin = estimate_tokens(system + "".join(m.content for m in msgs))
        tout = estimate_tokens(text)
        return LLMResult(
            text=text,
            tokens_in=tin,
            tokens_out=tout,
            model=self.model,
            app=self.app,
            cost_micros=_cost_micros(self.prices, self.model, tin, tout),
            **kw,
        )

    def complete(
        self,
        system: str,
        messages: Messages,
        *,
        json_schema: dict | None = None,
        max_tokens: int = 1024,
    ) -> LLMResult:
        out, msgs = self._run(system, messages, json_schema=json_schema)
        if isinstance(out, dict):
            return self._result(system, msgs, json.dumps(out), data=out)
        text = str(out)
        return self._result(
            system, msgs, text, data=parse_json(text) if json_schema is not None else None
        )

    def complete_with_tools(
        self, system: str, messages: Messages, tools: list[LLMTool], *, max_tokens: int = 2048
    ) -> LLMResult:
        """A handler returns a str (plain text) or a dict
        ``{"text": str?, "tool_calls": [{"name", "arguments", "id"?}]}``."""
        out, msgs = self._run(system, messages, tools=tools)
        if isinstance(out, dict):
            calls = [
                LLMToolCall(
                    id=c.get("id") or f"call_{i}", name=c["name"], arguments=c.get("arguments", {})
                )
                for i, c in enumerate(out.get("tool_calls", []))
            ]
            return self._result(system, msgs, out.get("text", ""), tool_calls=calls)
        return self._result(system, msgs, str(out))


# ---------------------------------------------------------------------------
# Resolution + usage accounting
# ---------------------------------------------------------------------------


def llm_config(conn=None) -> dict[str, Any]:
    """Effective LLM settings for a tenant: tenant ``settings.llm`` over env.
    Never includes the key's value, only whether one is set."""
    tenant: dict[str, Any] = {}
    has_tenant_key = False
    if conn is not None:
        from . import db  # noqa: PLC0415

        row = db.query_one(conn, "SELECT settings FROM tenants WHERE id = %s", (conn.tenant_id,))
        tenant = ((row or {}).get("settings") or {}).get("llm") or {}
        has_tenant_key = _tenant_key(conn) is not None
    base_url = tenant.get("base_url") or settings.llm_base_url
    own_endpoint = not _same_endpoint(base_url, settings.llm_base_url)
    provider = tenant.get("provider") or settings.llm_provider
    return {
        "provider": provider,
        "cli": tenant.get("cli") or "",
        "base_url": base_url,
        # A plan CLI's model is its own (blank = the CLI's default), never LLM_MODEL.
        "default_model": tenant.get("default_model")
        or ("" if provider == "cli" else settings.llm_model),
        "apps": tenant.get("apps") or {},
        "prices": tenant.get("prices") or {},
        # The operator's env key only ever goes to the operator's env endpoint.
        "key_set": has_tenant_key or (bool(settings.llm_api_key) and not own_endpoint),
    }


def check_base_url(url: str) -> str:
    """Validate a tenant-supplied LLM ``base_url``: http(s) only, and the host
    must resolve to public addresses — loopback/private hosts only when the
    operator allows local model servers (``ALLOW_LOCAL_LLM``; on in dev/test).
    Link-local / cloud-metadata addresses are always refused. Raises ValueError."""
    from . import netguard  # noqa: PLC0415

    try:
        netguard.check_url(url, allow_private=settings.local_llm_allowed)
    except netguard.BlockedURL as e:
        hint = "" if settings.local_llm_allowed else " (local endpoints need ALLOW_LOCAL_LLM=1)"
        raise ValueError(f"base_url not allowed: {e}{hint}") from e
    return url


def no_redirects_client(**kwargs: Any):
    """The HTTP client every model endpoint is called with: a redirect is an
    answer, never followed (the SDK's own client follows them)."""
    import httpx  # noqa: PLC0415

    return httpx.Client(follow_redirects=False, **kwargs)


def _checked(app: str, url: str) -> None:
    """A tenant's own endpoint, checked again at use (its name may point
    somewhere else now, or the operator's flag may have changed since it was
    saved)."""
    try:
        check_base_url(url)
    except ValueError as e:
        raise LLMError(f"{app!r}: {e}") from e


def _same_endpoint(a: str | None, b: str | None) -> bool:
    return (a or "").strip().rstrip("/").lower() == (b or "").strip().rstrip("/").lower()


def _on_this_machine(url: str | None) -> bool:
    """A loopback endpoint by its literal host (no lookup): localhost, 127.x, ::1."""
    import ipaddress  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    host = (urlsplit(url or "").hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _tenant_key(conn) -> str | None:
    from . import db  # noqa: PLC0415

    row = db.query_one(conn, "SELECT value FROM secrets WHERE key = 'llm_api_key'")
    return row["value"] if row and row["value"] else None


def parse_route(value: str) -> tuple[str, str] | None:
    """``cli:<adapter>[:model]`` → (adapter, model); anything else is an API model id."""
    if not value.startswith("cli:"):
        return None
    adapter, _, model = value[4:].partition(":")
    return adapter.strip(), model.strip()


def parse_endpoint_route(value: str) -> tuple[str, str] | None:
    """``<model>@<base_url>`` → (model, base_url): this one app on its own
    OpenAI-compatible endpoint (a small local model for the voice router, say)."""
    model, sep, url = value.partition("@")
    url = url.strip().rstrip("/")
    if not sep or not model.strip() or not url.startswith(("http://", "https://")):
        return None
    return model.strip(), url


def get_llm(app: str, conn=None) -> Provider:
    """Provider for an AI app. Per-app routing: tenant ``settings.llm.apps[app]``
    (an API model id, ``<model>@<base_url>`` for another endpoint, or
    ``cli:<adapter>[:model]`` for a plan CLI) → the tenant's provider +
    ``default_model`` → env. So one app can run on a plan or a local model while
    another runs on an API key.
    APP_ENV=test always yields the fake provider (tests never call a real LLM) —
    except a CLI route while a test has pointed ``llm_cli.search_path`` at the
    fake CLI, the only CLI the suite can ever find."""
    from . import llm_cli  # noqa: PLC0415

    cfg = llm_config(conn)
    route = (cfg["apps"].get(app) or "").strip()
    cli = parse_route(route)
    if cli is None and not route and cfg["provider"] == "cli":
        cli = (cfg["cli"], cfg["default_model"])
    if cli is not None and (settings.app_env != "test" or llm_cli.search_path is not None):
        if not settings.plan_cli_allowed:
            raise LLMError("Signed-in models are off on this server")
        return CliProvider(app, adapter=cli[0], model=cli[1])
    own = parse_endpoint_route(route) if cli is None else None
    if own is not None:
        route = own[0]
    model = (route if cli is None else "") or (
        cfg["default_model"] if cfg["provider"] != "cli" else ""
    )
    if settings.app_env == "test":
        return FakeProvider(app, model=model, prices=cfg["prices"])
    if own is not None:
        _checked(app, own[1])
        # A key only ever goes to the endpoint it was given for.
        key = ""
        if _same_endpoint(own[1], cfg["base_url"]) and conn is not None:
            key = _tenant_key(conn) or ""
        if not key and _same_endpoint(own[1], settings.llm_base_url):
            key = settings.llm_api_key
        return OpenAICompatProvider(
            app, model=model, base_url=own[1], api_key=key, prices=cfg["prices"]
        )
    if cfg["provider"] == "fake":
        return FakeProvider(app, model=model, prices=cfg["prices"])
    if cfg["provider"] not in ("openai_compat", "cli"):
        raise LLMError(f"unsupported LLM provider {cfg['provider']!r} (fake|openai_compat|cli)")
    if cfg["provider"] == "cli" and not cfg["base_url"]:
        raise LLMError(f"{app!r} is routed to an API model but no API endpoint is configured")
    key = _tenant_key(conn) if conn is not None else None
    if (
        not key
        and _on_this_machine(cfg["base_url"])
        and settings.local_llm_allowed
        and not _same_endpoint(cfg["base_url"], settings.llm_base_url)
    ):
        # A model server on this machine takes no key (the "Local server" way
        # in): nothing is sent, least of all the operator's env key.
        _checked(app, cfg["base_url"])
        return OpenAICompatProvider(
            app, model=model, base_url=cfg["base_url"], api_key="", prices=cfg["prices"]
        )
    if not key:
        # Never send the operator's env key to an endpoint a tenant chose.
        if not _same_endpoint(cfg["base_url"], settings.llm_base_url):
            raise LLMError(
                "this endpoint needs its own API key: add one in Settings (the server's "
                "key is only used with the server's endpoint)"
            )
        key = settings.llm_api_key
    if not _same_endpoint(cfg["base_url"], settings.llm_base_url):
        _checked(app, cfg["base_url"])  # a tenant's own endpoint; the operator's is trusted
    return OpenAICompatProvider(
        app, model=model, base_url=cfg["base_url"], api_key=key, prices=cfg["prices"]
    )


_USAGE_SQL = """
    INSERT INTO llm_calls
        (tenant_id, app, model, tokens_in, tokens_out, cost_micros, run_id, duration_ms, billing)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def record_usage(conn, app: str, result: LLMResult, run_id=None) -> int:
    """Write one ``llm_calls`` row (append-only) and return its cost_micros.
    A plan CLI's call is ``billing='plan'`` at cost 0: the plan, not the
    workspace, pays for it, so spend charts never count it.

    Spend is a fact the moment the provider answered, so the row is committed
    on its own (tenant-scoped) connection — a run that fails afterwards rolls
    back its work, not its bill; the worker then rolls the row onto the run.
    Falls back to the caller's transaction when the row references a run that
    transaction has not committed yet."""
    import psycopg  # noqa: PLC0415

    from . import db  # noqa: PLC0415
    from .session import Session  # noqa: PLC0415

    plan = result.billing == "plan"
    params = (
        conn.tenant_id,
        app,
        result.model,
        result.tokens_in,
        result.tokens_out,
        0 if plan else result.cost_micros,
        run_id,
        result.duration_ms,
        "plan" if plan else "api",
    )
    try:
        with db.tenant_conn(Session.system(conn.tenant_id)) as own:
            db.execute(own, _USAGE_SQL, params)
    except psycopg.errors.ForeignKeyViolation:
        db.execute(conn, _USAGE_SQL, params)
    return params[5]
