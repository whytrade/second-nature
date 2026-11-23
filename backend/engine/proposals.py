"""Proposals: resolve (one transaction), route, vote, add option, human-raised.

Resolve = lock row (must be pending) → ``priors.record_resolution`` → apply
effects through the audited tool layer (``tools.call``) → checkpoint →
``priors.maybe_compile``. The model never writes; this is where a human's
decision becomes a write.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import db, priors, tools
from . import add_checkpoint, create_proposal
from . import delegate as delegate_mod
from . import gates as gates_mod
from . import tasks as task_ops
from .projects import current_milestone, person_for_user

log = logging.getLogger(__name__)

DECISIONS = ("accept", "reject", "answer")
DECIDERS = ("human", "voice", "delegate", "prior")
# A person decided (clicked, typed or SAID it): fed to the priors and the reviewer.
PERSON_DECIDERS = ("human", "voice")
REVIEWER_NAME = "reviewer"
HUMAN_KINDS = ("scope", "risk", "question", "blocker", "insight")
_DEST_RE = re.compile(r"^project:([0-9a-f-]{36})$")


class Conflict(ValueError):
    """The proposal is not in a state that allows this (→ HTTP 409)."""


def _ensure_tools() -> None:
    # Importing registers tasks.* / artifacts.save_finding (idempotent).
    from ..tools import tasks as _tasks  # noqa: F401, PLC0415


def lock(conn, proposal_id) -> dict:
    row = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s FOR UPDATE", (proposal_id,))
    if row is None:
        raise LookupError(f"proposal {proposal_id} not found")
    return row


def _call(name: str, payload: dict, conn, session, proposal) -> Any:
    return tools.call(name, payload, conn=conn, session=session, proposal_id=proposal["id"])


def _valid_destination(conn, destination: str | None) -> str | None:
    if destination is None:
        return None
    if destination in ("this_milestone", "later", "not_doing"):
        return destination
    m = _DEST_RE.match(destination)
    if not m:
        raise ValueError(f"unknown destination {destination!r}")
    if not db.query_one(
        conn, "SELECT 1 AS x FROM projects WHERE id = %s AND status = 'active'", (m.group(1),)
    ):
        raise ValueError("destination project not found")
    return destination


def _option_label(row: dict, key: str) -> str | None:
    for o in row.get("options") or []:
        if str(o.get("key")) == str(key):
            return o.get("label")
    return None


def resolve_proposal(
    conn,
    session,
    proposal_id,
    decision: str,
    final_payload: Any = None,
    answer: str | None = None,
    destination: str | None = None,
    note: str | None = None,
    decided_via: str = "human",
) -> dict:
    """Resolve a pending proposal in the caller's transaction. Returns
    ``{"proposal": row, "effects": {"task_ids": [...], ...}}``.

    ``decided_via``: ``human`` (a person), ``voice`` (a person, spoken — the
    same decision, note and all), ``delegate`` (the reviewer, handed
    over by a person) or ``prior`` (the reviewer, handed over by a confirmed
    prior). A reviewer decision never feeds the priors and records no person
    as decider. A person's decision on a review/approve gate is first
    predicted by the reviewer in shadow (``delegate.shadow_predict``) and the
    prediction settled against what the person decided."""
    _ensure_tools()
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}")
    if decided_via not in DECIDERS:
        raise ValueError(f"decided_via must be one of {DECIDERS}")
    human = decided_via in PERSON_DECIDERS
    row = lock(conn, proposal_id)
    if row["status"] != "pending":
        raise Conflict(f"proposal is {row['status']}, not pending")
    kind = row["kind"]
    if decision == "answer" and kind != "question":
        raise ValueError("only questions take decision 'answer'")
    destination = _valid_destination(conn, destination) or row["destination"]

    _check_gate_current(conn, row)

    prediction = None
    if human and row["task_id"] and delegate_mod.gate_stage(row) in delegate_mod.GATE_STAGES:
        prediction = delegate_mod.shadow_predict(conn, session, row)

    accepted = decision in ("accept", "answer")
    if kind == "question" and accepted:
        if not answer and isinstance(final_payload, dict):
            answer = final_payload.get("answer")
        answer = (answer or "").strip() or row["leaning"]
        if not answer:
            raise ValueError("an answer (option key or text) is required")
        if _option_label(row, answer) is None:
            # the person's own words, not one of the options: kept as an option
            # of theirs and answered with it (never swapped for the leaning)
            row, answer = _typed_option(conn, session, row, answer)
    if kind == "scope" and accepted and destination == "not_doing":
        accepted = False  # routing to "not doing" is a rejection with a reason

    if human:
        rec = (
            priors.record_resolution(
                conn,
                proposal=row,
                decision="accept" if accepted else "reject",
                final_payload=final_payload,
                session=session,
                # an answered question that declares what it settles teaches
                answer=answer if kind == "question" and accepted else None,
            )
            or {}
        )
    else:
        # The reviewer's decisions are not a person's signal: nothing is fed.
        from ..priors import diff  # noqa: PLC0415

        edited, delta = diff.compute(row["payload"] or {}, final_payload)
        rec = {"edited": edited, "delta": delta}

    effects = _apply(conn, session, row, accepted, final_payload, answer, destination, note)

    status = ("answered" if kind == "question" else "accepted") if accepted else "rejected"
    if kind == "scope" and destination is None and accepted:
        destination = effects.get("destination")
    updated = db.query_one(
        conn,
        """
        UPDATE proposals SET status = %s, final_payload = %s, edited = %s, delta = %s,
            answer = coalesce(%s, answer), destination = %s, decided_by_user_id = %s,
            decided_at = now(), decision_note = %s, decided_via = %s
        WHERE id = %s RETURNING *
        """,
        (
            status,
            db.Jsonb(final_payload) if final_payload is not None else None,
            rec.get("edited"),
            db.Jsonb(rec.get("delta")) if rec.get("delta") is not None else None,
            answer if kind == "question" else None,
            destination,
            session.user_id if human else None,
            note,
            decided_via,
            row["id"],
        ),
    )
    if prediction is not None:
        delegate_mod.settle_prediction(
            conn, prediction, "accept" if accepted else "reject", note
        )

    summary = _summary(row, accepted, answer, destination, rec.get("edited"))
    if not human:
        summary = ("Reviewer accepted: " if accepted else "Reviewer sent back: ") + row["title"]
    about = None
    if not accepted and (row.get("signature") or "").startswith(("gate:review:", "gate:approve:")):
        from .choose import about_files  # noqa: PLC0415

        # sent back over which files were used, not over the writing
        about = "files" if about_files(note, row.get("payload")) else None
    add_checkpoint(
        conn,
        kind="accepted" if accepted else "rejected",
        summary=summary,
        data={
            "proposal_id": str(row["id"]),
            "proposal_kind": kind,
            "decision": decision,
            "edited": rec.get("edited"),
            "destination": destination,
            "answer": answer if kind == "question" else None,
            "note": note,
            "by": (session.name or None) if human else REVIEWER_NAME,
            "decided_via": decided_via,
            **({"about": about} if about else {}),
        },
        task_id=row["task_id"],
        project_id=row["project_id"] if row["task_id"] is None else None,
        run_id=None,
    )

    if human:
        try:
            with conn.raw.transaction():  # savepoint: a compiler hiccup never undoes a decision
                priors.maybe_compile(conn, session, reason="resolution")
        except Exception:  # noqa: BLE001
            log.exception("priors.maybe_compile failed after resolution %s", row["id"])

    return {"proposal": updated, "effects": effects}


def _typed_option(conn, session, row: dict, text: str) -> tuple[dict, str]:
    """A typed answer becomes the person's own option (its words stand for its
    value where the question settles something); returns (row, its key)."""
    options = list(row["options"] or [])
    used = {str(o.get("key")) for o in options}
    key = next(c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in used)
    opt: dict[str, Any] = {"key": key, "label": text[:200],
                           "added_by": (session.name or session.email or None) if session else None}  # fmt: skip
    if isinstance(row.get("payload"), dict) and row["payload"].get("settles"):
        opt["value"] = text[:200]
    options.append({k: v for k, v in opt.items() if v is not None})
    row = db.query_one(
        conn, "UPDATE proposals SET options = %s WHERE id = %s RETURNING *",
        (db.Jsonb(options), row["id"]),
    )  # fmt: skip
    return row, key


def _summary(row, accepted, answer, destination, edited) -> str:
    t = row["title"]
    if row["kind"] == "question" and accepted:
        label = _option_label(row, answer) or answer
        return f"Answered: {t} → {label}"
    if row["kind"] == "scope" and not accepted and destination == "not_doing":
        return f"Not doing: {t}"
    verb = "Accepted" if accepted else "Rejected"
    if accepted and edited:
        verb = "Accepted with edits"
    return f"{verb}: {t}"


# --- effects per kind ----------------------------------------------------------------


def _apply(conn, session, row, accepted, final_payload, answer, destination, note) -> dict:
    kind = row["kind"]
    sig = row.get("signature") or ""
    payload = final_payload if final_payload is not None else (row["payload"] or {})
    task_id = row["task_id"]

    # Gate proposals (raised by the engine for a task) first.
    if task_id and sig.startswith("gate:"):
        stage = sig.split(":")[1]
        return _apply_gate(conn, session, row, stage, accepted, payload, note)

    if kind == "plan":
        if not accepted:
            return {}
        out = _call(
            "tasks.apply_plan",
            {"project_id": str(row["project_id"]), "plan": payload},
            conn,
            session,
            row,
        )
        return {
            "task_ids": [str(x) for x in out.task_ids],
            "milestone_ids": [str(x) for x in out.milestone_ids],
        }

    if kind == "change":
        if accepted and task_id:
            _call("tasks.complete", {"task_id": str(task_id)}, conn, session, row)
            return {"task_ids": [str(task_id)]}
        return {}

    if kind == "scope":
        if not accepted:
            return {}
        return _apply_scope(conn, session, row, payload, destination)

    if kind == "insight":
        if not accepted:
            return {}
        project_id = row["project_id"]
        m = _DEST_RE.match(destination or "")
        if m:
            project_id = m.group(1)
        out = _call(
            "artifacts.save_finding",
            {
                "project_id": str(project_id) if project_id else None,
                "task_id": str(task_id) if task_id else None,
                "title": row["title"],
                "content": _finding_text(row, payload),
                "meta": {"proposal_id": str(row["id"]), **_jsonable_dict(payload)},
            },
            conn,
            session,
            row,
        )
        return {"artifact_id": str(out.artifact_id)}

    if kind == "risk":
        return {}  # accepted = acknowledged; rejected = dismissed

    if kind == "blocker":
        if not task_id:
            p = payload if isinstance(payload, dict) else {}
            if accepted and p.get("retry") == "plan" and row["project_id"]:
                # The planner could not reach the model before: ask it again
                # (a new plan proposal, or a new blocker if it still fails).
                from ..planner_ai import propose_plan_or_blocker  # noqa: PLC0415

                project = db.query_one(
                    conn, "SELECT * FROM projects WHERE id = %s", (row["project_id"],)
                )
                if project is not None:
                    again = propose_plan_or_blocker(conn, session, project)
                    return {"proposal_ids": [str(again["id"])]}
            return {}
        if accepted:
            add_checkpoint(
                conn, kind="unblocked", summary=f"Unblocked: {row['title']}", task_id=task_id
            )
            ans = {"blocker": row["title"], "note": note} if note else None
            _call(
                "tasks.requeue",
                {"task_id": str(task_id), "answer": ans},
                conn,
                session,
                row,
            )
        else:
            _call("tasks.cancel", {"task_id": str(task_id), "reason": note}, conn, session, row)
        return {"task_ids": [str(task_id)]}

    if kind == "question":
        if not task_id:
            plan_id = (row["payload"] or {}).get("plan_proposal_id")
            if plan_id and accepted and row["project_id"]:
                label = _option_label(row, answer) or answer
                return _answer_shapes_plan(conn, session, row, plan_id, answer, label)
            return {}
        ans = {
            "proposal_id": str(row["id"]),
            "question": row["title"],
            "answer": answer if accepted else None,
            "label": (_option_label(row, answer) or answer) if accepted else None,
            "dismissed": not accepted,
        }
        task = task_ops.require_task(conn, task_id)
        if task["status"] in ("done", "cancelled"):
            return {}
        _call("tasks.requeue", {"task_id": str(task_id), "answer": ans}, conn, session, row)
        return {"task_ids": [str(task_id)]}

    if kind == "skill":
        return _apply_skill(conn, session, row, accepted, destination, note)

    if kind == "fact":
        field_id = (row["payload"] or {}).get("field_id")
        if not field_id:
            raise ValueError("fact proposal has no field_id")
        if accepted:
            args: dict[str, Any] = {"field_id": str(field_id)}
            if (
                isinstance(final_payload, dict)
                and "value" in final_payload
                and (final_payload["value"] != (row["payload"] or {}).get("value"))
            ):
                args["value"] = final_payload["value"]
            _call("priors.confirm", args, conn, session, row)
        else:
            _call("priors.forget", {"field_id": str(field_id)}, conn, session, row)
        return {"field_id": str(field_id)}

    return {}


def _apply_skill(conn, session, row, accepted, destination, note) -> dict:
    """A skill learned from a person's session (``engine.learn``): accepted →
    the agents use it; rejected to "not doing" → dropped; rejected with the
    person's words → sent back, and the next version follows those words."""
    from ..tools import learn as _learn  # noqa: F401, PLC0415 — registers learn.*

    did = (row["payload"] or {}).get("distillation_id")
    if not did:
        raise ValueError("skill proposal has no distillation_id")
    if accepted:
        _call("learn.accept", {"distillation_id": did}, conn, session, row)
    elif destination == "not_doing":
        _call("learn.drop", {"distillation_id": did}, conn, session, row)
    else:
        if not (note or "").strip():
            raise ValueError("say what should change")
        _call("learn.send_back", {"distillation_id": did, "words": note}, conn, session, row)
    return {"distillation_id": str(did)}


