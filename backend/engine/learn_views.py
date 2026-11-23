"""What the screen shows of learned skills (``engine.learn``): read only.

* ``overview`` — the ones being learned or waiting for the person, the ones
  in use (as readable cards: what each is for, done means, the steps, the
  don'ts, the session it came from, the tasks it was used on), and the
  dropped ones that can be put back.
* ``detail``  — one, in full: the session's request and result beside each
  try, the criteria with each try's pass or miss, where each try first went a
  different way, every version and what changed, and the track of what
  happened, in words.
* ``suggestions`` — a few sessions worth learning from: finished, with a
  substantial result, not in a project left out, not learned from before.
  Only shown; nothing starts unasked.

``doing`` says honestly what is happening now: a step running, or one
waiting its turn for the worker.
"""

from __future__ import annotations

from typing import Any

from .. import db
from . import learn
from .views import iso

SUGGEST = 3
LOOK_AT = 80


def _source(d: dict[str, Any]) -> dict[str, Any]:
    s = d.get("source") or {}
    return {"session_id": str(d["session_id"]) if d.get("session_id") else None, "title": s.get("title") or "",
            "machine": s.get("machine") or "", "project": s.get("project") or "",
            "started_at": s.get("started_at")}  # fmt: skip


def doing(conn, d: dict[str, Any]) -> str:
    """What is happening to it now, in plain words."""
    st = d["status"]
    if st == "waiting":
        return "Ready for you"
    if st == "cannot":
        return "Not tried"  # why: its reason, where a try would be
    if st == "stopped":
        return d["reason"] or "Stopped"
    if st == "accepted":
        return "In use"
    if st == "dropped":
        return "Dropped"
    want = d["wants"]
    if not d["claimed_by"]:
        return "Waiting its turn"
    if want == "write":
        return "Writing what done means"
    cur = learn.current(conn, d["id"])
    n = len(learn.trials(conn, cur["id"])) if cur else 0
    if want == "try":
        return f"Trying again: {n + 1} of {learn.TRIES}"
    if want == "judge":
        left = [t for t in learn.trials(conn, cur["id"])] if cur else []
        k = next((t["k"] for t in left if t["verdict"] is None), n)
        return f"Comparing try {k} with yours"
    if want == "revise":
        return "Changing the steps to what you said" if d.get("instruction") else "Changing the steps"
    return "Working"


def _verdicts(conn, vid) -> list[str | None]:
    return [t["verdict"] for t in learn.trials(conn, vid)] if vid else []


