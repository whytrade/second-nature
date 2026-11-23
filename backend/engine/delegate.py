"""The reviewer, engine side: eligibility, evidence, judgement, hand-over,
shadow predictions, prior-driven auto hand-over, reopen.

Division of labour (the reviewer's soundness lives here, in code):

* **Eligibility is code.** Only pending review/approve gates (``change``, or
  ``insight`` raised as a research review) of a task whose tool effect — and
  every tool its runs called — is not send/spend/delete/publish. Never
  questions, blockers, risks, plans, scopes or facts; never an item a person
  already engaged with (edited, voted, added options, reopened).
* **Evidence is code**: run status, journal failures, tool audit rows, files
  on disk (exist, > 0 bytes, size as recorded), re-probed media against the
  requested height/format, research finding + sources.
* **The model writes a free-text review** in the owner's voice
  (``delegate_ai``); SSR maps it to accept/reject/escalate.
* **Code overrides**: a failed hard check never yields accept (→ escalate
  unless the review said reject); accept on incomplete evidence → escalate.
* Decisions go through ``resolve_proposal`` with ``decided_via`` delegate
  (a person handed it over) or prior (a confirmed prior handed it over), a
  ``delegated`` checkpoint with the reason, and never feed the priors.
"""

from __future__ import annotations

import logging
from typing import Any

from .. import db, tools
from ..tools import GATED_EFFECTS
from . import add_checkpoint
from . import tasks as task_ops
from .projects import owner_name

log = logging.getLogger(__name__)

GATE_STAGES = ("review", "approve")
REVIEWER = "reviewer"
REOPEN_HOURS = 24
MAX_ITEMS = 50

_KIND_REASONS = {
    "question": "questions stay with you",
    "blocker": "blockers need a person to act",
    "risk": "risks are for you to weigh",
    "plan": "plans are yours to accept",
    "scope": "scope changes are yours to route",
    "fact": "learned priors are only confirmed by you",
}


def gate_stage(row: dict) -> str | None:
    parts = (row.get("signature") or "").split(":")
    if len(parts) >= 3 and parts[0] == "gate" and parts[1] in ("plan", "run", "review", "approve"):
        return parts[1]
    return None


def _effect(name: str | None, conn=None) -> str | None:
    if not name:
        return None
    try:
        return tools.get(name, conn).effect
    except tools.ToolNotFound:
        return None


def eligibility(conn, row: dict) -> str | None:
    """None when the reviewer may decide ``row``; else the reason it may not."""
    if row["status"] != "pending":
        return f"already {row['status']}"
    if row["kind"] in _KIND_REASONS:
        return _KIND_REASONS[row["kind"]]
    stage = gate_stage(row)
    if row["kind"] not in ("change", "insight") or stage not in GATE_STAGES or not row["task_id"]:
        if stage in ("plan", "run"):
            return f"{stage} gates are yours to pass"
        return "only review and approve gates can be handed over"
    if row.get("reopened_at") is not None:
        return "you took this back from the reviewer"
    if row.get("edited") or row.get("final_payload") is not None:
        return "you already edited this"
    if row.get("votes"):
        return "people already voted on this"
    if any(isinstance(o, dict) and o.get("added_by") for o in row.get("options") or []):
        return "someone added options to this"
    task = task_ops.get_task(conn, row["task_id"])
    if task is None or task["status"] != "waiting" or task["stage"] != stage:
        return "the task has moved on"
    spec = task["spec"] or {}
    if spec.get("agent") or row.get("source_app") == "agent":
        return "an outside agent's work is always yours to review"
    eff = _effect(spec.get("tool"), conn)
    if eff in GATED_EFFECTS:
        return f"{spec.get('tool')} has effect {eff}: always yours"
    risky = db.query_one(
        conn,
        """
        SELECT l.tool FROM tool_call_log l JOIN runs r ON r.id = l.run_id
        WHERE r.task_id = %s AND l.tool = ANY(%s) LIMIT 1
        """,
        (
            task["id"],
            [
                t.name
                for t in [*tools.registry._registry.values(), *tools.tenant_tools(conn)]
                if t.effect in GATED_EFFECTS
            ]
            or [""],
        ),
    )
    if risky:
        return f"a run called {risky['tool']}, which has a risky effect"
    if row.get("run_id") is not None:
        latest = db.query_one(
            conn,
            "SELECT id FROM runs WHERE task_id = %s ORDER BY attempt DESC LIMIT 1",
            (task["id"],),
        )
        if latest is None or latest["id"] != row["run_id"]:
            return "the task has a newer run"
    return None


