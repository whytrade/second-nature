"""@tool decorator + module-level registry + call() entrypoint.

Design contract — kept explicit because the agent layer's safety properties
all flow from these rules:

1. Tools are typed: Pydantic input model, Pydantic output model. The input
   model is what an LLM sees in the JSON schema; nothing else crosses that
   boundary.

2. The function body sees more than the LLM does. ``conn: TenantConn``,
   ``session: Session`` and ``ctx: ToolContext`` are injected by ``call()``
   as keyword-only kwargs (only the ones the function declares). They are
   NOT fields on the input model and cannot be passed by an external caller.
   The ``*,`` separating positional input from kwargs is load-bearing — the
   decorator enforces it at registration time.

3. Forbidden input field names (``conn``, ``session``, ``ctx``,
   ``tenant_id``, ``user_id``, ``current_user``) cannot appear on the input
   model. Registration raises. Tenant scope comes from the session, never
   from a parameter.

4. Same-transaction invariant. The body runs inside a savepoint of the
   caller's tenant transaction; on success the ``ok`` audit row is written in
   that same outer txn, so work and log commit (or roll back) together. A
   body that raises is rolled back by its savepoint and its audit row is
   written on an independent connection, so the failure is recorded even if
   the caller then rolls back. There is never a state where the log says
   something happened and the DB says it didn't.

5. Validation failures don't touch the DB before failing, so their log row
   also commits independently (admin_conn).

6. Wall-clock timeout. ``statement_timeout`` is set for the duration of the
   body's savepoint (and restored afterwards). This catches DB-bound work
   that stalls; pure-Python CPU loops and subprocesses are not interrupted —
   tools that shell out must enforce their own timeout.

7. Tool-calls-tool. A body MAY invoke another tool via ``call()`` with the
   same conn. The nested call gets its own savepoint and audit row; the
   outer status reflects the nested failure only if the outer body re-raises.

8. ``effect`` is metadata the engine's gates read: tools whose effect is
   send/spend/delete/publish always need a human gate unless a confirmed
   prior covers that exact tool.

9. Attribution. The audit row records ``session.user_id`` and, when the call
   came in on a named access key (an outside agent, ``backend/access_keys.py``),
   that key's id and name — on every row, nested calls included.

10. Linked tools. A tool a workspace plugged in (``Provider``) is resolved per
    tenant through the same ``get``/``call``: same validation (against the
    schema the server gave), savepoint and audit row (``linked_server_id``).
"""

from __future__ import annotations

import inspect
import json
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_type_hints
from uuid import UUID, uuid4

import psycopg
from pydantic import BaseModel, ValidationError

from .. import db
from ..config import settings
from ..session import Session

Effect = Literal["read", "write", "send", "spend", "delete", "publish"]
EFFECTS: frozenset[str] = frozenset({"read", "write", "send", "spend", "delete", "publish"})
# Effects that always require a human gate (unless a confirmed prior covers the tool).
GATED_EFFECTS: frozenset[str] = frozenset({"send", "spend", "delete", "publish"})
# Minimum spacing of ``ToolContext.heartbeat`` lines (tests set it to 0).
HEARTBEAT_SECONDS = 5.0


class Status:
    """Mirrors the CHECK constraint on tool_call_log.status (the authority)."""

    OK = "ok"
    VALIDATION_ERROR = "validation_error"
    TOOL_ERROR = "tool_error"
    TIMEOUT = "timeout"
    GATE_DENIED = "gate_denied"


# Names reserved for decorator-injected dependencies.
_FORBIDDEN_INPUT_FIELDS = frozenset(
    {"conn", "session", "ctx", "tenant_id", "user_id", "current_user"}
)
_INJECTABLE = frozenset({"conn", "session", "ctx"})


# --- Exceptions -------------------------------------------------------------


class ToolNotFound(KeyError):
    """No tool registered under this name."""


class ToolValidationError(ValueError):
    """Input payload failed Pydantic validation. Logged as
    ``validation_error``; the body never ran."""

    def __init__(self, tool_name: str, errors: Any):
        self.tool_name = tool_name
        self.errors = errors
        super().__init__(f"tool {tool_name!r} input validation failed: {errors}")