def _answer_shapes_plan(conn, session, row, plan_id, answer, label) -> dict:
    """A planner question answered. Plan still pending → re-propose it with
    the answer in context (old plan ``superseded``, a new ``plan`` proposal;
    if the model fails, the old plan stays). Plan already accepted → the
    answer is attached to the open tasks it spawned (``spec.answers``) and
    noted on the project."""
    ans = {"proposal_id": str(row["id"]), "question": row["title"], "answer": answer,
           "label": label}  # fmt: skip
    plan = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s FOR UPDATE", (plan_id,))
    if plan is None or plan["kind"] != "plan":
        return {}
    if plan["status"] == "superseded":  # revised since: follow to the newest plan
        plan = db.query_one(
            conn,
            """
            SELECT * FROM proposals WHERE project_id = %s AND kind = 'plan'
              AND status IN ('pending', 'accepted') ORDER BY created_at DESC LIMIT 1 FOR UPDATE
            """,
            (row["project_id"],),
        )
        if plan is None:
            return {}
    project = db.query_one(conn, "SELECT * FROM projects WHERE id = %s", (row["project_id"],))
    if plan["status"] == "pending":
        from ..planner_ai import agent as planner  # noqa: PLC0415

        earlier = [a for a in ((plan.get("source") or {}).get("answers") or [])
                   if isinstance(a, dict)]  # fmt: skip
        # what the plan was made from (a first project's files) stays in it
        material = (plan.get("source") or {}).get("material") or {}
        try:
            with conn.raw.transaction():
                new = planner.propose_plan(
                    conn, session, project, answers=[*earlier, ans],
                    context=material.get("context") or None, files=material.get("files") or None,
                )  # fmt: skip
        except Exception as e:  # noqa: BLE001 — the old plan stays; the answer is kept
            log.warning("planner could not revise plan %s: %s", plan["id"], e)
            add_checkpoint(conn, kind="note", summary=f"Answer kept, plan not revised: {label}",
                           data={"proposal_id": str(row["id"])}, project_id=project["id"])  # fmt: skip
            return {}
        db.execute(
            conn, "UPDATE proposals SET status = 'superseded' WHERE id = %s", (plan["id"],)
        )
        add_checkpoint(
            conn,
            kind="note",
            summary=f"Plan revised with your answer: {row['title']} → {label}"[:300],
            data={"proposal_id": str(new["id"]), "superseded": str(plan["id"])},
            project_id=project["id"],
        )
        return {"proposal_ids": [str(new["id"])], "superseded": [str(plan["id"])]}
    if plan["status"] == "accepted":
        open_tasks = db.query(
            conn,
            "SELECT id FROM tasks WHERE origin_proposal_id = %s AND status NOT IN ('done', 'cancelled')"
            " ORDER BY seq",
            (plan["id"],),
        )
        for t in open_tasks:
            _call("tasks.add_answer", {"task_id": str(t["id"]), "answer": ans}, conn, session, row)
        add_checkpoint(
            conn,
            kind="note",
            summary=f"Answer added to the accepted plan's tasks: {row['title']} → {label}"[:300],
            data={"proposal_id": str(row["id"]), "tasks": len(open_tasks)},
            project_id=project["id"],
        )
        return {"task_ids": [str(t["id"]) for t in open_tasks]}
    return {}


