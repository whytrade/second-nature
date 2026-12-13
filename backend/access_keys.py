"""Named access keys: how a person's own outside agent uses this workspace.

A key is made by a signed-in person for themselves, shown once, and stored
only as a SHA-256. It acts as that user in that user's tenant — never another
— and is accepted ONLY by the agent door (``backend/routers/agent.py``:
``/api/agent/*`` and ``/api/mcp``), never as a session on the rest of the API.

``access_keys`` is a platform table (no RLS, no ``app_user`` grants; see
``alembic/versions/0005_connect.py``): every statement here goes through
``admin_conn`` and is keyed by the key's hash or by the session's own
tenant + user.

What a key may do with a tool is decided here, in code, by ``verdict``:

| tool | ``read`` key | ``read_write`` key |
|---|---|---|
| effect ``read`` | runs | runs |
| effect ``write`` | refused | runs, unless it is a person's decision (below) |
| effect send / spend / delete / publish | refused | never runs: a person is asked (``ask_person``) |
| a linked tool (``backend/linked_tools.py``) the server marks read-only | runs | runs |
| any other linked tool | refused | never runs: a person is asked, like every gated effect |

A person's decision stays a person's: the write tools under ``tasks.``,
``priors.``, ``policy.`` and ``delegate.`` are refused for every key. They
pass or bypass human gates (``tasks.requeue`` records a gate as passed,
``tasks.create`` takes a raw spec and gate policy, ``priors.confirm`` can
open a gate, a hand-over and a written rule are a person's act by law), so a
key that could call them could reach a gated effect without a person. Who a
person is and what the workspace is called (``identity.``) are theirs too.

Every run goes through ``tools.call`` (validation, savepoint, audit row); the
audit row names the key. Refusals are audited too (``gate_denied``), and so
is a call over the per-key rate (``RATE_PER_MINUTE``, refused with 429).

A ``read_write`` key also reports work it does elsewhere (``work.*``,
``backend/engine/outside.py``); a person may give one of their own such keys
a task (``tasks.for_agent``, a person's decision like every ``tasks.`` write).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError

from . import db, engine, packs, tools
from .engine import gates
from .engine import tasks as task_ops
from .session import Role, Session

Scope = Literal["read", "read_write"]
SCOPES: tuple[str, ...] = ("read", "read_write")
KEY_PREFIX = "snk_"
USED_RESOLUTION = timedelta(minutes=1)  # how fresh "last used" is kept
MAX_KEYS_PER_USER = 20
# Write tools that ARE a person's decision (see the module docstring).
PERSON_ONLY_PREFIXES: tuple[str, ...] = (
    "tasks.", "milestones.", "lenses.", "priors.", "policy.", "delegate.", "identity.", "learn.",
)  # fmt: skip
# Tools only a linked folder's client causes (``backend/tools/folder_links.py``).
LINK_ONLY_PREFIXES: tuple[str, ...] = ("folder_links.",)

RUN, ASK = "run", "ask"
# Tool calls one key may make per minute (in this process): an agent stuck in
# a loop is stopped here.
RATE_PER_MINUTE = 120
_hits: dict[UUID, deque[float]] = {}
_hits_lock = threading.Lock()


def allow(key_id: UUID) -> bool:
    now = time.monotonic()
    with _hits_lock:
        q = _hits.setdefault(key_id, deque())
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= RATE_PER_MINUTE:
            return False
        q.append(now)
        return True


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(frozen=True)
class Key:
    id: UUID
    name: str
    scope: str


class Refused(Exception):
    """The key may not do this. ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, *, status: int = 403):
        self.status = status
        super().__init__(message)


# --- keys ---------------------------------------------------------------------------


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "scope": row["scope"],
        "created_at": row["created_at"].isoformat(),
        "last_used_at": row["last_used_at"].isoformat() if row["last_used_at"] else None,
    }


def create(session: Session, *, name: str, scope: str) -> tuple[dict[str, Any], str]:
    """Mint a key for ``session``'s own user. Returns ``(public row, secret)``;
    the secret exists only in this return value."""
    name = name.strip()
    if not name:
        raise ValueError("a key needs a name")
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    if session.user_id is None or session.is_agent:
        raise PermissionError("only a signed-in person makes keys")
    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    with db.admin_conn() as conn:
        live = db.query_one(
            conn,
            "SELECT count(*) AS n FROM access_keys "
            "WHERE tenant_id = %s AND created_by = %s AND revoked_at IS NULL",
            (session.tenant_id, session.user_id),
        )["n"]
        if live >= MAX_KEYS_PER_USER:
            raise ValueError(f"at most {MAX_KEYS_PER_USER} keys; revoke one first")
        row = db.query_one(
            conn,
            """
            INSERT INTO access_keys (key_hash, tenant_id, created_by, name, scope)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, name, scope, created_at, last_used_at
            """,
            (_hash(secret), session.tenant_id, session.user_id, name[:80], scope),
        )
    return _public(row), secret