# --- evidence -----------------------------------------------------------------------------


def _check(checks: list, name: str, ok: bool, detail: str, *, hard: bool = True) -> bool:
    checks.append({"name": name, "ok": bool(ok), "hard": hard, "detail": detail[:300]})
    return bool(ok)


def _verify_file(conn, session, row: dict, art: dict, args: dict, checks: list,
                 observed: dict | None = None) -> bool:  # fmt: skip
    from ..packs.artifacts import PathRejected, store_for  # noqa: PLC0415

    label = art["title"] or str(art["id"])
    store = store_for(conn)
    try:
        st = store.stat(art["path"] or "")
    except PathRejected:
        return _check(checks, "file_exists", False, f"{label}: path outside the workspace")
    if not _check(checks, "file_exists", st is not None, f"{label}: file on disk"):
        return False
    size = st.bytes
    ok = _check(checks, "file_not_empty", size > 0, f"{label}: {size} bytes")
    if art.get("bytes") is not None:
        ok &= _check(checks, "file_size_recorded", size == int(art["bytes"]),
                     f"{label}: {size} bytes on disk, {art['bytes']} recorded")  # fmt: skip
    mime = art.get("mime") or ""
    if ok and mime.startswith("video/"):
        try:
            probe = tools.call("media.probe", {"input": art["path"]}, conn=conn, session=session,
                               proposal_id=row["id"])  # fmt: skip
            got = probe.model_dump()
        except Exception as e:  # noqa: BLE001 — a probe that fails is a failed check
            return _check(checks, "media_probe", False, f"{label}: re-probe failed: {e}"[:300])
        ok &= _check(checks, "media_probe", got["height"] > 0 and got["duration_s"] > 0,
                     f"{label}: {got['width']}x{got['height']}, {got['duration_s']}s")  # fmt: skip
        if observed is not None and not observed:
            observed.update({"width": got["width"], "height": got["height"],
                             "duration_s": got["duration_s"], "bytes": got["bytes"],
                             "format": mime.split("/", 1)[1]})  # fmt: skip
        want_h = args.get("height")
        if isinstance(want_h, int):
            want_h -= want_h % 2
            ok &= _check(checks, "height_matches", got["height"] == want_h,
                         f"{label}: height {got['height']}, requested {want_h}")  # fmt: skip
        want_f = args.get("format")
        if isinstance(want_f, str):
            ok &= _check(checks, "format_matches", mime == f"video/{want_f}"
                         and str(art["path"]).endswith(f".{want_f}"),
                         f"{label}: {mime}, requested {want_f}")  # fmt: skip
    elif ok and mime.startswith("image/"):
        with store.open(art["path"]) as fh:
            head = fh.read(4)
        is_img = head[:3] == b"\xff\xd8\xff" or head == b"\x89PNG"
        ok &= _check(checks, "image_readable", is_img, f"{label}: {mime} header")
    return ok