def _check_gate_current(conn, row: dict) -> None:
    """A gate proposal only decides the gate it was raised for: its task must be
    waiting at that stage and, when it names a run, that run must be the task's
    latest. A leftover from an earlier pass (retried, re-run) → Conflict (409)."""
    sig = row.get("signature") or ""
    if not (row["task_id"] and sig.startswith("gate:")):
        return
    stage = sig.split(":")[1]
    task = task_ops.get_task(conn, row["task_id"], lock=True)
    if task is None or task["status"] != "waiting" or task["stage"] != stage:
        state = f"{task['status']} at {task['stage']}" if task else "gone"
        raise Conflict(f"this {stage} gate is out of date: the task is {state}")
    if row.get("run_id") is not None:
        latest = db.query_one(
            conn,
            "SELECT id FROM runs WHERE task_id = %s ORDER BY attempt DESC LIMIT 1",
            (row["task_id"],),
        )
        if latest is None or latest["id"] != row["run_id"]:
            raise Conflict(f"this {stage} gate is out of date: the task has a newer run")


def _apply_gate(conn, session, row, stage, accepted, payload, note) -> dict:
    task_id = row["task_id"]
    task = task_ops.require_task(conn, task_id)
    tid = str(task_id)
    if task["status"] in ("done", "cancelled"):
        return {}
    if stage == "plan":
        if not accepted:
            _call("tasks.cancel", {"task_id": tid, "reason": note}, conn, session, row)
            return {"task_ids": [tid]}
        patch = {}
        t = payload.get("task") if isinstance(payload, dict) else None
        if isinstance(t, dict) and isinstance(t.get("spec"), dict):
            patch = dict(t["spec"])
        if (task["spec"] or {}).get("sent_back") or patch.get("sent_back"):
            patch["sent_back"] = None  # the person has seen it again
        _call(
            "tasks.requeue",
            {"task_id": tid, "stage": "run", "spec_patch": patch or None, "gate_passed": "plan"},
            conn,
            session,
            row,
        )
        _keep_title_true(conn, session, row, task, patch)
        return {"task_ids": [tid]}
    if stage == "run":
        if not accepted:
            _call("tasks.cancel", {"task_id": tid, "reason": note}, conn, session, row)
            return {"task_ids": [tid]}
        patch = {}
        if isinstance(payload, dict) and isinstance(payload.get("args"), dict):
            patch = {"args": payload["args"]}
        _call(
            "tasks.requeue",
            {"task_id": tid, "stage": "run", "spec_patch": patch or None, "gate_passed": "run"},
            conn,
            session,
            row,
        )
        return {"task_ids": [tid]}
    if stage == "review":
        if not accepted:
            ids = _send_back_work(conn, session, row, task,
                                  _feedback(row, {"review": row["title"], "feedback": note or "rejected"}))  # fmt: skip
            return {"task_ids": ids}
        out: dict[str, Any] = {"task_ids": [tid]}
        if row["kind"] == "insight":
            saved = _call(
                "artifacts.save_finding",
                {
                    "project_id": str(row["project_id"]) if row["project_id"] else None,
                    "task_id": tid,
                    "title": row["title"],
                    "content": _finding_text(row, payload),
                    "meta": {"proposal_id": str(row["id"]), **_jsonable_dict(payload)},
                },
                conn,
                session,
                row,
            )
            out["artifact_id"] = str(saved.artifact_id)
        elif row["kind"] == "change":
            aid = _save_result(conn, session, row, task, payload)
            if aid:
                out["artifact_id"] = aid
        nxt = gates_mod.finish_after_review(conn, task, run_id=row["run_id"], summary=row["title"])
        if nxt["done"]:
            _call("tasks.complete", {"task_id": tid}, conn, session, row)
        else:
            out["proposal_ids"] = [str(nxt["proposal"]["id"])]
        return out
    if stage == "approve":
        if accepted:
            _call("tasks.complete", {"task_id": tid}, conn, session, row)
            return {"task_ids": [tid]}
        ids = _send_back_work(conn, session, row, task,
                              _feedback(row, {"approve": row["title"], "feedback": note or "rejected"}))  # fmt: skip
        return {"task_ids": ids}
    return {}


