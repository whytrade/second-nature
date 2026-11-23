"""priors_ai — the compiler. Reads ``corrections`` (+ onboarding answers) and
writes derived fields.

Division of labour:

* **Code selects.** Candidates come from deterministic thresholds over the
  deduped, decayed feed (support ≥ PRIORS_MIN_SUPPORT and support/total ≥
  PRIORS_MIN_RATIO); a pack is suggested from the person's own words (what
  they do, what they want done) matched against its declared capabilities,
  and from what they dropped that its tools take (``packs.match_files``).
  Values are never chosen by the model.
* **The model labels.** One JSON call names/explains the candidates and may
  propose SOFT fields (e.g. ``style.tone``) from the onboarding text. It is
  called only when something new needs a label; a failure falls back to the
  deterministic labels.
* **Writes go through** ``store.upsert_derived`` (derived columns only). Each
  NEW / CHANGED / newly CONTESTED field raises one ``fact`` proposal so it
  parks at the gate; a pending fact proposal for the same field and value is
  never duplicated, and an outdated one is superseded. While the tenant is
  still onboarding, onboarding-sourced fields (capability suggestions, soft
  style) raise no proposal: the reveal beat shows them.
* **Skills** (facet ``how``: how a kind of job gets done here) are compiled
  by the skill pass (``skills.py``) in the same run. They raise nothing.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import db
from ..llm import get_llm, record_usage
from ..priors import catalog, config, store
from ..priors.decay import decayed_support, refresh_stale
from ..priors.diff import canonical, same
from . import fake  # noqa: F401 — registers the deterministic fake handler

log = logging.getLogger(__name__)

APP = "priors_ai"
PROMPT = (Path(__file__).parent / "prompt" / "compile.md").read_text()
ALWAYS_COMPILE = ("onboarding", "manual")
# ``how`` holds skills, written only by the skill pass (``skills.py``)
PROTECTED_SOFT_FACETS = frozenset({"gates", "capabilities", "edits", "tools", "how"})


def protected_soft_facets() -> frozenset[str]:
    """Facets the model may never invent soft fields in: gates/capabilities/
    edits, and every pack key (pack facets hold tool args — a model-invented
    ``media.transcode.height`` must not reach a tool)."""
    from .. import packs  # noqa: PLC0415

    try:
        keys = {p.key for p in packs.available()}
    except Exception:  # noqa: BLE001 — fail closed on the static set + known packs
        keys = set()
    return PROTECTED_SOFT_FACETS | keys
BANNED = re.compile(r"\b(handled|all good|great|perfect|awesome|seamless)\b", re.I)
_FACET_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
_FIELD_RE = re.compile(r"^[a-z][a-z0-9_.]{0,60}$")
MAX_SOFT = 6

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "labels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "label": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["id"],
            },
        },
        "soft": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "facet": {"type": "string"},
                    "field": {"type": "string"},
                    "label": {"type": "string"},
                    "value": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["facet", "field", "value"],
            },
        },
    },
    "required": ["labels", "soft"],
}


@dataclass
class Candidate:
    facet: str
    field: str
    value: Any
    mode: str = "hard"
    scope_kind: str = "org"
    scope_ref: str = ""
    support: int = 0
    total: int = 0
    evidence: list[str] = field(default_factory=list)
    reason: str = ""
    label: str = ""
    source: str = "compiler"


# --- selection (deterministic) ------------------------------------------------


def _scope_suffix(scope_kind: str) -> str:
    return " in this project" if scope_kind == "party" else ""


def declines(conn) -> dict[tuple, tuple[int, Any]]:
    """{(facet, field, scope_kind, scope_ref, canonical value): (n, last)} — how
    often a PERSON declined this learned value (rejected its fact proposal, or
    forgot it while the proposal was open), and when last."""
    out: dict[tuple, tuple[int, Any]] = {}
    for r in db.query(
        conn,
        """
        SELECT payload->>'facet' AS facet, payload->>'field' AS field,
            coalesce(payload->>'scope_kind', 'org') AS sk, coalesce(payload->>'scope_ref', '') AS sr,
            payload->'value' AS value, count(*) AS n, max(decided_at) AS last
        FROM proposals
        WHERE kind = 'fact' AND status = 'rejected' AND decided_by_user_id IS NOT NULL
        GROUP BY 1, 2, 3, 4, 5
        """,
    ):
        key = (r["facet"], r["field"], r["sk"], r["sr"], canonical(r["value"]))
        n, last = out.get(key, (0, None))
        out[key] = (n + int(r["n"]), max(x for x in (last, r["last"]) if x is not None))
    return out


def backoff(n_declined: int) -> float:
    """Evidence multiplier after ``n`` declines: 1, 2, 4, 8… A person who said
    no is asked again only on twice the fresh evidence each time."""
    return float(2 ** min(n_declined, 6))


def correction_candidates(conn) -> list[Candidate]:
    cfg = config.get()
    declined = declines(conn)
    rows = db.query(
        conn,
        """
        SELECT c.*, ff.forgotten_at
        FROM corrections c
        LEFT JOIN facets f ON f.tenant_id = c.tenant_id AND f.key = c.facet
        LEFT JOIN facet_fields ff ON ff.tenant_id = c.tenant_id AND ff.facet_id = f.id
            AND ff.field = c.field AND ff.scope_kind = c.scope_kind AND ff.scope_ref = c.scope_ref
        WHERE (starts_with(c.signature, 'arg:') AND c.kind = 'edit')
           OR (starts_with(c.signature, 'gate:') AND c.kind = 'accept_unchanged')
           OR (starts_with(c.signature, 'answer:') AND c.kind = 'answer')
        """,
    )
    best: dict[tuple, tuple[float, dict]] = {}
    for r in rows:
        if r["total"] <= 0 or r["support"] <= 0:
            continue
        if r["forgotten_at"] is not None and r["last_seen_at"] <= r["forgotten_at"]:
            continue
        ds = decayed_support(r["support"], r["last_seen_at"])
        n_no, _ = declined.get((r["facet"], r["field"], r["scope_kind"], r["scope_ref"],
                                canonical(r["to_value"])), (0, None))  # fmt: skip
        if ds < cfg.min_support * backoff(n_no) or r["support"] / r["total"] < cfg.min_ratio:
            continue
        key = (r["facet"], r["field"], r["scope_kind"], r["scope_ref"])
        if key not in best or (ds, r["support"]) > (best[key][0], best[key][1]["support"]):
            best[key] = (ds, r)
    # A project value that only repeats the organisation's (proposed or
    # confirmed) adds nothing: one fact, at the widest scope that holds.
    org_says = {(f, fl): r["to_value"] for (f, fl, sk, _), (_, r) in best.items() if sk == "org"}
    for row in db.query(
        conn,
        """
        SELECT f.key AS facet, ff.field, ff.confirmed_value FROM facet_fields ff
        JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE ff.scope_kind = 'org' AND ff.confirmed_at IS NOT NULL AND ff.forgotten_at IS NULL
        """,
    ):
        org_says.setdefault((row["facet"], row["field"]), row["confirmed_value"])
    best = {
        k: v for k, v in best.items()
        if k[0] == "gates" or k[2] != "party" or (k[0], k[1]) not in org_says
        or not same(org_says[(k[0], k[1])], v[1]["to_value"])
    }  # fmt: skip
    out = []
    for (facet, fld, sk, sr), (_, r) in sorted(best.items()):
        answered = r["kind"] == "answer"
        if answered:
            reason = (
                f"You answered {catalog.field_label(facet, fld)} with "
                f"{catalog.display_value(r['to_value'])} in {r['support']} of {r['total']} "
                f"questions{_scope_suffix(sk)}."
            )
        elif facet == "gates" and fld.startswith("auto_pass.tool."):
            reason = (
                f"You approved running {fld.removeprefix('auto_pass.tool.')} as asked in "
                f"{r['support']} of {r['total']} decisions{_scope_suffix(sk)}."
            )
        elif facet == "gates":
            stage = fld.split(".")[1] if fld.count(".") == 2 else fld
            reason = (
                f"You accepted the {stage} gate unchanged in {r['support']} of "
                f"{r['total']} decisions{_scope_suffix(sk)}."
            )
        else:
            reason = (
                f"You changed {fld} from {catalog.display_value(r['from_value'])} to "
                f"{catalog.display_value(r['to_value'])}; it was the final value in "
                f"{r['support']} of {r['total']} plans since{_scope_suffix(sk)}."
            )
        out.append(
            Candidate(
                facet=facet,
                field=fld,
                value=r["to_value"],
                # an answered field is context for planning, not a tool arg
                mode="soft" if answered else "hard",
                scope_kind=sk,
                scope_ref=sr,
                support=r["support"],
                total=r["total"],
                evidence=list(r["evidence"] or []),
                reason=reason,
                label=catalog.field_label(facet, fld),
            )
        )
    return out


def reviewer_candidates(conn) -> tuple[list[Candidate], list[dict]]:
    """Earned reviewer trust → a derived ``gates.delegate.review.<kind>`` field
    per project scope (code selects: ``delegate_ai.trust``). A scope demoted by
    a false accept whose prior a person had confirmed gets ``False`` (→ the
    field turns ``contested``). Returns (candidates, unconfirmed fields to
    retract because trust is no longer earned)."""
    from ..delegate_ai.config import get as rconfig  # noqa: PLC0415
    from ..delegate_ai.stats import field_for, scope_states  # noqa: PLC0415

    out: list[Candidate] = []
    retract: list[dict] = []
    declined = declines(conn)
    for s in scope_states(conn):
        if not s["project"]:
            continue
        ref = f"project:{s['project']['id']}"
        fld = field_for(s["kind"])
        n_no, last = declined.get(("gates", fld, "party", ref, canonical(True)), (0, None))
        if s["state"] == "earned" and n_no:
            # declined before: earned again only on fresh samples since, backing off
            fresh = db.query_one(
                conn,
                """
                SELECT count(*) AS n FROM reviewer_predictions
                WHERE actual IS NOT NULL AND kind = %s AND project_id = %s AND decided_at > %s
                """,
                (s["kind"], s["project"]["id"], last),
            )["n"]
            if fresh < rconfig().min_samples * backoff(n_no - 1):
                continue
        name = s["project"]["name"] or "this project"
        label = f"Let the reviewer handle {s['kind']} reviews in {name}"
        row = store.find_field(conn, "gates", fld, "party", ref)
        pct = f"{round((s['agreement'] or 0) * 100)}%"
        if s["state"] == "earned":
            out.append(Candidate(
                facet="gates", field=fld, value=True, mode="hard", scope_kind="party",
                scope_ref=ref, support=round(s["weight"]), total=s["samples"], label=label,
                reason=(f"The reviewer's call matched yours on {pct} of the last {s['samples']} "
                        f"{s['kind']} reviews in {name}, with no wrong accepts in the last "
                        f"{config_reviewer_window()}."),
            ))  # fmt: skip
        elif s["demoted"] and row is not None:
            confirmed = row["confirmed_at"] is not None and row["forgotten_at"] is None
            if confirmed and row["confirmed_value"] is True:
                out.append(Candidate(
                    facet="gates", field=fld, value=False, mode="hard", scope_kind="party",
                    scope_ref=ref, support=0, total=s["samples"], label=label,
                    reason=(f"The reviewer accepted a {s['kind']} result in {name} that you "
                            "rejected or reopened. It is back to predicting only."),
                ))  # fmt: skip
            elif row["confirmed_at"] is None and row["trust"] == "derived":
                retract.append(row)
        elif s["state"] == "shadow" and row is not None:
            if row["confirmed_at"] is None and row["trust"] == "derived":
                retract.append(row)
    return out, retract


def config_reviewer_window() -> int:
    from ..delegate_ai import config as rconfig  # noqa: PLC0415

    return rconfig.get().miss_window


def onboarding_text(conn) -> str:
    """What the person said about their work in their own words: the line on
    the drop beat and a correction on the guess beat."""
    row = db.query_one(conn, "SELECT onboarding FROM tenants WHERE id = %s", (conn.tenant_id,))
    answers = ((row or {}).get("onboarding") or {}).get("answers") or {}
    said = [(answers.get("identity") or {}).get("what_you_do"), (answers.get("read") or {}).get("words")]
    return " ".join(t for t in said if isinstance(t, str) and t.strip())


def capability_candidates(conn, text: str) -> list[Candidate]:
    """Packs the onboarding answer points at (PACKS' deterministic keyword
    match over each pack's declared capabilities). Never ``core``; never a
    pack that is already installed."""
    from .. import packs  # noqa: PLC0415 — PACKS owns the catalog

    if not text.strip():
        return []
    try:
        installed = packs.installed(conn)
        matches = packs.match_capabilities(text)
    except Exception:  # noqa: BLE001 — a broken pack loader must not stop compiling
        log.exception("pack capability match failed")
        return []
    out = []
    for m in matches:
        key = m["key"]
        if key == "core" or key in installed:
            continue
        hits = m.get("matched") or []
        why = m.get("why") or "From what you wrote."
        out.append(
            Candidate(
                facet="capabilities",
                field=f"pack.{key}",
                value={"suggested": True, "why": why, "needs": list(m.get("needs") or [])},
                mode="hard",
                support=len(hits) or 1,
                total=len(hits) or 1,
                reason=why,
                label=catalog.field_label("capabilities", f"pack.{key}", pack_name=m.get("name")),
                source="onboarding",
            )
        )
    return out


def file_candidates(conn) -> list[Candidate]:
    """Suggestions from the files dropped or linked at onboarding: pack
    capabilities (hard) and identity guesses (soft), profiled deterministically
    by ``backend/intake_ai`` and stored on the onboarding answer."""
    from ..intake_ai import candidates as intake_candidates  # noqa: PLC0415

    try:
        return [Candidate(**c) for c in intake_candidates(conn)]
    except Exception:  # noqa: BLE001 — a bad profile must not stop compiling
        log.exception("file profile candidates failed")
        return []


# --- labelling (model) -------------------------------------------------------


def _needs_label(conn, c: Candidate) -> bool:
    row = store.find_field(conn, c.facet, c.field, c.scope_kind, c.scope_ref)
    if row is None or row["derived_value"] is None or row["forgotten_at"] is not None:
        return True
    return not same(row["derived_value"], c.value)


def _clean(text: Any, limit: int) -> str:
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split())
    if not text or BANNED.search(text):
        return ""
    return text[:limit]


def _label_with_model(
    conn, session, todo: list[Candidate], text: str, want_soft: bool
) -> list[Candidate]:
    """Fill labels/reasons on ``todo`` in place; return soft candidates."""
    if not todo and not (want_soft and text.strip()):
        return []
    payload = {
        "candidates": [
            {
                "id": i,
                "facet": c.facet,
                "field": c.field,
                "value": c.value,
                "support": c.support,
                "total": c.total,
                "default_label": c.label,
                "evidence": c.reason,
            }
            for i, c in enumerate(todo)
        ],
        "want_soft": bool(want_soft and text.strip()),
    }
    safe = text.replace("<<<ONBOARDING", "").replace("ONBOARDING>>>", "") if want_soft else ""
    message = json.dumps(payload, default=str) + f"\n<<<ONBOARDING\n{safe}\nONBOARDING>>>"
    try:
        llm = get_llm(APP, conn)
        result = llm.complete(PROMPT, message, json_schema=OUTPUT_SCHEMA, max_tokens=1200)
        record_usage(conn, APP, result)
    except Exception:  # noqa: BLE001 — deterministic labels are the fallback
        log.exception("priors_ai labelling failed; using deterministic labels")
        return []
    data = result.data if isinstance(result.data, dict) else {}
    for item in data.get("labels") or []:
        if not isinstance(item, dict):
            continue
        i = item.get("id")
        if not isinstance(i, int) or not 0 <= i < len(todo):
            continue
        todo[i].label = _clean(item.get("label"), 80) or todo[i].label
        todo[i].reason = _clean(item.get("reason"), 300) or todo[i].reason
    soft: list[Candidate] = []
    if not payload["want_soft"]:
        return soft
    protected = protected_soft_facets()
    for item in (data.get("soft") or [])[:MAX_SOFT]:
        if not isinstance(item, dict):
            continue
        facet, fld = item.get("facet"), item.get("field")
        value = _clean(item.get("value"), 200)
        if not (isinstance(facet, str) and _FACET_RE.match(facet)) or facet in protected:
            continue
        if not (isinstance(fld, str) and _FIELD_RE.match(fld)) or not value:
            continue
        soft.append(
            Candidate(
                facet=facet,
                field=fld,
                value=value,
                mode="soft",
                support=1,
                total=1,
                reason=_clean(item.get("reason"), 300) or "From what you said you do.",
                label=_clean(item.get("label"), 80) or catalog.field_label(facet, fld),
                source="onboarding",
            )
        )
    return soft


# --- writing -----------------------------------------------------------------


def _raise_fact(conn, row: dict[str, Any], change: str, c: Candidate) -> None:
    from .. import engine  # noqa: PLC0415 — engine owns proposals

    pending = store.pending_fact_proposals(conn, row["id"])
    if any(same((p["payload"] or {}).get("value"), c.value) for p in pending):
        return
    for p in pending:
        db.execute(
            conn,
            "UPDATE proposals SET status = 'superseded' WHERE id = %s AND status = 'pending'",
            (p["id"],),
        )
    label = row["label"] or c.label
    body = c.reason
    if change == store.CONTESTED:
        body += " Accept to switch to the new value; reject to keep yours."
    project_id = None
    if c.scope_kind == "party" and c.scope_ref.startswith("project:"):
        project_id = c.scope_ref.split(":", 1)[1]
    payload = {
        "field_id": str(row["id"]),
        "facet": c.facet,
        "field": c.field,
        "label": label,
        "value": c.value,
        "support": c.support,
        "total": c.total,
        "scope_kind": c.scope_kind,
        "scope_ref": c.scope_ref,
    }
    if change == store.CONTESTED:
        payload["contested"] = True
        payload["confirmed_value"] = row["confirmed_value"]
    engine.create_proposal(
        conn,
        kind="fact",
        title=f"Learned: {label} = {catalog.display_value(c.value)}",
        body=body,
        payload=payload,
        project_id=project_id,
        source_app=APP,
        source={
            "label": "Learned from your decisions" if c.source == "compiler" else "From onboarding",
            "detail": f"{c.support} of {c.total}",
        },
        signature=f"fact:{row['id']}",
    )


def _mark_compiled(conn) -> None:
    db.execute(
        conn,
        """
        UPDATE tenants SET settings = jsonb_set(
            coalesce(settings, '{}'::jsonb), '{priors}',
            coalesce(settings->'priors', '{}'::jsonb)
                || jsonb_build_object('compiled_at', now()))
        WHERE id = %s
        """,
        (conn.tenant_id,),
    )


def compile(conn, session, reason: str = "manual") -> dict:  # noqa: A001
    """Run the compiler for this tenant. Returns ``{"changed": n}`` — fields
    that became new/changed/contested or went stale."""
    text = onboarding_text(conn)

    rev_candidates, retract = reviewer_candidates(conn)
    # A pack is suggested from the person's own words (what they do) and from
    # what they dropped that its tools take. Both: one suggestion that names
    # both pieces of evidence, the files first.
    words = text
    candidates = correction_candidates(conn) + rev_candidates + [
        c
        for c in capability_candidates(conn, words)
        if not _was_declined(conn, c)
    ]
    said = {(c.facet, c.field): c for c in candidates}
    for c in file_candidates(conn):
        if _was_declined(conn, c):
            continue
        spoken = said.get((c.facet, c.field))
        if spoken is None:
            candidates.append(c)
        elif spoken.source == "onboarding" and c.facet == "capabilities":
            spoken.reason = f"{c.reason} {spoken.reason}".strip()
            spoken.support, spoken.total = c.support, c.total
            if isinstance(spoken.value, dict):
                spoken.value = {**spoken.value, "why": spoken.reason}
    # What came from onboarding already carries a checkable label and reason
    # (counted files, the person's own answer): a model does not reword those.
    todo = [c for c in candidates if c.source != "onboarding" and _needs_label(conn, c)]
    soft = _label_with_model(conn, session, todo, text, want_soft=reason in ALWAYS_COMPILE)
    taken = {(c.facet, c.field) for c in candidates}
    for s in soft:
        existing = store.find_field(conn, s.facet, s.field, s.scope_kind, s.scope_ref)
        if (s.facet, s.field) in taken or _was_declined(conn, s):
            continue
        if existing is not None and existing["mode"] == "hard":
            continue
        taken.add((s.facet, s.field))
        candidates.append(s)

    changed = 0
    for c in candidates:
        row, change = store.upsert_derived(
            conn,
            facet=c.facet,
            field=c.field,
            value=c.value,
            scope_kind=c.scope_kind,
            scope_ref=c.scope_ref,
            mode=c.mode,
            label=c.label,
            support=c.support,
            total=c.total,
            evidence=c.evidence,
            reason=c.reason,
            source=c.source,
        )
        if change in store.RAISES:
            changed += 1
            # What was read from what the person brought (the onboarding answers) is
            # shown where it belongs, as a guess to correct or say yes to (what they
            # do and the wording on Home, a pack on Packs, the rest under Priors):
            # never also parked as a proposal that asks. Before and after going through.
            if c.source != "onboarding":
                _raise_fact(conn, row, change, c)
        elif change == store.AGREES:
            store.close_fact_proposals(conn, row["id"], "superseded")

    for f in retract:
        # trust is no longer earned and nobody confirmed it: the derived value
        # goes stale and its pending fact proposal is withdrawn
        db.execute(conn, "UPDATE facet_fields SET trust = 'stale' WHERE id = %s", (f["id"],))
        store.close_fact_proposals(conn, f["id"], "superseded")
        changed += 1
    for f in refresh_stale(conn):
        changed += 1
        store.close_fact_proposals(conn, f["id"], "superseded")
    changed += _compile_skills(conn, session)
    _mark_compiled(conn)
    if changed:
        from .. import policy  # noqa: PLC0415 — earned / demoted / contested change the policy

        policy.record_quietly(conn)
    return {"changed": changed}


def _compile_skills(conn, session) -> int:
    """The skill pass (how a kind of job gets done here). Its own savepoint: a
    failure there never costs the rest of the compile. Raises no proposal."""
    from .skills import compile_skills  # noqa: PLC0415

    try:
        with conn.raw.transaction():
            return compile_skills(conn, session)
    except Exception:  # noqa: BLE001
        log.exception("skill compile failed")
        return 0


def _was_declined(conn, c: Candidate) -> bool:
    """Onboarding suggestions the person forgot stay forgotten (there is no
    fresh evidence for them, only the same answer)."""
    if c.source != "onboarding":
        return False
    row = store.find_field(conn, c.facet, c.field, c.scope_kind, c.scope_ref)
    return row is not None and row["forgotten_at"] is not None


def _corrections_changed(conn) -> bool:
    row = db.query_one(
        conn,
        """
        WITH last AS (
            SELECT (settings->'priors'->>'compiled_at')::timestamptz AS at
            FROM tenants WHERE id = %s
        )
        SELECT
            (SELECT at FROM last) IS NULL
                OR (SELECT at FROM last) < now() - interval '1 day'
                OR EXISTS (SELECT 1 FROM corrections
                           WHERE updated_at > (SELECT at FROM last))
            OR EXISTS (SELECT 1 FROM reviewer_predictions
                       WHERE actual IS NOT NULL AND updated_at > (SELECT at FROM last)) AS due,
            EXISTS (SELECT 1 FROM corrections)
            OR EXISTS (SELECT 1 FROM reviewer_predictions WHERE actual IS NOT NULL) AS has_any
        """,
        (conn.tenant_id,),
    )
    return bool(row and row["due"] and row["has_any"])


def maybe_compile(conn, session, *, reason: str) -> None:
    """Compile when asked (onboarding/manual), when corrections changed since
    the last compile, or once a day (decay). Runs in a savepoint and never
    raises, so the caller's transaction survives a compiler failure."""
    try:
        with conn.raw.transaction():
            if reason in ALWAYS_COMPILE or _corrections_changed(conn):
                compile(conn, session, reason=reason)
    except Exception:  # noqa: BLE001
        log.exception("priors compile failed (reason=%s)", reason)