def list_for(session: Session) -> list[dict[str, Any]]:
    """The signed-in user's own live keys (never the secret, never the hash)."""
    with db.admin_conn() as conn:
        rows = db.query(
            conn,
            """
            SELECT id, name, scope, created_at, last_used_at FROM access_keys
            WHERE tenant_id = %s AND created_by = %s AND revoked_at IS NULL
            ORDER BY created_at, id
            """,
            (session.tenant_id, session.user_id),
        )
    return [_public(r) for r in rows]


def own_reporting_key(session: Session, key_id: UUID) -> Key | None:
    """One of the signed-in person's own live keys that can report work
    (``read_write``): what a task can be given to. None otherwise."""
    if session.user_id is None or session.is_agent:
        return None
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            SELECT id, name, scope FROM access_keys
            WHERE id = %s AND tenant_id = %s AND created_by = %s AND revoked_at IS NULL
              AND scope = 'read_write'
            """,
            (key_id, session.tenant_id, session.user_id),
        )
    return Key(id=row["id"], name=row["name"], scope=row["scope"]) if row else None


def revoke(session: Session, key_id: UUID) -> bool:
    """Revoke one of the signed-in user's own keys. False if it is not theirs."""
    with db.admin_conn() as conn:
        n = db.execute(
            conn,
            """
            UPDATE access_keys SET revoked_at = now()
            WHERE id = %s AND tenant_id = %s AND created_by = %s AND revoked_at IS NULL
            """,
            (key_id, session.tenant_id, session.user_id),
        )
    return n > 0


def resolve(secret: str) -> tuple[Session, Key] | None:
    """The session a key acts as (its maker, in its maker's tenant), or None
    for an unknown or revoked key. Marks the key as used."""
    if not secret.startswith(KEY_PREFIX) or len(secret) > 200:
        return None
    digest = _hash(secret)
    with db.admin_conn() as conn:
        row = db.query_one(
            conn,
            """
            SELECT k.id, k.name, k.scope, k.key_hash, k.last_used_at, u.id AS user_id,
                   u.tenant_id, u.role, u.name AS user_name, u.email
            FROM access_keys k JOIN users u ON u.id = k.created_by AND u.tenant_id = k.tenant_id
            WHERE k.key_hash = %s AND k.revoked_at IS NULL
            """,
            (digest,),
        )
        if row is not None and hmac.compare_digest(row["key_hash"], digest):
            # "last used" to the minute: one write a minute per key, not one per call
            db.execute(
                conn,
                "UPDATE access_keys SET last_used_at = now() WHERE id = %s "
                "AND (last_used_at IS NULL OR last_used_at < now() - %s)",
                (row["id"], USED_RESOLUTION),
            )
    # The index lookup found the row; the comparison itself is constant-time.
    if row is None or not hmac.compare_digest(row["key_hash"], digest):
        return None
    session = Session(
        tenant_id=row["tenant_id"],
        user_id=row["user_id"],
        role=Role(row["role"]),
        name=row["user_name"],
        email=row["email"],
        key_id=row["id"],
        key_name=row["name"],
    )
    return session, Key(id=row["id"], name=row["name"], scope=row["scope"])


# --- what a key may do ----------------------------------------------------------------


def verdict(reg: tools.RegisteredTool, scope: str) -> tuple[str | None, str]:
    """``(RUN | ASK | None, reason)`` for this tool under this scope. ``None``
    means refused, and ``reason`` says why in plain words."""
    if reg.name.startswith(LINK_ONLY_PREFIXES):
        return None, f"{reg.name} is used only by a linked folder's own client"
    if reg.effect == "read":
        return RUN, ""
    if scope != "read_write":
        return None, f"this key only reads; {reg.name} has effect {reg.effect}"
    if reg.effect in tools.GATED_EFFECTS:
        return ASK, f"{reg.name} has effect {reg.effect}: a person decides in the app"
    if reg.effect != "write":
        return None, f"{reg.name} has an effect a key cannot use"
    if reg.name.startswith(PERSON_ONLY_PREFIXES):
        return None, f"{reg.name} is a person's decision; do it in the app"
    return RUN, ""