def _uses(conn, ids: list) -> dict[str, list[dict[str, Any]]]:
    if not ids:
        return {}
    rows = db.query(
        conn,
        """
        SELECT l.distillation_id, l.created_at, t.id AS task_id, t.title, p.key || '-' || t.seq AS ref
        FROM distill_ledger l JOIN tasks t ON t.id = l.task_id JOIN projects p ON p.id = t.project_id
        WHERE l.kind = 'used' AND l.distillation_id = ANY(%s::uuid[])
        ORDER BY l.created_at DESC
        """,
        ([str(i) for i in ids],),
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        seen = out.setdefault(str(r["distillation_id"]), [])
        if all(x["task_id"] != str(r["task_id"]) for x in seen) and len(seen) < 12:
            seen.append({"task_id": str(r["task_id"]), "ref": r["ref"], "title": r["title"], "at": iso(r["created_at"])})
    return out


def _card(conn, d: dict[str, Any], uses: dict[str, list]) -> dict[str, Any]:
    v = learn.version(conn, d["accepted_version_id"] or d["shown_version_id"])
    body = (v or {}).get("body") or {}
    return {
        "id": str(d["id"]), "name": d["name"], "use_when": body.get("use_when") or d["use_when"],
        "goal": body.get("goal") or "", "done": body.get("done") or [], "steps": body.get("steps") or [],
        "decisions": body.get("decisions") or [], "dont": body.get("dont") or [],
        "text": (v or {}).get("text") or "", "version": (v or {}).get("n"), "made_by": (v or {}).get("made_by"),
        "tried": all(x == "match" for x in _verdicts(conn, (v or {}).get("id"))) and bool(_verdicts(conn, (v or {}).get("id"))),
        "source": _source(d), "used": uses.get(str(d["id"]), []), "accepted_at": iso(d["accepted_at"]),
    }  # fmt: skip


def _item(conn, d: dict[str, Any]) -> dict[str, Any]:
    shown = learn.version(conn, d["shown_version_id"])
    cur = learn.current(conn, d["id"])
    return {
        "id": str(d["id"]), "name": d["name"], "status": d["status"], "kind": d["kind"], "doing": doing(conn, d),
        "working": d["status"] == "working", "version": (shown or {}).get("n"), "current": (cur or {}).get("n"),
        "tries": _verdicts(conn, (shown or {}).get("id")), "line": _line(conn, d), "source": _source(d),
        "updated_at": iso(d["updated_at"]),
    }  # fmt: skip


def _line(conn, d: dict[str, Any]) -> str:
    p = learn.pending_proposal(conn, d)
    return (p or {}).get("body") or ""


def overview(conn) -> dict[str, Any]:
    rows = db.query(conn, "SELECT * FROM distillations ORDER BY updated_at DESC LIMIT 200")
    live = [d for d in rows if d["status"] not in ("accepted", "dropped")]
    order = {"waiting": 0, "cannot": 1, "stopped": 2, "working": 3}
    live.sort(key=lambda d: (order.get(d["status"], 9), d["updated_at"]), reverse=False)
    accepted = [d for d in rows if d["status"] == "accepted"]
    accepted.sort(key=lambda d: d["accepted_at"] or d["updated_at"], reverse=True)
    uses = _uses(conn, [d["id"] for d in accepted])
    dropped = [d for d in rows if d["status"] == "dropped"][:20]
    return {
        "items": [_item(conn, d) for d in live],
        "skills": [_card(conn, d, uses) for d in accepted],
        "dropped": [{"id": str(d["id"]), "name": d["name"], "updated_at": iso(d["updated_at"])} for d in dropped],
        "working": any(d["status"] == "working" for d in live),
    }


def _trial(t: dict[str, Any]) -> dict[str, Any]:
    trace = t["trace"] or {}
    return {"id": str(t["id"]), "k": t["k"], "output": t["output"], "verdict": t["verdict"],
            "checks": t["checks"] or [], "divergence": t["divergence"], "note": t["note"],
            "asked": trace.get("asked"), "used": trace.get("used"), "problems": trace.get("problems"),
            "applies": trace.get("applies"), "checked": trace.get("checked")}  # fmt: skip


def detail(conn, did) -> dict[str, Any] | None:
    d = learn.get(conn, did)
    if d is None:
        return None
    versions = db.query(conn, "SELECT * FROM distill_versions WHERE distillation_id = %s ORDER BY n", (did,))
    tries = {str(v["id"]): [_trial(t) for t in learn.trials(conn, v["id"])] for v in versions}
    track = db.query(
        conn,
        "SELECT kind, summary, version_id, created_at FROM distill_ledger WHERE distillation_id = %s"
        " AND kind <> 'used' ORDER BY created_at, id",
        (did,),
    )
    p = learn.pending_proposal(conn, d)
    st = d["status"]
    cur = versions[-1] if versions else None
    return {
        "id": str(d["id"]), "name": d["name"], "use_when": d["use_when"], "status": st, "kind": d["kind"],
        "reason": d["reason"], "doing": doing(conn, d), "working": st == "working", "round": d["round"],
        "source": _source(d), "opener": d["opener"], "result": d["reference"], "criteria": d["criteria"] or [],
        "versions": [{"id": str(v["id"]), "n": v["n"], "made_by": v["made_by"], "change": v["change"],
                      "instruction": v["instruction"], "worse": v["worse"], "text": v["text"],
                      "basis_id": str(v["basis_id"]) if v["basis_id"] else None, "created_at": iso(v["created_at"])}
                     for v in versions],
        "tries": tries,
        "shown_version_id": str(d["shown_version_id"]) if d["shown_version_id"] else None,
        "accepted_version_id": str(d["accepted_version_id"]) if d["accepted_version_id"] else None,
        "current_version_id": str(cur["id"]) if cur else None,
        "track": [{"kind": r["kind"], "summary": r["summary"], "at": iso(r["created_at"]),
                   "version_id": str(r["version_id"]) if r["version_id"] else None} for r in track],
        "used": _uses(conn, [d["id"]]).get(str(d["id"]), []),
        "proposal_id": str(p["id"]) if p else None,
        "line": (p or {}).get("body") or "",
        "can": {
            "decide": p is not None and st in ("waiting", "cannot"),
            "unaccept": st == "accepted", "restore": st == "dropped", "resume": st == "stopped",
            "drop": st not in ("dropped",), "edit": st not in ("dropped",),
        },
    }  # fmt: skip


def by_session(conn, session_id) -> dict[str, Any]:
    d = db.query_one(
        conn, "SELECT * FROM distillations WHERE session_id = %s ORDER BY (status = 'dropped'), updated_at DESC LIMIT 1",
        (session_id,),
    )  # fmt: skip
    if d is None:
        return {"id": None, "status": None}
    return {"id": str(d["id"]), "status": d["status"], "doing": doing(conn, d)}


def _left_out(conn) -> set[tuple[str, str]]:
    from .. import onboarding  # noqa: PLC0415

    try:
        with conn.raw.transaction():
            return {(c["key"], p["key"]) for c in onboarding.sessions_by_computer(conn) for p in c.get("projects") or []
                    if p.get("off") and p.get("key")}  # fmt: skip
    except Exception:  # noqa: BLE001 — a summary hiccup: suggest from what is kept
        return set()


def suggestions(conn) -> list[dict[str, Any]]:
    """A few sessions worth learning from (newest first)."""
    off = _left_out(conn)
    rows = db.query(
        conn,
        """
        SELECT s.id, s.title, s.opener, s.machine, s.machine_key, s.project, s.project_key, s.started_at,
               s.created_at, s.turns, s.cut
        FROM agent_sessions s
        WHERE NOT s.cut AND s.turn_count >= 2
          AND NOT EXISTS (SELECT 1 FROM distillations d WHERE d.session_id = s.id)
        ORDER BY coalesce(s.started_at, s.created_at) DESC LIMIT %s
        """,
        (LOOK_AT,),
    )
    out = []
    for r in rows:
        if (r["machine_key"], r["project_key"]) in off or not learn.worth(r):
            continue
        said = learn.read_session(r["turns"] or [])
        out.append({"session_id": str(r["id"]), "title": r["title"] or learn.first_line(said["opener"]),
                    "machine": r["machine"], "project": r["project"],
                    "started_at": iso(r["started_at"] or r["created_at"]), "kind": said["kind"],
                    "corrected": len(said["later"])})  # fmt: skip
        if len(out) >= SUGGEST:
            break
    return out
