"""/api/policy — the policy as one readable, versioned, editable document.

* ``GET /policy?scope=org|project:<id>`` → ``{scope, version, rules, pending}``
* ``GET /policy/history?scope=`` → ``{scope, versions:[{version, cause, cause_ref,
  created_at, rendered, diff:{added, removed, changed}}]}`` (newest first)
* ``GET /policy/export?scope=`` → the whole policy as markdown (stable order)
* ``POST /policy/rules {scope, text, applies_to?, enforce?}`` → ``{rule, version}``
  (audited tool ``policy.add_rule``)
* ``DELETE /policy/rules/{id}`` → ``{rule, version}`` (audited ``policy.retire_rule``)

Prior and reviewer rules are changed through their own doors
(``/api/priors/{field_id}/confirm|forget``); pending amendments are ``fact``
proposals resolved like any other proposal.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .. import db, policy, tools
from ..auth import current_session
from ..engine.http import errors
from ..session import Session
from ..tools import policy as _policy_tools  # noqa: F401 — registers policy.*

router = APIRouter(prefix="/policy", tags=["policy"])


class RuleIn(BaseModel):
    scope: str = "org"
    text: str = Field(min_length=3, max_length=500)
    applies_to: list[str] = Field(default_factory=list, max_length=20)
    enforce: Literal["advise", "require"] = "advise"


def _scope_errors(fn):
    try:
        return fn()
    except policy.PolicyError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e) or "not found") from None


@router.get("")
def get_policy(scope: str = "org", session: Session = Depends(current_session)) -> dict:
    with db.tenant_conn(session) as conn:
        return _scope_errors(lambda: policy.current(conn, scope))


@router.get("/history")
def get_history(scope: str = "org", limit: int = 100,
                session: Session = Depends(current_session)) -> dict:  # fmt: skip
    with db.tenant_conn(session) as conn:
        return _scope_errors(lambda: policy.history(conn, scope, limit))


@router.get("/export", response_class=PlainTextResponse)
def export(scope: str = "org", session: Session = Depends(current_session)) -> PlainTextResponse:
    with db.tenant_conn(session) as conn:
        text = _scope_errors(lambda: policy.export_markdown(conn, scope))
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


def _rule_out(conn, rule_id) -> dict:
    row = db.query_one(conn, "SELECT * FROM policy_rules WHERE id = %s", (str(rule_id),))
    v = policy.latest_version(conn, row["scope_kind"], row["scope_ref"])
    return {"rule": policy.rule_view(row), "version": v["version"] if v else 0}


def _tool_errors(e: tools.ToolError):
    orig = e.original
    if isinstance(orig, PermissionError):
        raise HTTPException(status_code=403, detail=str(orig)) from None
    if isinstance(orig, LookupError):
        raise HTTPException(status_code=404, detail=str(orig) or "not found") from None
    if isinstance(orig, policy.PolicyError):
        raise HTTPException(status_code=422, detail=str(orig)) from None
    raise e


@router.post("/rules", status_code=201)
def add_rule(body: RuleIn, session: Session = Depends(current_session)) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        try:
            out = tools.call("policy.add_rule", body.model_dump(), conn=conn, session=session)
        except tools.ToolError as e:
            _tool_errors(e)
        return _rule_out(conn, out.rule_id)


@router.delete("/rules/{rule_id}")
def retire_rule(rule_id: UUID, session: Session = Depends(current_session)) -> dict:
    with errors(), db.tenant_conn(session) as conn:
        try:
            out = tools.call("policy.retire_rule", {"rule_id": str(rule_id)}, conn=conn,
                             session=session)  # fmt: skip
        except tools.ToolError as e:
            _tool_errors(e)
        return _rule_out(conn, out.rule_id)