def _save_result(conn, session, row: dict, task: dict, payload: Any) -> str | None:
    """An accepted result of a task that ran instructions becomes a file in its
    project's results (and so goes back into a linked folder): the work, as
    accepted, through the audited tool. A tool task's output is already a
    file; a result without text saves nothing."""
    if (task.get("spec") or {}).get("tool") or not row.get("run_id"):
        return None
    p = payload if isinstance(payload, dict) else {}
    text = str(p.get("summary") or row.get("body") or "").strip()
    if not text:
        return None
    from ..tools import registry  # noqa: PLC0415

    try:
        registry.get("files.save", conn)
    except registry.ToolNotFound:
        return None
    name = f"{datetime.now(UTC).date().isoformat()} {task['title']}"[:96] + ".md"
    out = tools.call("files.save", {"name": name, "content": text + "\n"}, conn=conn,
                     session=session, proposal_id=row["id"], run_id=row["run_id"],
                     task_id=row["task_id"])  # fmt: skip
    # which decision it came from: a reviewer's accept taken back withdraws it
    db.execute(conn, "UPDATE artifacts SET meta = meta || %s WHERE id = %s",
               (db.Jsonb({"proposal_id": str(row["id"]), "accepted_result": True}),
                out.artifact_id))  # fmt: skip
    return str(out.artifact_id)