def evidence(conn, session, row: dict, task: dict) -> tuple[dict, dict[str, str]]:
    """(evidence for the model + code, untrusted text parts)."""
    checks: list[dict] = []
    requested: dict = {}
    observed: dict = {}
    mismatch: list[str] = []
    spec = task["spec"] or {}
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    run = None
    if row.get("run_id"):
        run = db.query_one(conn, "SELECT * FROM runs WHERE id = %s", (row["run_id"],))
    if run is None:
        run = db.query_one(
            conn, "SELECT * FROM runs WHERE task_id = %s ORDER BY attempt DESC LIMIT 1",
            (task["id"],),
        )  # fmt: skip
    facts: list[str] = []
    complete = False
    if run is None:
        _check(checks, "run_finished", False, "no run on record")
    else:
        _check(checks, "run_finished", run["status"] == "succeeded",
               f"run {run['attempt']} {run['status']}" + (f": {run['error']}" if run["error"]
                                                          else ""))  # fmt: skip
        bad = db.query(
            conn,
            "SELECT kind, summary FROM checkpoints WHERE run_id = %s AND kind IN ('failed', 'blocked')",
            (run["id"],),
        )
        _check(checks, "journal_clean", not bad,
               "no failed/blocked lines" if not bad else bad[0]["summary"])  # fmt: skip
    tool = spec.get("tool")
    untrusted = {"task": f"{task['title']}\n{task.get('description') or ''}".strip()}
    if tool and run is not None:
        logs = db.query(
            conn,
            "SELECT status, output FROM tool_call_log WHERE run_id = %s AND tool = %s "
            "ORDER BY created_at DESC",
            (run["id"], tool),
        )
        ran = bool(logs) and logs[0]["status"] == "ok"
        _check(
            checks, "tool_ok", ran, f"{tool}: " + (logs[0]["status"] if logs else "no audit row")
        )
        arts = db.query(
            conn,
            "SELECT * FROM artifacts WHERE run_id = %s AND kind = 'file' ORDER BY created_at",
            (run["id"],),
        )
        args = spec.get("args") if isinstance(spec.get("args"), dict) else {}
        try:  # what was REQUESTED, defaults included (an omitted format is mp4)
            args = tools.get(tool, conn).input_model.model_validate(args).model_dump(mode="json")
        except Exception:  # noqa: BLE001 — compare against what we have
            pass
        observed: dict = {}
        verified = [_verify_file(conn, session, row, a, args, checks, observed) for a in arts]
        requested, mismatch = args, _prior_checks(conn, task, tool, args, checks)
        out = logs[0]["output"] if logs and isinstance(logs[0]["output"], dict) else {}
        if out:
            from ..worker import _facts  # noqa: PLC0415 — the one "checkable line" formatter

            line = _facts(out)
            if line:
                facts.append(line)
        complete = ran and (all(verified) if arts else bool(out))
    elif task["kind"] == "research" or row["kind"] == "insight":
        finding = str(payload.get("finding") or row.get("body") or "").strip()
        sources = [s for s in payload.get("sources") or [] if isinstance(s, dict)]
        good = [s for s in sources if 200 <= int(s.get("status") or 0) < 400]
        f_ok = _check(checks, "finding_present", bool(finding), f"{len(finding)} chars of finding")
        s_ok = _check(checks, "sources_present", bool(good),
                      f"{len(good)} of {len(sources)} sources fetched")  # fmt: skip
        complete = f_ok and s_ok
        facts.append(f"{len(good)} sources")
        observed = {"sources": len(good)}
        untrusted["finding"] = finding
        untrusted["sources"] = "\n".join(
            f"{s.get('url')} — {s.get('title') or ''}" for s in sources[:5]
        )
    else:
        summary = str(payload.get("summary") or row.get("body") or "").strip()
        _check(checks, "summary_present", bool(summary), f"{len(summary)} chars", hard=False)
        untrusted["result"] = summary
        complete = False  # nothing the system can check about free text
    unverified = _rule_checks(conn, task, tool, {**requested, **observed}, facts, checks)
    ev = {
        "stage": gate_stage(row),
        "task_kind": task["kind"],
        "project": task.get("project_name"),
        "tool": tool,
        "checks": checks,
        "complete": complete,
        "hard_failed": [c["name"] for c in checks if c["hard"] and not c["ok"]],
        "facts": ", ".join(facts),
        # code-known values the checks compare against (the model sees them too)
        "requested": requested,
        "observed": observed,
        "prior_mismatch": mismatch,
        "unverified_rules": unverified,
    }
    return ev, untrusted