class ToolError(Exception):
    """Wraps an exception raised by a tool body. Logged as ``tool_error``."""

    def __init__(self, tool_name: str, original: BaseException):
        self.tool_name = tool_name
        self.original = original
        super().__init__(f"tool {tool_name!r} raised: {type(original).__name__}: {original}")


class GateDenied(Exception):
    """Raised by a tool body to deliberately refuse the call. Distinct from
    ToolError: ``gate_denied`` means "the system worked as designed and said
    no," not "something broke."
    """

    def __init__(self, tool_name: str, reason: str):
        self.tool_name = tool_name
        self.reason = reason
        super().__init__(f"gate denied {tool_name!r}: {reason}")


# --- Context ----------------------------------------------------------------


@dataclass
class ToolContext:
    """Per-call context handed to tool bodies that declare ``ctx``.

    ``store`` is the tenant's file store (``backend/storage.py``): tools
    address files by relative key through it. ``data_dir`` is the local folder
    behind it (``DATA_DIR/<tenant_id>``), created on first access; prefer
    ``store``.

    ``checkpoint()`` journals a step. Inside a worker RUN (``run_id`` set) the
    line is written on an independent short connection so a polling UI sees it
    land as it happens; journal lines are facts, append-only. If the body then
    fails, its savepoint still rolls back every EFFECT, and ``call()`` appends
    a ``failed`` line naming the progress lines whose effects were rolled back
    — history is never deleted. Outside a run (a human's direct call) the line
    rides the body's savepoint as before, so a failed call leaves none.

    ``heartbeat()`` is a rate-limited ``progress`` line for long tools
    (at most one per ``HEARTBEAT_SECONDS``); it keeps stale detection honest.
    """

    conn: db.TenantConn
    session: Session
    tool: str
    run_id: UUID | None = None
    task_id: UUID | None = None
    proposal_id: UUID | None = None
    checkpoints: list[dict[str, Any]] = field(default_factory=list)
    call_id: str = field(default_factory=lambda: uuid4().hex[:12])
    progress_ids: list[str] = field(default_factory=list)
    _last_beat: float = 0.0

    @property
    def data_dir(self) -> Path:
        path = Path(settings.data_dir).resolve() / str(self.session.tenant_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def store(self):
        from .. import storage  # noqa: PLC0415

        return storage.get_store(self.session.tenant_id)

    def checkpoint(self, kind: str, summary: str, data: dict[str, Any] | None = None) -> dict:
        from .. import engine  # noqa: PLC0415 — engine imports tools

        payload = {"tool": self.tool, **(data or {})}
        row = None
        if self.run_id is not None:
            payload |= {"progress": True, "call": self.call_id}
            row = engine.add_checkpoint_now(
                self.session.tenant_id, kind=kind, summary=summary, data=payload,
                run_id=self.run_id, task_id=self.task_id,
            )  # fmt: skip
            if row is not None:
                self.progress_ids.append(str(row["id"]))
        if row is None:
            row = engine.add_checkpoint(
                self.conn,
                kind=kind,
                summary=summary,
                data=payload,
                run_id=self.run_id,
                task_id=self.task_id,
            )
        self.checkpoints.append(row)
        return row

    def heartbeat(self, summary: str, data: dict[str, Any] | None = None) -> dict | None:
        """A ``progress`` line, at most one per ``HEARTBEAT_SECONDS``; only
        inside a run (a direct call has nobody polling its journal)."""
        if self.run_id is None:
            return None
        now = time.monotonic()
        if self._last_beat and now - self._last_beat < HEARTBEAT_SECONDS:
            return None
        self._last_beat = now
        return self.checkpoint("progress", summary, data)


# --- Registry ---------------------------------------------------------------


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    func: Callable[..., BaseModel]
    timeout_seconds: float | None
    effect: str
    pack: str
    injects: frozenset[str]
    heartbeat: bool = False  # emits ctx.heartbeat lines: judged on real silence
    # A tenant's LINKED tool (``backend/linked_tools.py``): which server it
    # lives on. Its name, description and schema were written by that server
    # (untrusted text). ``needs_look``: it is new or changed since a person
    # last looked — no prior passes its gate until they look again.
    linked_server_id: UUID | None = None
    needs_look: bool = False

    @property
    def linked(self) -> bool:
        return self.linked_server_id is not None

    def spec(self) -> dict[str, Any]:
        """JSON-able description (for /api/tools and LLM tool definitions)."""
        return {
            "name": self.name,
            "description": self.description,
            "effect": self.effect,
            "pack": self.pack,
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
        }


# Module-level dict: enumerable, inspectable, impossible to instantiate twice.
_registry: dict[str, RegisteredTool] = {}

# Set (per thread) while one pack's ``tools.py`` is being loaded again: its
# ``@tool`` calls are collected here, then ``replace`` swaps them in at once.
_collecting = threading.local()


@contextmanager
def collecting(pack: str, replaces: frozenset[str]) -> Iterator[dict[str, RegisteredTool]]:
    """Collect the tools one pack's ``tools.py`` registers instead of
    registering them. Inside, a tool must say ``pack=<pack>`` and may reuse
    only a name in ``replaces`` (the names that pack registered last time);
    any other name already taken is refused, as at first load."""
    found: dict[str, RegisteredTool] = {}
    _collecting.into = (pack, replaces, found)
    try:
        yield found
    finally:
        _collecting.into = None


def replace(old: frozenset[str], new: dict[str, RegisteredTool]) -> None:
    """Put one pack's newly loaded tools in place of the ones it had: a name
    it registers again is replaced, a name it no longer registers goes away.
    Added before removed, so a tool kept across the change is never missing."""
    _registry.update(new)
    for name in old - set(new):
        _registry.pop(name, None)


def tool(
    *,
    name: str,
    description: str,
    timeout_seconds: float | None = None,
    effect: Effect = "write",
    pack: str = "core",
    heartbeat: bool = False,
) -> Callable[[Callable[..., BaseModel]], Callable[..., BaseModel]]:
    """Register a typed tool.

    Required function shape::

        @tool(name="notes.create", description="...", effect="write", pack="core")
        def create_note(inp: CreateNoteIn, *, conn: TenantConn, session: Session,
                        ctx: ToolContext) -> CreateNoteOut:
            ...

    - First parameter is positional (the Pydantic input).
    - Every subsequent parameter MUST be keyword-only and one of
      ``conn``/``session``/``ctx``. The ``*,`` is load-bearing.
    - Return annotation must be a Pydantic ``BaseModel`` subclass.
    """

    def decorator(func: Callable[..., BaseModel]) -> Callable[..., BaseModel]:
        into = getattr(_collecting, "into", None)
        if into is not None and pack != into[0]:
            raise ValueError(f"@tool {name!r}: a tool in packs/{into[0]}/tools.py says pack={pack!r}; "
                             f"it must be pack={into[0]!r}")  # fmt: skip
        if into is not None and name in into[2]:
            raise ValueError(f"@tool: {name!r} is registered twice in packs/{into[0]}/tools.py")
        if name in _registry and (into is None or name not in into[1]):
            existing = _registry[name].func
            raise ValueError(
                f"@tool: a tool named {name!r} is already registered "
                f"(by {existing.__module__}.{existing.__name__}). "
                "Tool names must be globally unique."
            )
        if effect not in EFFECTS:
            raise ValueError(f"@tool {name!r}: effect {effect!r} not in {sorted(EFFECTS)}")

        injects = _validate_signature(name, func)
        input_model, output_model = _extract_models(name, func)
        _validate_input_model_fields(name, input_model)

        (into[2] if into is not None else _registry)[name] = RegisteredTool(
            name=name,
            description=description,
            input_model=input_model,
            output_model=output_model,
            func=func,
            timeout_seconds=timeout_seconds,
            effect=effect,
            pack=pack,
            injects=injects,
            heartbeat=heartbeat,
        )
        return func

    return decorator


def _validate_signature(name: str, func: Callable) -> frozenset[str]:
    params = list(inspect.signature(func).parameters.values())
    if not params:
        raise TypeError(f"@tool {name!r}: function must take at least the input parameter")
    if params[0].kind not in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.POSITIONAL_ONLY,
    ):
        raise TypeError(f"@tool {name!r}: first parameter (the input) must be positional")
    injects = set()
    for p in params[1:]:
        if p.kind != inspect.Parameter.KEYWORD_ONLY:
            raise TypeError(
                f"@tool {name!r}: dependency parameter {p.name!r} must be "
                "keyword-only — put `*,` before it. The `*,` prevents a "
                "caller from positionally passing conn/session by accident."
            )
        if p.name not in _INJECTABLE:
            raise TypeError(
                f"@tool {name!r}: keyword-only parameter {p.name!r} is not "
                f"injectable; allowed: {sorted(_INJECTABLE)}"
            )
        injects.add(p.name)
    return frozenset(injects)


