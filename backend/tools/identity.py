"""Identity (core): a person's own name and colour, and the workspace's.

* ``identity.set_own`` — the caller's name and/or colour: always their own row
  (``session.user_id``), never anyone else's; a new name is also their row on
  the team (``people.user_id``).
* ``identity.set_workspace`` — the workspace's name and/or colour; owner only.

Both are a person's own act in the app: a worker run, an outside agent's key
or a linked folder's client is refused (``GateDenied``; keys are also refused
up front by ``access_keys.PERSON_ONLY_PREFIXES``).

A colour is one of ``COLOURS`` (the swatches the screen offers; the column's
CHECK holds the same list). ``color: null`` leaves it as it is.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .. import db
from ..db import TenantConn
from ..session import Role, Session
from .registry import GateDenied, ToolContext, tool

COLOURS = ("blue", "teal", "green", "amber", "coral", "violet", "graphite")
Colour = Literal["blue", "teal", "green", "amber", "coral", "violet", "graphite"]


class IdentityIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    color: Colour | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        if not v:
            raise ValueError("a name can't be empty")
        return v


class IdentityOut(BaseModel):
    name: str
    color: Colour | None


def _a_person(name: str, session: Session, ctx: ToolContext) -> None:
    if session.user_id is None or session.is_agent or session.link_id is not None:
        raise GateDenied(name, "a person changes this in the app")
    if ctx.run_id is not None or ctx.proposal_id is not None:
        raise GateDenied(name, "a person changes this in the app, not a run")


@tool(
    name="identity.set_own",
    description="Change your own name or colour (how you are shown).",
    effect="write",
    pack="core",
)
def set_own(
    inp: IdentityIn, *, conn: TenantConn, session: Session, ctx: ToolContext
) -> IdentityOut:
    _a_person("identity.set_own", session, ctx)
    if inp.name is not None:
        db.execute(conn, "UPDATE users SET name = %s WHERE id = %s", (inp.name, session.user_id))
        db.execute(
            conn, "UPDATE people SET name = %s WHERE user_id = %s", (inp.name, session.user_id)
        )
    if inp.color is not None:
        db.execute(conn, "UPDATE users SET color = %s WHERE id = %s", (inp.color, session.user_id))
    row = db.query_one(conn, "SELECT name, color FROM users WHERE id = %s", (session.user_id,))
    if row is None:
        raise GateDenied("identity.set_own", "no such person here")
    return IdentityOut(name=row["name"], color=row["color"])


@tool(
    name="identity.set_workspace",
    description="Change the workspace's name or colour. Owner only.",
    effect="write",
    pack="core",
)
def set_workspace(
    inp: IdentityIn, *, conn: TenantConn, session: Session, ctx: ToolContext
) -> IdentityOut:
    _a_person("identity.set_workspace", session, ctx)
    if session.role != Role.OWNER:
        raise GateDenied("identity.set_workspace", "only the workspace owner changes this")
    if inp.name is not None:
        db.execute(conn, "UPDATE tenants SET name = %s WHERE id = %s", (inp.name, conn.tenant_id))
    if inp.color is not None:
        db.execute(conn, "UPDATE tenants SET color = %s WHERE id = %s", (inp.color, conn.tenant_id))
    row = db.query_one(conn, "SELECT name, color FROM tenants WHERE id = %s", (conn.tenant_id,))
    return IdentityOut(name=row["name"], color=row["color"])


# --- the workspace's logo (owner only) ------------------------------------------------


class LogoIn(BaseModel):
    png: str = Field(min_length=8, max_length=280_000, description="a PNG, base64")


class LogoOut(BaseModel):
    sha256: str | None
    width: int | None = None
    height: int | None = None


class NoLogoIn(BaseModel):
    pass


def _owner(name: str, session: Session, ctx: ToolContext) -> None:
    _a_person(name, session, ctx)
    if session.role != Role.OWNER:
        raise GateDenied(name, "only the workspace owner changes this")


@tool(
    name="identity.set_logo",
    description="Give the workspace its logo (a PNG); its mark is made from it. Owner only.",
    effect="write",
    pack="core",
)
def set_logo(inp: LogoIn, *, conn: TenantConn, session: Session, ctx: ToolContext) -> LogoOut:
    from .. import workspace_logo  # noqa: PLC0415

    _owner("identity.set_logo", session, ctx)
    raw = workspace_logo.decode(inp.png)
    w, h = workspace_logo.check_png(raw)
    return LogoOut(sha256=workspace_logo.save(conn, raw, session.user_id), width=w, height=h)


@tool(
    name="identity.remove_logo",
    description="Take the workspace's logo away; its mark is made from its name again. Owner only.",
    effect="write",
    pack="core",
)
def remove_logo(inp: NoLogoIn, *, conn: TenantConn, session: Session, ctx: ToolContext) -> LogoOut:
    from .. import workspace_logo  # noqa: PLC0415

    _owner("identity.remove_logo", session, ctx)
    workspace_logo.remove(conn)
    return LogoOut(sha256=None)
