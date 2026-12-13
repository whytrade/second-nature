"""Audited tools for written policy rules: ``policy.add_rule`` / ``policy.retire_rule``.

Human only: a system session (the worker, a model's run) is refused, so a
model can never write a rule — it proposes amendments as ``fact`` proposals.
Registered under pack ``policy`` (not ``core``) so they are never offered to a
planner or a run as task tools. Each call appends a policy version.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from .. import db, policy
from ..db import TenantConn
from ..session import Role, Session
from .registry import GateDenied, tool


class AddRuleIn(BaseModel):
    scope: str = Field(default="org", description="'org' or 'project:<id>'")
    text: str = Field(min_length=3, max_length=500)
    applies_to: list[str] = Field(default_factory=list, max_length=20,
                                  description="task kinds or tool names; empty = all")  # fmt: skip
    enforce: Literal["advise", "require"] = "advise"


class RuleOut(BaseModel):
    rule_id: UUID
    scope: str
    status: str
    version: int


def _workspace_rule_by_owner(session: Session, scope_kind: str) -> None:
    """The workspace's own rules (scope ``org``) are its owner's to write and
    retire, like every other workspace setting; a member changes a project's."""
    if scope_kind == "org" and session.role != Role.OWNER:
        raise PermissionError("only the workspace owner changes the workspace's rules")


def _version(conn, row) -> int:
    v = policy.latest_version(conn, row["scope_kind"], row["scope_ref"])
    return v["version"] if v else 0


@tool(
    name="policy.add_rule",
    description="Add a written policy rule for the organisation or a project. Human only.",
    effect="write",
    pack="policy",
)
def add_rule(inp: AddRuleIn, *, conn: TenantConn, session: Session) -> RuleOut:
    if session.is_system:
        raise GateDenied("policy.add_rule", "policy rules are written by a person")
    _workspace_rule_by_owner(session, "org" if (inp.scope or "org").strip() == "org" else "project")
    row = policy.add_rule(conn, session, scope=inp.scope, text=inp.text,
                          applies_to=inp.applies_to, enforce=inp.enforce)  # fmt: skip
    return RuleOut(rule_id=row["id"], scope=policy.scope_str(row["scope_kind"], row["scope_ref"]),
                   status=row["status"], version=_version(conn, row))  # fmt: skip


class RetireRuleIn(BaseModel):
    rule_id: UUID


@tool(
    name="policy.retire_rule",
    description="Retire a written policy rule (kept in the history). Human only.",
    effect="write",
    pack="policy",
)
def retire_rule(inp: RetireRuleIn, *, conn: TenantConn, session: Session) -> RuleOut:
    if session.is_system:
        raise GateDenied("policy.retire_rule", "policy rules are written by a person")
    found = db.query_one(conn, "SELECT scope_kind FROM policy_rules WHERE id = %s",
                         (str(inp.rule_id),))  # fmt: skip
    if found is not None:
        _workspace_rule_by_owner(session, found["scope_kind"])
    row = policy.retire_rule(conn, session, inp.rule_id)
    return RuleOut(rule_id=row["id"], scope=policy.scope_str(row["scope_kind"], row["scope_ref"]),
                   status=row["status"], version=_version(conn, row))  # fmt: skip