def _extract_models(name: str, func: Callable) -> tuple[type[BaseModel], type[BaseModel]]:
    # get_type_hints resolves PEP 563 stringified annotations (any module
    # using `from __future__ import annotations`); inspect alone hands us strings.
    try:
        hints = get_type_hints(func)
    except NameError as e:
        raise TypeError(f"@tool {name!r}: could not resolve type hints — {e}") from e

    first = next(iter(inspect.signature(func).parameters.values()))
    if first.name not in hints:
        raise TypeError(
            f"@tool {name!r}: first parameter must be annotated with a Pydantic input model"
        )
    inp = hints[first.name]
    if not (isinstance(inp, type) and issubclass(inp, BaseModel)):
        raise TypeError(
            f"@tool {name!r}: first parameter type {inp!r} is not a Pydantic BaseModel subclass"
        )
    if "return" not in hints:
        raise TypeError(
            f"@tool {name!r}: missing return-type annotation; expected a Pydantic BaseModel subclass"
        )
    ret = hints["return"]
    if not (isinstance(ret, type) and issubclass(ret, BaseModel)):
        raise TypeError(f"@tool {name!r}: return type {ret!r} is not a Pydantic BaseModel subclass")
    return inp, ret


def _validate_input_model_fields(name: str, model: type[BaseModel]) -> None:
    forbidden = set(model.model_fields) & _FORBIDDEN_INPUT_FIELDS
    if forbidden:
        raise TypeError(
            f"@tool {name!r}: input model {model.__name__} has forbidden "
            f"field(s) {sorted(forbidden)}. These names are reserved for "
            "decorator-injected dependencies and must never appear on an "
            "LLM-facing tool input schema."
        )