def tools_for(session: Session, key: Key) -> list[tuple[tools.RegisteredTool, str]]:
    """The tools this key can name: installed for the workspace and not
    refused for its scope. Each with ``RUN`` or ``ASK``."""
    with db.tenant_conn(session) as conn:
        regs = [tools.get(name, conn) for name in packs.all_tools_for(conn)]
    out = []
    for reg in regs:
        mode, _ = verdict(reg, key.scope)
        if mode is not None:
            out.append((reg, mode))
    return out


def call(session: Session, key: Key, name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """One tool call for a key. Returns ``{"status": "ok", "output": …}`` or,
    for a gated effect, ``{"status": "needs_person", …}`` (nothing ran).

    Raises ``Refused`` (not allowed / unknown), ``tools.ToolValidationError``,
    ``tools.GateDenied`` or ``tools.ToolError`` — each already audited."""
    if not session.is_agent or session.key_id != key.id:
        raise Refused("not an access-key session")
    with db.tenant_conn(session) as conn:
        if name not in set(packs.all_tools_for(conn)):
            raise Refused(f"no tool named {name!r} in this workspace", status=404)
        reg = tools.get(name, conn)
    if not allow(key.id):
        reason = f"over {RATE_PER_MINUTE} calls a minute"
        tools.log_refusal(reg, payload, session=session, reason=f"key {key.name!r}: {reason}")
        raise Refused(f"too many calls: at most {RATE_PER_MINUTE} a minute", status=429)
    mode, reason = verdict(reg, key.scope)
    if mode is None:
        tools.log_refusal(reg, payload, session=session, reason=f"key {key.name!r}: {reason}")
        raise Refused(reason)
    if mode == ASK:
        return ask_person(session, key, reg, payload, reason)
    with db.tenant_conn(session) as conn:
        out = tools.call(name, payload, conn=conn, session=session)
        return {"status": "ok", "tool": name, "output": out.model_dump(mode="json")}


def ask_person(
    session: Session, key: Key, reg: tools.RegisteredTool, payload: dict[str, Any], reason: str
) -> dict[str, Any]:
    """A gated effect asked for by a key: NOT run. It becomes what the engine
    already knows — a one-off task whose spec is that tool call, parked at the
    run gate with a pending proposal. A person accepts or rejects it in the
    app; accepting queues the task and the worker runs the tool (then the
    review gate, as for any task). The gate is parked here unconditionally:
    no prior, confirmed or not, passes it for a key."""
    try:
        reg.input_model.model_validate(payload)
    except ValidationError as ve:
        errors = ve.errors(include_url=False)
        tools.log_refusal(reg, payload, session=session, reason=f"invalid input: {errors}")
        raise tools.ToolValidationError(reg.name, errors) from ve
    who = f"{key.name} ({session.name or session.email}'s agent)"
    with db.tenant_conn(session) as conn:
        made = tools.call(
            "tasks.create",
            {
                "title": f"{reg.name} for {key.name}"[:300],
                "kind": "ops",
                "description": f"Asked by {who}.",
                "spec": {"tool": reg.name, "args": payload},
            },
            conn=conn,
            session=session,
        )
        task = task_ops.require_task(conn, made.task_id)
        proposal = gates.park(
            conn,
            task,
            "run",
            kind="change",
            title=f"Run {reg.name} for {task['ref']}?",
            body=f"Asked by {who}. {reason[0].upper()}{reason[1:]}.",
            payload={"tool": reg.name, "args": payload},
            source_app="agent",
            source={"label": key.name, "detail": "access key"},
        )
        engine.add_checkpoint(
            conn,
            kind="note",
            summary=f"{key.name} asked to run {reg.name}; waiting for a person",
            data={"proposal_id": str(proposal["id"]), "access_key": key.name},
            task_id=task["id"],
        )
    tools.log_refusal(
        reg,
        payload,
        session=session,
        reason=f"key {key.name!r}: not run, proposal {proposal['id']} asks a person",
    )
    return {
        "status": "needs_person",
        "tool": reg.name,
        "proposal_id": str(proposal["id"]),
        "task": task["ref"],
        "message": (
            f"Not run. {reg.name} has effect {reg.effect}, which always needs a person: "
            f"{task['ref']} is waiting for a decision in the app."
        ),
    }