def _feedback(row: dict, answer: dict) -> dict:
    """A send-back's words, marked when they are about WHICH of the person's
    files the run used ("wrong week") rather than the writing — told apart by
    what the run recorded it used (the result's ``payload.files`` / ``used``).
    Files the words say were wrong are left out of the next choice."""
    from .choose import about_files, wrong_files  # noqa: PLC0415

    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    note = answer.get("feedback")
    if about_files(note, payload):
        answer["about"] = "files"
        wrong = wrong_files(note, payload)
        if wrong:
            answer["wrong_files"] = wrong
    return answer


def _keep_title_true(conn, session, row, task: dict, patch: dict) -> None:
    """Args changed at the plan gate (a person's edit, or a prior the gate
    proposed): a title that names the old value ("… to 1080p") says the new one."""
    from .retitle import retitle  # noqa: PLC0415

    before = (task["spec"] or {}).get("args")
    after = patch.get("args") if isinstance(patch, dict) else None
    if not isinstance(before, dict) or not isinstance(after, dict):
        return
    title = retitle(task["title"], before, after)[:300]
    if title != task["title"]:
        _call("tasks.update", {"task_id": str(task["id"]), "title": title}, conn, session, row)


def _send_back_work(conn, session, row, task: dict, answer: dict) -> list[str]:
    """Send a result back. The last step of a plan re-runs from the step the
    words are about (``chain.concerns``; the last step when that cannot be
    told): that step gets the words, and every later step that works from
    what came before runs again after it, given the new results. Any other
    task is sent back on its own. Returns the ids of the tasks queued again."""
    from . import chain  # noqa: PLC0415

    plan = chain.plan_of(conn, task)
    if plan is None or not plan.is_last(task):
        _send_back(conn, session, row, task, answer)
        return [str(task["id"])]
    start = chain.concerns(plan, answer.get("feedback"), about_files=answer.get("about") == "files")
    _send_back(conn, session, row, task_ops.require_task(conn, start["id"]), answer)
    queued = [str(start["id"])]
    for s in plan.since(start)[1:]:
        spec = s["spec"] or {}
        # a tool step after it runs on its own args, not on what came before: it stands
        if s["id"] != plan.last["id"] and spec.get("tool"):
            continue
        # it runs again: a gate passed for the last run is asked again for this one
        passed = [g for g in spec.get("gates_passed") or [] if g not in ("plan", "run")]
        _call("tasks.requeue", {"task_id": str(s["id"]), "stage": "run",
                                "spec_patch": {"gates_passed": passed}}, conn, session, row)  # fmt: skip
        queued.append(str(s["id"]))
    return queued