# --- Public introspection ---------------------------------------------------


class Provider:
    """A source of tenant-scoped tools that are not in this repo (today: the
    tool servers a workspace linked). ``lookup(conn, name)`` → the tool or
    None; ``listing(conn)`` → every tool the tenant behind ``conn`` has."""

    def lookup(self, conn: db.TenantConn, name: str) -> RegisteredTool | None:  # pragma: no cover
        raise NotImplementedError

    def listing(self, conn: db.TenantConn) -> list[RegisteredTool]:  # pragma: no cover
        raise NotImplementedError


_providers: list[Provider] = []


def register_provider(provider: Provider) -> None:
    if not any(type(p) is type(provider) for p in _providers):
        _providers.append(provider)


def get(name: str, conn: db.TenantConn | None = None) -> RegisteredTool:
    """The tool registered under ``name``. Built-in tools are global; with a
    tenant ``conn`` the tenant's own linked tools resolve too (a built-in name
    always wins, so a linked server can never shadow one). A name not found
    first looks again after loading any pack whose files changed."""
    reg = _registry.get(name)
    if reg is None and _refresh():
        reg = _registry.get(name)
    if reg is not None:
        return reg
    if conn is not None and not name.startswith("_"):
        for provider in _providers:
            reg = provider.lookup(conn, name)
            if reg is not None:
                return reg
    raise ToolNotFound(name)


def _refresh() -> bool:
    """Load again the tools of any pack whose files changed since they were
    loaded (``packs.refresh_tools``); True when the registry changed."""
    from .. import packs  # noqa: PLC0415 — packs imports the tools lazily too

    return packs.refresh_tools()


def tenant_tools(conn: db.TenantConn) -> list[RegisteredTool]:
    """The tenant's tools that come from providers (linked servers), by name."""
    found = [t for p in _providers for t in p.listing(conn) if t.name not in _registry]
    return sorted(found, key=lambda t: t.name)


def list_tools(pack: str | None = None) -> list[RegisteredTool]:
    """Every registered tool (optionally one pack's), sorted by name.
    Tools whose name starts with ``_`` are test infrastructure and excluded."""
    return [
        t
        for n, t in sorted(_registry.items())
        if not n.startswith("_") and (pack is None or t.pack == pack)
    ]


