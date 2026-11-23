"""Gates: plan → run → review → approve.

``gate_policy`` says which stages need a human (default plan + review).
Before parking a human gate the engine asks the priors for a CONFIRMED
auto-pass (``resolve_confirmed`` only — a derived prior never auto-passes).
Tools whose effect is send/spend/delete/publish always need a human run gate
unless a confirmed prior covers that exact tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import db, priors
from ..tools import GATED_EFFECTS, ToolNotFound
from ..tools import get as get_tool
from . import DEFAULT_GATE_POLICY, add_checkpoint, create_proposal
from . import tasks as task_ops
from .projects import owner_name

_TRUSTED = ("confirmed", "contested")


@dataclass
class Gate:
    stage: str
    human: bool
    prior: Any | None = None  # priors.Resolved that auto-passed it
    prior_label: str | None = None
    reason: str = ""
    rule: dict | None = None  # the written `require` rule that asks, when one does

    def __bool__(self) -> bool:  # truthy == needs a human
        return self.human


def scopes_for(task: dict) -> list[tuple[str, str]]:
    return [("party", f"project:{task['project_id']}"), ("party_class", f"kind:{task['kind']}")]


def signature(stage: str, task: dict) -> str:
    return f"gate:{stage}:{task['kind']}"


def _confirmed_true(conn, field: str, scopes) -> Any | None:
    r = priors.resolve_confirmed(conn, "gates", field, scopes)
    # Belt and braces: even if a resolver bug returned a derived row, it
    # must not open a gate.
    if r is not None and getattr(r, "trust", None) in _TRUSTED and r.value is True:
        return r
    return None


def _label(conn, resolved) -> str:
    row = db.query_one(conn, "SELECT label FROM facet_fields WHERE id = %s", (resolved.field_id,))
    return (row or {}).get("label") or f"{resolved.facet}.{resolved.field}"


def needs_human(conn, task: dict, stage: str, tool: str | None = None) -> Gate:
    scopes = scopes_for(task)
    if stage == "run" and tool:
        try:
            reg = get_tool(tool, conn)
            effect = reg.effect
        except ToolNotFound:
            reg, effect = None, None
        if effect in GATED_EFFECTS:
            if reg is not None and reg.needs_look:
                # a linked tool that is new or changed: whatever was confirmed
                # was about another version, so it asks until a person looks
                return Gate(stage, True, reason=f"{tool} is new or changed since you last looked")
            r = _confirmed_true(conn, f"auto_pass.tool.{tool}", scopes)
            if r is not None:
                return Gate(stage, False, r, _label(conn, r), f"confirmed prior covers {tool}")
            return Gate(stage, True, reason=f"{tool} has effect {effect}")
    if stage in ("review", "approve"):
        rule = _require_rule(conn, task, tool or (task.get("spec") or {}).get("tool"))
        if rule is not None:
            # a written `require` rule can only make the system ask more: a
            # gate a prior or the gate policy would skip is parked again
            return Gate(stage, True, reason=f"your rule: {rule['text'][:120]}", rule=rule)
    policy = {**DEFAULT_GATE_POLICY, **(task.get("gate_policy") or {})}
    if not policy.get(stage, False):
        return Gate(stage, False, reason="policy")
    r = _confirmed_true(conn, f"auto_pass.{stage}.{task['kind']}", scopes)
    if r is not None:
        return Gate(stage, False, r, _label(conn, r), "confirmed prior")
    return Gate(stage, True, reason="policy")


def _require_rule(conn, task: dict, tool: str | None) -> dict | None:
    """The first active written ``require`` rule about this task (applies_to
    names its kind/tool, or — empty applies_to — its words meet the task's)."""
    from .. import policy  # noqa: PLC0415
    from ..policy.constraints import subject_present  # noqa: PLC0415

    item = " ".join([task.get("title") or "", task.get("description") or "", tool or "",
                     task["kind"]])  # fmt: skip
    for r in policy.applicable(conn, task["project_id"], kind=task["kind"], tool=tool,
                               enforce="require"):  # fmt: skip
        if r["applies_to"] or subject_present(r["text"], item):
            return r
    return None


def record_auto(
    conn,
    task: dict,
    gate: Gate,
    *,
    run_id=None,
    args_from: list[dict] | None = None,
    args: dict | None = None,
) -> dict | None:
    """The receipt for an auto-passed gate: names the prior that opened it
    (and, for a plan gate, the confirmed priors that set its args)."""
    if gate.prior is None:
        return None
    r = gate.prior
    data = {
        "stage": gate.stage,
        "field_id": str(r.field_id),
        "facet": r.facet,
        "field": r.field,
        "label": gate.prior_label,
        "value": r.value,
        "trust": r.trust,
    }
    if args_from:
        data["args_from"] = args_from
    if args is not None:
        data["args"] = args  # what will run, as passed without a person
    return add_checkpoint(
        conn,
        kind="auto_approved",
        summary=f"Auto-approved {gate.stage}: {gate.prior_label}",
        data=data,
        run_id=run_id,
        task_id=task["id"],
    )


def park(
    conn,
    task: dict,
    stage: str,
    *,
    kind: str,
    title: str,
    body: str = "",
    payload: dict | None = None,
    run_id=None,
    source_app: str = "engine",
    source: dict | None = None,
    category: str | None = None,
    priors_used: list[dict] | None = None,
) -> dict:
    """Park a human gate: proposal + task waiting at ``stage``."""
    owner = owner_name(conn)
    proposal = create_proposal(
        conn,
        kind=kind,
        title=title,
        body=body,
        payload=payload or {},
        project_id=task["project_id"],
        milestone_id=task.get("milestone_id"),
        task_id=task["id"],
        run_id=run_id,
        source_app=source_app,
        source=source,
        category=category or f"{stage}_gate",
        signature=signature(stage, task),
        priors_used=priors_used,
    )
    task_ops.wait(conn, task["id"], stage=stage, waiting_on=owner)
    return proposal


def attach_review(conn, task: dict, proposal_id, *, run_id=None) -> dict:
    """Make an executor-raised proposal (e.g. research_ai's insight) the review gate."""
    owner = owner_name(conn)
    row = db.query_one(
        conn,
        """
        UPDATE proposals SET task_id = coalesce(task_id, %s), run_id = coalesce(run_id, %s),
            project_id = coalesce(project_id, %s), milestone_id = coalesce(milestone_id, %s),
            signature = coalesce(signature, %s), category = coalesce(category, 'review_gate')
        WHERE id = %s RETURNING *
        """,
        (
            task["id"],
            run_id,
            task["project_id"],
            task.get("milestone_id"),
            signature("review", task),
            proposal_id,
        ),
    )
    task_ops.wait(conn, task["id"], stage="review", waiting_on=owner)
    return row


def finish_after_review(conn, task: dict, *, run_id=None, summary: str | None = None) -> dict:
    """Review passed (by a human or automatically): the approve gate, then done.
    Returns ``{"done": bool, "proposal": row|None}``."""
    gate = needs_human(conn, task, "approve")
    if gate.human:
        p = park(
            conn,
            task,
            "approve",
            kind="change",
            title=f"Approve {task.get('ref') or task['title']}: {task['title']}",
            body=summary or "",
            payload={"summary": summary or ""},
            run_id=run_id,
        )
        return {"done": False, "proposal": p}
    record_auto(conn, task, gate, run_id=run_id)
    return {"done": True, "proposal": None}
