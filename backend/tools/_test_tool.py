"""Infrastructure test fixture: one tool whose body branches on input so the
suite can walk every code path of ``call()`` (ok / raise / gate_denied /
timeout / checkpoint / write) without a real business tool.

Underscore-prefixed: ``load_all()`` skips it, so it is only registered when a
test imports this module.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..db import TenantConn
from ..session import Session
from .registry import GateDenied, ToolContext, tool


class EchoIn(BaseModel):
    behavior: Literal["ok", "raise", "gate_denied", "sleep", "write_then_raise"] = "ok"
    echo: str = "hello"
    raise_message: str = "intentional test failure"
    gate_reason: str = "intentional test denial"
    # pg_sleep, so statement_timeout actually fires (time.sleep would not).
    sleep_seconds: float = Field(default=0.0, ge=0.0, le=30.0)
    checkpoint: bool = False


class EchoOut(BaseModel):
    behavior_observed: str
    echo: str


# 200ms: short enough to trigger reliably, generous enough not to flake.
@tool(
    name="_test",
    description="Infrastructure test fixture. Not for product use.",
    timeout_seconds=0.2,
    effect="write",
    pack="core",
)
def _test(inp: EchoIn, *, conn: TenantConn, session: Session, ctx: ToolContext) -> EchoOut:
    if inp.checkpoint:
        ctx.checkpoint("tool", f"echo {inp.echo}")
    if inp.behavior == "ok":
        return EchoOut(behavior_observed="ok", echo=inp.echo)
    if inp.behavior == "raise":
        raise ValueError(inp.raise_message)
    if inp.behavior == "gate_denied":
        raise GateDenied("_test", inp.gate_reason)
    if inp.behavior == "sleep":
        with conn.raw.cursor() as cur:
            cur.execute("SELECT pg_sleep(%s)", (inp.sleep_seconds,))
        return EchoOut(behavior_observed="sleep", echo=inp.echo)
    if inp.behavior == "write_then_raise":
        with conn.raw.cursor() as cur:
            cur.execute("UPDATE tenants SET name = %s", (inp.echo,))
        raise ValueError(inp.raise_message)
    raise AssertionError(f"unreachable: behavior={inp.behavior!r}")