def _prior_checks(conn, task: dict, tool: str, args: dict, checks: list) -> list[str]:
    """Requested tool args against CONFIRMED hard priors for this scope. A
    mismatch (a person chose otherwise at the plan gate, or the prior changed
    after) is a soft check: the reviewer will not accept it on its own."""
    from .. import priors  # noqa: PLC0415
    from ..priors.diff import same  # noqa: PLC0415
    from .gates import scopes_for  # noqa: PLC0415

    if "." not in tool:
        return []
    facet, name = tool.split(".", 1)
    out = []
    for arg, value in sorted(args.items()):
        r = priors.resolve_confirmed(conn, facet, f"{name}.{arg}", scopes_for(task))
        if r is None or r.mode != "hard" or r.value is None or same(r.value, value):
            continue
        detail = f"{arg} {value} requested; you confirmed {arg} {r.value}"
        _check(checks, "matches_prior", False, detail, hard=False)
        out.append(detail)
    return out


def _rule_checks(conn, task: dict, tool, values: dict, facts: list, checks: list) -> list[str]:
    """Written rules (code). A rule applies when its ``applies_to`` names this
    task's kind or tool, or (empty ``applies_to``) its words meet the task's.
    ``require``: violated → failed hard check; not readable or no value in the
    evidence → "cannot show compliance" (returned: the reviewer escalates).
    ``advise``: only a violation is recorded, as a soft check."""
    from .. import policy  # noqa: PLC0415
    from ..policy import constraints as cons  # noqa: PLC0415

    item = " ".join([task["title"] or "", task.get("description") or "", tool or "",
                     task["kind"], *facts])  # fmt: skip
    unverified = []
    for r in policy.applicable(conn, task["project_id"], kind=task["kind"], tool=tool):
        if not r["applies_to"] and not cons.subject_present(r["text"], item):
            continue
        results = cons.check(cons.parse(r["text"]), values)
        bad = [c.text() for c, ok in results if ok is False]
        unknown = not results or any(ok is None for _, ok in results)
        label = f"rule “{r['text'][:120]}”"
        if r["enforce"] == "require":
            if bad:
                _check(checks, "policy_rule", False, f"{label}: {'; '.join(bad)} not met")
            elif unknown:
                _check(checks, "policy_rule", False,
                       f"{label}: the evidence cannot show it holds", hard=False)  # fmt: skip
                unverified.append(r["text"])
            else:
                _check(checks, "policy_rule", True, f"{label}: holds")
        elif bad:
            _check(checks, "policy_rule", False, f"{label}: {'; '.join(bad)} not met",
                   hard=False)  # fmt: skip
    return unverified


# --- judgement -------------------------------------------------------------------------


def judge(conn, session, row: dict, task: dict, *, timeout: float | None = None) -> dict:
    """Evidence → free-text review → SSR → code overrides. Returns
    ``{decision, reason, text, pmf, margin, model_decision, evidence}``."""
    from ..delegate_ai import agent  # noqa: PLC0415

    ev, untrusted = evidence(conn, session, row, task)
    r = agent.review(conn, evidence=ev, untrusted=untrusted, kind=task["kind"],
                     project_id=task["project_id"], timeout=timeout,
                     tool=(task["spec"] or {}).get("tool"))  # fmt: skip
    decision, reason = r["decision"], r["text"]
    if ev["hard_failed"] and decision == "accept":
        decision = "escalate"
        reason = f"A check failed ({', '.join(ev['hard_failed'])}): {r['text']}"
    elif decision == "accept" and not ev["complete"]:
        decision = "escalate"
        reason = f"Not enough to check: {r['text']}"
    elif decision == "accept" and ev.get("unverified_rules"):
        # a `require` rule can only make it ask more, never less
        decision = "escalate"
        reason = (f"Your rule “{ev['unverified_rules'][0][:120]}” cannot be shown to hold "
                  f"from the evidence: {r['text']}")  # fmt: skip
    elif decision == "accept" and ev.get("prior_mismatch"):
        decision = "escalate"
        reason = f"Differs from what you confirmed ({ev['prior_mismatch'][0]}): {r['text']}"
    elif decision == "escalate" and r["margin"] is not None and r["text"]:
        reason = r["text"]
    return {
        "decision": decision,
        "reason": (reason or "")[:1000],
        "text": r["text"],
        "pmf": r["pmf"],
        "margin": r["margin"],
        "model_decision": r["decision"],
        "evidence": ev,
    }