def _send_back(conn, session, row, task: dict, answer: dict) -> None:
    """Send a result back. A task that RUNS INSTRUCTIONS re-runs with the note
    as feedback (the runner reads it). A TOOL task would re-run its identical
    args into the identical result, so it goes back to the PLAN gate instead:
    a person sees its args with the note and fixes them (``sent_back`` makes
    that gate ask even where a prior or the gate policy would skip it)."""
    spec = task["spec"] or {}
    if not spec.get("tool"):
        _call("tasks.requeue", {"task_id": str(task["id"]), "stage": "run", "answer": answer},
              conn, session, row)  # fmt: skip
        return
    passed = [g for g in spec.get("gates_passed") or [] if g not in ("plan", "run")]
    _call(
        "tasks.requeue",
        {"task_id": str(task["id"]), "stage": "plan", "answer": answer,
         "spec_patch": {"gates_passed": passed, "sent_back": True}},
        conn, session, row,
    )  # fmt: skip


def _apply_scope(conn, session, row, payload, destination) -> dict:
    p = payload if isinstance(payload, dict) else {}
    title = p.get("title") or row["title"]
    kind = p.get("kind") if p.get("kind") in ("research", "build", "ops", "chore") else "build"
    project_id = row["project_id"]
    milestone_id = None
    deferred = False
    if destination is None:
        destination = (
            "this_milestone"
            if (project_id and (row["milestone_id"] or current_milestone(conn, project_id)))
            else "later"
        )
    m = _DEST_RE.match(destination)
    if m:
        project_id = m.group(1)
    elif destination == "this_milestone":
        milestone_id = row["milestone_id"]
        if milestone_id is None and project_id:
            cm = current_milestone(conn, project_id)
            milestone_id = cm["id"] if cm else None
        if milestone_id is None:
            deferred = True
            destination = "later"
    elif destination == "later":
        deferred = True
    args = {
        "project_id": str(project_id) if project_id else None,
        "milestone_id": str(milestone_id) if milestone_id else None,
        "title": title,
        "kind": kind,
        "description": p.get("description") or row["body"] or "",
        "spec": p.get("spec") if isinstance(p.get("spec"), dict) else {},
        "deferred": deferred,
    }
    out = _call("tasks.create", args, conn, session, row)
    return {"task_ids": [str(out.task_id)], "destination": destination}