def schema(names: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """name → spec (description, effect, pack, input/output JSON schema)."""
    selected = list_tools() if names is None else [get(n) for n in names]
    return {t.name: t.spec() for t in selected}


def llm_tools(names: Iterable[str] | None = None) -> list[Any]:
    """Registered tools as ``backend.llm.LLMTool`` definitions for tool use.
    Dots are not portable in function names, so ``a.b`` is exposed as
    ``a__b``; ``from_llm_name`` maps it back."""
    from ..llm import LLMTool  # noqa: PLC0415

    selected = list_tools() if names is None else [get(n) for n in names]
    return [
        LLMTool(
            name=t.name.replace(".", "__"),
            description=t.description,
            input_schema=t.input_model.model_json_schema(),
        )
        for t in selected
    ]


def from_llm_name(llm_name: str) -> str:
    return llm_name.replace("__", ".")


# --- Call entrypoint --------------------------------------------------------


def call(
    name: str,
    payload: dict[str, Any],
    *,
    conn: db.TenantConn,
    session: Session,
    run_id: UUID | None = None,
    proposal_id: UUID | None = None,
    task_id: UUID | None = None,
) -> BaseModel:
    """Invoke a registered tool by name with a raw input payload.

    ``conn`` is the caller's tenant transaction (it must belong to
    ``session``'s tenant). Flow:
      1. Resolve the tool; validate the payload. On failure write a
         ``validation_error`` row via admin_conn and raise ToolValidationError.
      2. Run the body inside a savepoint with ``statement_timeout`` if the tool
         declared one. QueryCanceled → ``timeout``; GateDenied →
         ``gate_denied``; anything else → ``tool_error`` (raised as ToolError).
      3. ok → audit row in the caller's txn; failure → savepoint rolled back,
         audit row on an independent connection, then re-raise.

    ``run_id`` / ``proposal_id`` link the audit row to the run or the approved
    proposal that caused this call. ``task_id`` defaults to the run's task.
    Returns the output model instance.
    """
    if not isinstance(conn, db.TenantConn):
        raise TypeError("tools.call() requires a TenantConn")
    if conn.tenant_id != session.tenant_id:
        raise ValueError("tools.call(): conn and session belong to different tenants")
    _refresh()  # a pack tool edited since it loaded runs as it now reads
    reg = get(name, conn)
    started = time.monotonic()
    server = reg.linked_server_id

    try:
        inp = reg.input_model.model_validate(payload)
    except ValidationError as ve:
        errors = ve.errors(include_url=False)
        _log_independent(
            reg.name,
            session,
            run_id,
            proposal_id,
            payload,
            None,
            Status.VALIDATION_ERROR,
            json.dumps(errors, default=str),
            started,
            server,
        )
        raise ToolValidationError(name, errors) from ve

    if task_id is None and run_id is not None:
        row = db.query_one(conn, "SELECT task_id FROM runs WHERE id = %s", (run_id,))
        task_id = row["task_id"] if row else None

    ctx = ToolContext(
        conn=conn,
        session=session,
        tool=name,
        run_id=run_id,
        task_id=task_id,
        proposal_id=proposal_id,
    )
    kwargs = {
        k: v for k, v in (("conn", conn), ("session", session), ("ctx", ctx)) if k in reg.injects
    }

    status, error, exc, output = Status.OK, None, None, None
    prev_timeout = None
    if reg.timeout_seconds is not None:
        prev_timeout = db.query_one(conn, "SELECT current_setting('statement_timeout') AS t")["t"]
    try:
        with conn.raw.transaction():  # savepoint around the body
            if reg.timeout_seconds is not None:
                # SET LOCAL doesn't bind parameters; set_config does, so no
                # number ever flows into a SQL string.
                db.execute(
                    conn,
                    "SELECT set_config('statement_timeout', %s, true)",
                    (str(int(reg.timeout_seconds * 1000)),),
                )
            output = reg.func(inp, **kwargs)
            if not isinstance(output, reg.output_model):
                raise TypeError(
                    f"tool returned {type(output).__name__!r} but is declared to "
                    f"return {reg.output_model.__name__!r}"
                )
    except psycopg.errors.QueryCanceled as e:
        status, error, exc = Status.TIMEOUT, "tool exceeded wall-clock timeout", e
    except GateDenied as e:
        status, error, exc = Status.GATE_DENIED, e.reason, e
    except Exception as e:  # noqa: BLE001 — every body failure is audited
        status, error, exc = Status.TOOL_ERROR, f"{type(e).__name__}: {e}", e
    finally:
        # Restore before the log INSERT so the body's timeout can't trip it
        # (and so an outer timeout isn't clobbered).
        if prev_timeout is not None:
            db.execute(conn, "SELECT set_config('statement_timeout', %s, true)", (prev_timeout,))

    if exc is None:
        out_json = output.model_dump(mode="json")
        db.execute(
            conn,
            """
            INSERT INTO tool_call_log
                (tenant_id, tool, input, output, status, error, duration_ms,
                 user_id, run_id, proposal_id, access_key_id, access_key_name,
                 linked_server_id)
            VALUES (%s, %s, %s, %s, 'ok', NULL, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                session.tenant_id,
                name,
                db.Jsonb(_jsonable(payload)),
                db.Jsonb(out_json),
                _ms(started),
                session.user_id,
                run_id,
                proposal_id,
                session.key_id,
                session.key_name,
                server,
            ),
        )
        return output

    _log_independent(
        name, session, run_id, proposal_id, payload, None, status, error, started, server
    )
    if ctx.progress_ids:
        _journal_rollback(ctx, error)
    if isinstance(exc, (GateDenied, psycopg.errors.QueryCanceled)):
        raise exc
    raise ToolError(name, exc) from exc


# --- Log writers ------------------------------------------------------------


def _log_independent(
    tool_name: str,
    session: Session,
    run_id: UUID | None,
    proposal_id: UUID | None,
    payload: Any,
    output: Any,
    status: str,
    error: str | None,
    started: float,
    linked_server_id: UUID | None = None,
) -> None:
    """Write an audit row on its own connection (admin_conn) so it commits
    regardless of what the caller's transaction does next. Used only when no
    tool work survived (validation failure, or the body's savepoint rolled
    back), so there is nothing to reconcile it against."""
    with db.admin_conn() as admin:
        db.execute(
            admin,
            """
            INSERT INTO tool_call_log
                (tenant_id, tool, input, output, status, error, duration_ms,
                 user_id, run_id, proposal_id, access_key_id, access_key_name,
                 linked_server_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                session.tenant_id,
                tool_name,
                db.Jsonb(_jsonable(payload)),
                db.Jsonb(output) if output is not None else None,
                status,
                error,
                _ms(started),
                session.user_id,
                run_id,
                proposal_id,
                session.key_id,
                session.key_name,
                linked_server_id,
            ),
        )


def log_refusal(reg: RegisteredTool, payload: Any, *, session: Session, reason: str) -> None:
    """Audit a call that was refused BEFORE the body could run (the caller is
    not allowed this tool): a ``gate_denied`` row on its own connection, so
    the refusal is on record whatever the caller does next."""
    _log_independent(
        reg.name, session, None, None, payload, None, Status.GATE_DENIED, reason,
        time.monotonic(), reg.linked_server_id,
    )  # fmt: skip


def _journal_rollback(ctx: ToolContext, error: str | None) -> None:
    """The body failed after journalling progress on its own connection: say
    so in an appended ``failed`` line instead of deleting those facts."""
    from .. import engine  # noqa: PLC0415

    n = len(ctx.progress_ids)
    summary = f"{ctx.tool} failed; its effects were rolled back ({n} step{'s' * (n != 1)} above)"
    data = {"tool": ctx.tool, "call": ctx.call_id, "rolled_back": list(ctx.progress_ids),
            "error": (error or "")[:500]}  # fmt: skip
    try:
        engine.add_checkpoint_now(
            ctx.session.tenant_id, kind="failed", summary=summary[:300], data=data,
            run_id=ctx.run_id, task_id=ctx.task_id,
        )  # fmt: skip
    except Exception:  # noqa: BLE001 — the audit row is already written
        pass


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _jsonable(value: Any) -> Any:
    """Best-effort coercion of a raw payload (may hold UUIDs, Decimals…)."""
    return json.loads(json.dumps(value, default=str))