def _record(conn, row: dict, task: dict, verdict: dict, mode: str) -> dict:
    return db.query_one(
        conn,
        """
        INSERT INTO reviewer_predictions
            (tenant_id, proposal_id, project_id, task_id, kind, stage, mode, predicted, pmf,
             review_text, reason, evidence)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (
            conn.tenant_id, row["id"], task["project_id"], task["id"], task["kind"],
            gate_stage(row), mode, verdict["decision"], db.Jsonb(verdict["pmf"]),
            verdict["text"], verdict["reason"], db.Jsonb(verdict["evidence"]),
        ),
    )  # fmt: skip


# --- shadow: predict before a person decides ---------------------------------------------


def shadow_predict(conn, session, row: dict) -> Any:
    """Called by ``resolve_proposal`` BEFORE a person's decision is applied.
    Returns the prediction id to settle afterwards, or None. Never raises and
    never blocks the person: savepoint, bounded model time, errors skipped."""
    from ..delegate_ai import config  # noqa: PLC0415

    cfg = config.get()
    try:
        existing = db.query_one(
            conn,
            "SELECT id FROM reviewer_predictions WHERE proposal_id = %s AND actual IS NULL"
            " ORDER BY created_at DESC LIMIT 1",
            (row["id"],),
        )
        if existing is not None:
            return existing["id"]  # the reviewer already called it (an escalation)
        if not cfg.shadow or eligibility(conn, row) is not None:
            return None
        with conn.raw.transaction():
            task = task_ops.require_task(conn, row["task_id"])
            verdict = judge(conn, session, row, task, timeout=cfg.shadow_timeout)
            return _record(conn, row, task, verdict, "shadow")["id"]
    except Exception:  # noqa: BLE001 — a prediction must never cost the person their decision
        log.info("reviewer: shadow prediction skipped for %s", row["id"], exc_info=True)
        return None


def settle_prediction(conn, prediction_id, actual: str, note: str | None) -> None:
    db.execute(
        conn,
        """
        UPDATE reviewer_predictions SET actual = %s, agreed = (predicted = %s),
            actual_note = %s, decided_at = now()
        WHERE id = %s
        """,
        (actual, actual, note, prediction_id),
    )


# --- hand-over -------------------------------------------------------------------------


def _prior_label(conn, field_id) -> str:
    row = db.query_one(conn, "SELECT label FROM facet_fields WHERE id = %s", (field_id,))
    return (row or {}).get("label") or "confirmed prior"


def _confirmed_prior(conn, task: dict):
    from .. import priors  # noqa: PLC0415
    from ..delegate_ai.stats import field_for  # noqa: PLC0415

    r = priors.resolve_confirmed(
        conn, "gates", field_for(task["kind"]), [("party", f"project:{task['project_id']}")]
    )
    if r is not None and r.trust == "confirmed" and r.value is True:
        return r
    return None


def preview(conn) -> dict:
    from ..delegate_ai.stats import reviewer_summary  # noqa: PLC0415

    rows = db.query(
        conn,
        """
        SELECT pr.*, t.kind AS task_kind, p.name AS project_name
        FROM proposals pr
        LEFT JOIN tasks t ON t.id = pr.task_id
        LEFT JOIN projects p ON p.id = pr.project_id
        WHERE pr.status = 'pending' ORDER BY pr.created_at
        """,
    )
    summary = reviewer_summary(conn)
    scopes = {(s["kind"], (s["project"] or {}).get("id") or ""): s for s in summary["scopes"]}
    eligible, ineligible = [], []
    for r in rows:
        why = eligibility(conn, r)
        if why is None:
            s = scopes.get((r["task_kind"], str(r["project_id"] or "")), {})
            eligible.append({
                "proposal_id": str(r["id"]),
                "title": r["title"],
                "kind": r["kind"],
                "task_kind": r["task_kind"],
                "project": ({"id": str(r["project_id"]), "name": r["project_name"]}
                            if r["project_id"] else None),
                "trust": s.get("state", "shadow"),
                "agreement": s.get("agreement"),
                "samples": s.get("samples", 0),
            })  # fmt: skip
        else:
            ineligible.append({"proposal_id": str(r["id"]), "title": r["title"],
                               "kind": r["kind"], "reason": why})  # fmt: skip
    return {
        "eligible": eligible,
        "ineligible_count": len(ineligible),
        "ineligible": ineligible,
        "reviewer": {
            "agreement": summary["agreement"],
            "samples": summary["samples"],
            "trust": summary["trust"],
        },  # fmt: skip
    }


def hand_over(conn, session, proposal_ids: list | None, *, via: str = "delegate") -> dict:
    """Let the reviewer decide ``proposal_ids`` (None = every eligible one).
    ``via`` is ``delegate`` (a person handed them over — this call IS that
    act) or ``prior`` (a confirmed prior did; the worker's path)."""
    from .proposals import lock, resolve_proposal  # noqa: PLC0415

    if via not in ("delegate", "prior"):
        raise ValueError("via must be delegate or prior")
    if proposal_ids is None:
        proposal_ids = [r["proposal_id"] for r in preview(conn)["eligible"]]
    resolved: list[dict] = []
    left: list[dict] = []
    seen: set[str] = set()
    for pid in [str(p) for p in proposal_ids][:MAX_ITEMS]:
        if pid in seen:
            continue
        seen.add(pid)
        try:
            with conn.raw.transaction():
                row = lock(conn, pid)
                why = eligibility(conn, row)
                if why is not None:
                    left.append({"proposal_id": pid, "reason": why})
                    continue
                task = task_ops.require_task(conn, row["task_id"])
                prior = _confirmed_prior(conn, task) if via == "prior" else None
                if via == "prior" and prior is None:
                    left.append({"proposal_id": pid, "reason": "no confirmed prior covers this"})
                    continue
                verdict = judge(conn, session, row, task)
                if (
                    via == "prior"
                    and verdict["decision"] == "reject"
                    and _sent_back_before(conn, task["id"])
                ):
                    # never a reject → re-run → reject loop without a person
                    verdict["decision"] = "escalate"
                    verdict["reason"] = (
                        f"Sent back once already; yours to judge: {verdict['reason']}"
                    )
                _record(conn, row, task, verdict, "delegated")
                receipt = {
                    "proposal_id": pid,
                    "decision": verdict["decision"],
                    "reason": verdict["reason"],
                    "pmf": verdict["pmf"],
                    "via": via,
                    "handed_over_by": (session.name or session.email or None)
                    if via == "delegate" else None,
                    "prior": ({"field_id": str(prior.field_id),
                               "label": _prior_label(conn, prior.field_id)} if prior else None),
                    "checks": verdict["evidence"]["checks"],
                }  # fmt: skip
                if verdict["decision"] in ("accept", "reject"):
                    out = resolve_proposal(conn, session, pid, verdict["decision"],
                                           note=verdict["reason"], decided_via=via)  # fmt: skip
                    verb = "accepted" if verdict["decision"] == "accept" else "sent back"
                    who = f" (by {receipt['prior']['label']})" if prior else ""
                    add_checkpoint(conn, kind="delegated",
                                   summary=f"Reviewer {verb}{who}: {row['title']}"[:300],
                                   data=receipt, task_id=row["task_id"])  # fmt: skip
                    resolved.append({"proposal_id": pid, "decision": verdict["decision"],
                                     "reason": verdict["reason"]})  # fmt: skip
                    for nxt in out["effects"].get("proposal_ids") or []:
                        maybe_auto(conn, session, nxt)
                else:
                    db.execute(
                        conn,
                        "UPDATE proposals SET delegate_note = %s WHERE id = %s",
                        (
                            db.Jsonb(
                                {
                                    "decision": "escalate",
                                    "reason": verdict["reason"],
                                    "pmf": verdict["pmf"],
                                    "via": via,
                                }
                            ),
                            pid,
                        ),  # fmt: skip
                    )
                    add_checkpoint(conn, kind="delegated",
                                   summary=f"Reviewer left it with {owner_name(conn)}: "
                                           f"{row['title']}"[:300],
                                   data=receipt, task_id=row["task_id"])  # fmt: skip
                    left.append({"proposal_id": pid, "reason": verdict["reason"]})
        except LookupError:
            left.append({"proposal_id": pid, "reason": "not found"})
        except Exception as e:  # noqa: BLE001 — one item never sinks the hand-over
            log.warning("reviewer could not decide %s: %s", pid, e)
            left.append({"proposal_id": pid, "reason": f"the reviewer could not decide: {e}"[:300]})
    return {"resolved": resolved, "left": left}


def _sent_back_before(conn, task_id) -> bool:
    return (
        db.query_one(
            conn,
            "SELECT 1 AS x FROM checkpoints WHERE task_id = %s AND kind = 'delegated'"
            " AND data ->> 'decision' = 'reject' LIMIT 1",
            (task_id,),
        )
        is not None
    )


def maybe_auto(conn, session, proposal_id) -> dict | None:
    """A review/approve gate was just parked: if a CONFIRMED prior (and no
    recent false accept) covers its scope, hand it to the reviewer, with
    receipts. A derived or contested prior never hands anything over."""
    from ..delegate_ai.stats import scope_state  # noqa: PLC0415
    from ..session import Session  # noqa: PLC0415

    row = db.query_one(conn, "SELECT * FROM proposals WHERE id = %s", (proposal_id,))
    if row is None or gate_stage(row) not in GATE_STAGES or not row["task_id"]:
        return None
    task = task_ops.get_task(conn, row["task_id"])
    if task is None or _confirmed_prior(conn, task) is None:
        return None
    if scope_state(conn, task["kind"], task["project_id"])["state"] != "confirmed":
        return None  # a recent false accept demoted this scope: back to shadow
    try:
        with conn.raw.transaction():
            return tools.call(
                "delegate.hand_over", {"proposal_ids": [str(proposal_id)], "via": "prior"},
                conn=conn, session=Session.system(conn.tenant_id), proposal_id=proposal_id,
            ).model_dump(mode="json")  # fmt: skip
    except Exception:  # noqa: BLE001 — the gate simply stays with the person
        log.exception("reviewer auto hand-over failed for %s", proposal_id)
        return None


def scope_state_for(conn, kind: str, project_id) -> str:
    from ..delegate_ai.stats import scope_state  # noqa: PLC0415

    return scope_state(conn, kind, project_id)["state"]


# --- reopen -----------------------------------------------------------------------------


def reopen(conn, session, proposal_id) -> dict:
    """A person takes back a reviewer decision within ``REOPEN_HOURS`` when its
    effect is reversible: the task goes back to waiting at the gate with the
    proposal pending again. Counts as a miss on the reviewer's record."""
    from .proposals import Conflict, lock  # noqa: PLC0415

    row = lock(conn, proposal_id)
    if row.get("decided_via") not in ("delegate", "prior"):
        raise Conflict("only a reviewer decision can be reopened")
    if row["status"] not in ("accepted", "rejected"):
        raise Conflict(f"proposal is {row['status']}")
    age = db.query_one(
        conn, "SELECT now() - %s < make_interval(hours => %s) AS fresh",
        (row["decided_at"], REOPEN_HOURS),
    )  # fmt: skip
    if not (age and age["fresh"]):
        raise Conflict(f"reviewer decisions can be reopened for {REOPEN_HOURS} hours")
    stage = gate_stage(row)
    task = task_ops.require_task(conn, row["task_id"], lock=True)
    latest = db.query_one(
        conn, "SELECT id, status FROM runs WHERE task_id = %s ORDER BY attempt DESC LIMIT 1",
        (task["id"],),
    )  # fmt: skip
    if row["run_id"] is not None and (latest is None or latest["id"] != row["run_id"]):
        raise Conflict("the task has run again since; decide the new result instead")
    later = db.query(
        conn,
        "SELECT id, signature, status FROM proposals WHERE task_id = %s AND id <> %s"
        " AND created_at > %s",
        (task["id"], row["id"], row["decided_at"]),
    )
    if row["status"] == "accepted":
        ok = task["status"] == "done" or (
            task["status"] == "waiting" and task["stage"] == "approve"
            and all(p["status"] == "pending" and gate_stage(p) == "approve" for p in later)
        )  # fmt: skip
    else:
        ok = task["status"] == "queued" and not later
    if not ok:
        raise Conflict(f"the task has moved on ({task['status']} at {task['stage']})")

    task_ops.supersede_pending(conn, task["id"])
    spec = dict(task["spec"] or {})
    if row["status"] == "rejected":
        answers = list(spec.get("answers") or [])
        for i in range(len(answers) - 1, -1, -1):
            a = answers[i]
            if isinstance(a, dict) and (a.get("review") == row["title"]
                                        or a.get("approve") == row["title"]):  # fmt: skip
                answers.pop(i)
                break
        spec["answers"] = answers
    db.execute(
        conn,
        """
        UPDATE tasks SET status = 'waiting', stage = %s, done_at = NULL, waiting_on = %s,
            spec = %s WHERE id = %s
        """,
        (stage, owner_name(conn), db.Jsonb(spec), task["id"]),
    )
    from .projects import refresh_milestone_status  # noqa: PLC0415

    refresh_milestone_status(conn, task["milestone_id"])
    withdrawn = db.execute(
        conn,
        """
        UPDATE artifacts SET meta = meta || jsonb_build_object('withdrawn', %s::text)
        WHERE (kind = 'finding' OR (kind = 'file' AND coalesce((meta ->> 'accepted_result')::boolean, false)))
          AND meta ->> 'proposal_id' = %s
        """,
        (f"reopened {row['id']}", str(row["id"])),
    )
    db.execute(
        conn,
        """
        UPDATE proposals SET status = 'pending', final_payload = NULL, edited = NULL, delta = NULL,
            decided_by_user_id = NULL, decided_at = NULL, decision_note = NULL,
            decided_via = NULL, reopened_at = now(),
            delegate_note = coalesce(delegate_note, '{}'::jsonb)
                || jsonb_build_object('reopened_by', %s::text, 'was', %s::text)
        WHERE id = %s
        """,
        (session.name or session.email or "someone", row["status"], row["id"]),
    )
    db.execute(
        conn,
        """
        UPDATE reviewer_predictions SET actual = 'reopened', agreed = false, decided_at = now(),
            actual_note = 'reopened by a person'
        WHERE proposal_id = %s AND mode = 'delegated' AND actual IS NULL
        """,
        (row["id"],),
    )
    from .. import priors  # noqa: PLC0415

    try:
        with conn.raw.transaction():  # a false accept demotes the scope right away
            priors.maybe_compile(conn, session, reason="reviewer")
    except Exception:  # noqa: BLE001
        log.exception("priors compile after reopen failed")
    add_checkpoint(
        conn,
        kind="reopened",
        summary=f"{session.name or 'Someone'} reopened the reviewer's decision: {row['title']}"[
            :300
        ],
        data={"proposal_id": str(row["id"]), "was": row["status"], "withdrawn": withdrawn},
        task_id=task["id"],
    )
    return {"task_ids": [str(task["id"])], "withdrawn_findings": withdrawn}