def _finding_text(row, payload) -> str:
    parts = [row["body"] or ""]
    if isinstance(payload, dict):
        for k in ("finding", "summary"):
            if isinstance(payload.get(k), str) and payload[k] not in parts:
                parts.append(payload[k])
        q = payload.get("quote")
        if isinstance(q, dict) and q.get("text"):
            parts.append(f"“{q['text']}” — {q.get('who', '')}".rstrip(" —"))
        elif isinstance(q, str) and q:
            parts.append(f"“{q}”")
    return "\n\n".join(x for x in parts if x).strip() or row["title"]


def _jsonable_dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {"value": v}


# --- route / vote / options / human-raised -----------------------------------------


def route(conn, proposal_id, destination: str) -> dict:
    row = lock(conn, proposal_id)
    if row["status"] != "pending":
        raise Conflict(f"proposal is {row['status']}, not pending")
    destination = _valid_destination(conn, destination)
    return db.query_one(
        conn,
        "UPDATE proposals SET destination = %s WHERE id = %s RETURNING *",
        (destination, proposal_id),
    )


def default_snooze_until(now: datetime | None = None) -> datetime:
    """"Later" with no time = the start of the next working morning (06:00 UTC)."""
    now = now or datetime.now(UTC)
    nxt = (now + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
    return nxt


def snooze(conn, session, proposal_id, until: datetime | None) -> dict:
    """Hide a pending proposal from NEEDS YOU until ``until`` (``None`` brings it
    back now). Not a decision: status stays pending, nothing is fed or applied."""
    row = lock(conn, proposal_id)
    if row["status"] != "pending":
        raise Conflict(f"proposal is {row['status']}, not pending")
    if until is not None:
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        if until <= datetime.now(UTC):
            raise ValueError("later must be in the future")
        if until > datetime.now(UTC) + timedelta(days=60):
            raise ValueError("later is at most 60 days away")
    updated = db.query_one(
        conn, "UPDATE proposals SET snoozed_until = %s WHERE id = %s RETURNING *",
        (until, proposal_id),
    )  # fmt: skip
    add_checkpoint(
        conn,
        kind="snoozed" if until is not None else "note",
        summary=(f"Later: {row['title']}" if until is not None else f"Back: {row['title']}")[:300],
        data={"proposal_id": str(row["id"]), "until": until.isoformat() if until else None,
              "by": session.name or None},  # fmt: skip
        task_id=row["task_id"],
        project_id=row["project_id"] if row["task_id"] is None else None,
        run_id=None,
    )
    return updated


def vote(conn, session, proposal_id, option: str) -> dict:
    row = lock(conn, proposal_id)
    if row["status"] != "pending":
        raise Conflict(f"proposal is {row['status']}, not pending")
    if _option_label(row, option) is None:
        raise ValueError(f"no option {option!r}")
    person = person_for_user(conn, session)
    votes = [v for v in (row["votes"] or []) if v.get("person_id") != str(person["id"])]
    votes.append({"option": option, "person_id": str(person["id"]), "name": person["name"]})
    return db.query_one(
        conn,
        "UPDATE proposals SET votes = %s WHERE id = %s RETURNING *",
        (db.Jsonb(votes), proposal_id),
    )


def add_option(conn, session, proposal_id, label: str, detail: str | None = None) -> dict:
    row = lock(conn, proposal_id)
    if row["status"] != "pending":
        raise Conflict(f"proposal is {row['status']}, not pending")
    label = label.strip()
    if not label:
        raise ValueError("label is required")
    options = list(row["options"] or [])
    used = {str(o.get("key")) for o in options}
    key = next(c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in used)
    opt = {"key": key, "label": label, "added_by": session.name or session.email}
    if detail:
        opt["detail"] = detail
    options.append(opt)
    return db.query_one(
        conn,
        "UPDATE proposals SET options = %s WHERE id = %s RETURNING *",
        (db.Jsonb(options), proposal_id),
    )


def create_human(
    conn,
    session,
    *,
    kind: str,
    title: str,
    body: str = "",
    project_id=None,
    milestone_id=None,
    task_id=None,
    options: list[dict] | None = None,
    leaning: str | None = None,
    destination: str | None = None,
    waiting_on: str | None = None,
    payload: dict | None = None,
) -> dict:
    if kind not in HUMAN_KINDS:
        raise ValueError(f"humans can raise {', '.join(HUMAN_KINDS)} proposals")
    if not title.strip():
        raise ValueError("title is required")
    if task_id is not None:
        task = task_ops.require_task(conn, task_id)
        project_id = project_id or task["project_id"]
        milestone_id = milestone_id or task["milestone_id"]
    if milestone_id is not None and project_id is None:
        m = db.query_one(conn, "SELECT project_id FROM milestones WHERE id = %s", (milestone_id,))
        if m is None:
            raise LookupError("milestone not found")
        project_id = m["project_id"]
    if project_id is not None and not db.query_one(
        conn, "SELECT 1 AS x FROM projects WHERE id = %s", (project_id,)
    ):
        raise LookupError("project not found")
    opts = None
    if options:
        opts = []
        for i, o in enumerate(options):
            key = str(o.get("key") or "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[i])
            opts.append({k: v for k, v in {**o, "key": key}.items() if v is not None})
    p = create_proposal(
        conn,
        kind=kind,
        title=title.strip(),
        body=body or "",
        payload=payload or ({"title": title.strip()} if kind == "scope" else {}),
        project_id=project_id,
        milestone_id=milestone_id,
        task_id=task_id,
        options=opts,
        leaning=leaning,
        waiting_on=waiting_on,
        source_app="human",
        source={"label": session.name or session.email or "You"},
        destination=_valid_destination(conn, destination),
    )
    if kind == "blocker" and task_id is not None:
        task_ops.wait(conn, task_id, waiting_on=waiting_on)
    add_checkpoint(
        conn,
        kind="note",
        summary=f"{session.name or 'Someone'} raised {kind}: {title.strip()}",
        data={"proposal_id": str(p["id"])},
        task_id=task_id,
        project_id=project_id if task_id is None else None,
    )
    return p
