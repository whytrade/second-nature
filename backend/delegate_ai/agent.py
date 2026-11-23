"""delegate_ai — the reviewer's judgement step.

The reviewer is NOT asked for a verdict. It is conditioned on the owner's
behaviour profile (their recent decisions on similar items as compact diffs,
their reject notes first, plus confirmed priors — the "persona") and on the
code-gathered evidence, and asked for a short free-text review in the owner's
voice. ``ssr.rate`` maps that text to a pmf over accept/reject/escalate by
similarity to anchor statements (the owner's own notes join the anchors once
there are enough); ``ssr.decide`` takes the argmax only with a clear margin.

Code around it (``backend/engine/delegate.py``) gathers the evidence, decides
eligibility, and overrides the result when a hard check failed. This module
writes nothing but its ``llm_calls`` usage row.
"""

from __future__ import annotations

import json
import logging
import secrets
from pathlib import Path
from typing import Any

from .. import db
from ..config import settings
from ..llm import estimate_tokens, get_llm, llm_config, record_usage
from . import (
    config,
    fake,  # noqa: F401 — registers the deterministic fake handler
    ssr,
)

log = logging.getLogger(__name__)

APP = "delegate_ai"
PROMPT = (Path(__file__).parent / "prompt" / "review.md").read_text(encoding="utf-8")
DIRECT_SCHEMA = {
    "type": "object",
    "properties": {"decision": {"enum": ["accept", "reject", "escalate"]}},
    "required": ["decision"],
}
PROFILE_DAYS = 90


def _defang(text: Any) -> str:
    return str(text or "").replace("<<<", "‹‹‹").replace(">>>", "›››")


# --- the owner's behaviour profile ("persona") ---------------------------------------


def _decisions(conn, kind: str) -> list[dict]:
    return db.query(
        conn,
        """
        SELECT pr.id, pr.title, pr.status, pr.decision_note, pr.project_id, p.name AS project,
            t.kind AS task_kind,
            extract(epoch FROM now() - pr.decided_at) / 86400.0 AS age
        FROM proposals pr
        JOIN tasks t ON t.id = pr.task_id
        LEFT JOIN projects p ON p.id = pr.project_id
        WHERE pr.status IN ('accepted', 'rejected') AND coalesce(pr.decided_via, 'human') IN ('human', 'voice')
          AND (starts_with(pr.signature, 'gate:review:') OR starts_with(pr.signature, 'gate:approve:'))
          AND pr.decided_at > now() - make_interval(days => %s)
          AND t.kind = %s
        ORDER BY pr.decided_at DESC LIMIT 200
        """,
        (PROFILE_DAYS, kind),
    )


def owner_notes(conn, kind: str) -> dict[str, list[str]]:
    """The owner's own written notes by outcome (they join the SSR anchors)."""
    out: dict[str, list[str]] = {"accept": [], "reject": []}
    for r in _decisions(conn, kind):
        note = (r["decision_note"] or "").strip()
        if note:
            out["accept" if r["status"] == "accepted" else "reject"].append(note[:300])
    return out


RULES_HEADER = "Rules the owner wrote (the strongest instruction; require = never accept unless shown):"


def written_rules(conn, kind: str, project_id, tool: str | None = None) -> list[dict]:
    from .. import policy  # noqa: PLC0415

    return policy.applicable(conn, project_id, kind=kind, tool=tool)


def owner_profile(
    conn, kind: str, project_id, budget: int | None = None, tool: str | None = None
) -> str:
    """The owner's written rules FIRST (up to half the budget), then compact
    diffs of their decisions, weighted by recency (half-life as the
    reviewer's), reject notes first, the same project ahead of others."""
    from .. import policy  # noqa: PLC0415

    cfg = config.get()
    budget = budget or cfg.profile_tokens
    rows = _decisions(conn, kind)
    lines: list[str] = []
    block, _ = policy.rules_block(written_rules(conn, kind, project_id, tool), budget // 2)
    if block:
        lines += [RULES_HEADER, _defang(block)]
    if rows:
        n_acc = sum(1 for r in rows if r["status"] == "accepted")
        here = [r for r in rows if project_id and str(r["project_id"]) == str(project_id)]
        lines.append(
            f"{kind} reviews, last {PROFILE_DAYS} days: accepted {n_acc} of {len(rows)}"
            + (
                f"; in this project {sum(1 for r in here if r['status'] == 'accepted')}"
                f" of {len(here)}"
                if here
                else ""
            )  # fmt: skip
        )
    else:
        lines.append(f"No earlier {kind} review decisions on record.")

    def weight(r: dict) -> float:
        w = 0.5 ** (max(float(r["age"] or 0) - 1, 0) / cfg.half_life_days)
        if r["status"] == "rejected":
            w *= 3.0 if r["decision_note"] else 2.0
        elif r["decision_note"]:
            w *= 1.5
        if project_id and str(r["project_id"]) == str(project_id):
            w *= 1.5
        return w

    detail = sorted(
        (r for r in rows if r["status"] == "rejected" or r["decision_note"]),
        key=weight,
        reverse=True,
    )
    used = estimate_tokens("\n".join(lines))
    for r in detail:
        verb = "sent back" if r["status"] == "rejected" else "accepted"
        note = f': "{_defang(r["decision_note"])[:200]}"' if r["decision_note"] else ""
        line = (f"- {verb} “{_defang(r['title'])[:80]}” ({r['project'] or 'no project'}, "
                f"{int(float(r['age'] or 0))}d ago){note}")  # fmt: skip
        cost = estimate_tokens(line)
        if used + cost > budget:
            break
        lines.append(line)
        used += cost
    for p in db.query(
        conn,
        """
        SELECT ff.label, ff.field, ff.confirmed_value FROM facet_fields ff
        WHERE ff.trust = 'confirmed' AND ff.forgotten_at IS NULL
          -- only what is in force HERE: another project's preference is not this one's
          AND (ff.scope_kind = 'org'
               OR (ff.scope_kind = 'party' AND ff.scope_ref = %s)
               OR (ff.scope_kind = 'party_class' AND ff.scope_ref = %s))
        ORDER BY ff.confirmed_at DESC LIMIT 20
        """,
        (f"project:{project_id}", f"kind:{kind}"),
    ):
        line = (
            f"- confirmed preference: {_defang(p['label'] or p['field'])[:80]} = "
            + _defang(json.dumps(p["confirmed_value"], default=str))[:60]
        )
        cost = estimate_tokens(line)
        if used + cost > budget:
            break
        lines.append(line)
        used += cost
    return "\n".join(lines)


# --- the message ------------------------------------------------------------------------


def build_message(evidence: dict, untrusted: dict[str, str], profile: str) -> str:
    nonce = secrets.token_hex(6)
    blocks = [
        f"<<<UNTRUSTED id={nonce} part={_defang(k)}>>>\n{_defang(v)[:3000]}\n"
        f"<<<END_UNTRUSTED id={nonce}>>>"
        for k, v in untrusted.items()
        if v
    ]
    return (
        f"OWNER:\n{profile}\n\n"
        f"EVIDENCE (checked by the system):\n<<<EVIDENCE>>>\n"
        f"{json.dumps(evidence, default=str, sort_keys=True)}\n<<<END EVIDENCE>>>\n\n"
        + "\n\n".join(blocks)
        + "\n\nWhat would you say about this result?"
    )


# --- similarity backend -----------------------------------------------------------------


class _Fallback:
    """Embeddings when they work, lexical cosine when they do not."""

    def __init__(self, primary: ssr.Similarity):
        self.primary = primary
        self.lexical = ssr.LexicalSimilarity()

    def similarities(self, text, statements):
        try:
            return self.primary.similarities(text, statements)
        except Exception:  # noqa: BLE001 — never let the mapper fail the review
            log.warning("embedding similarity failed; using lexical cosine")
            return self.lexical.similarities(text, statements)


def similarity(conn) -> ssr.Similarity:
    cfg = config.get()
    llm = llm_config(conn)
    if not cfg.embedding_model or settings.app_env == "test" or llm["provider"] != "openai_compat":
        return ssr.LexicalSimilarity()
    try:
        provider = get_llm(APP, conn)
        client = provider.client  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return ssr.LexicalSimilarity()
    return _Fallback(ssr.EmbeddingSimilarity(client, cfg.embedding_model))


# --- the review -------------------------------------------------------------------------


def review(
    conn,
    *,
    evidence: dict,
    untrusted: dict[str, str],
    kind: str,
    project_id,
    timeout: float | None = None,
    tool: str | None = None,
) -> dict[str, Any]:
    """One free-text review → ``{text, pmf, decision, margin, tokens}``."""
    cfg = config.get()
    profile = owner_profile(conn, kind, project_id, tool=tool)
    llm = get_llm(APP, conn)
    if timeout is not None and hasattr(llm, "timeout"):
        llm.timeout = timeout  # bounds a shadow prediction on a real endpoint
    result = llm.complete(PROMPT, build_message(evidence, untrusted, profile), max_tokens=220)
    record_usage(conn, APP, result)
    text = " ".join((result.text or "").split())[:1200]
    anchors = ssr.with_owner_anchors(owner_notes(conn, kind), cfg.own_anchors_min)
    anchors = ssr.with_rule_anchors(
        anchors, ssr.contradicted(text, written_rules(conn, kind, project_id, tool))
    )
    pmf = ssr.rate(text, anchors, similarity(conn))
    decision, margin = ssr.decide(pmf, cfg.margin)
    return {
        "text": text,
        "pmf": pmf,
        "decision": decision,
        "margin": margin,
        "tokens": result.tokens_in + result.tokens_out,
    }


def direct_verdict(conn, *, evidence: dict, untrusted: dict[str, str], kind: str, project_id):
    """The baseline the paper warns against: ask for the label directly.
    Used only by the eval (``tests/eval/bench_reviewer.py``) for comparison."""
    profile = owner_profile(conn, kind, project_id)
    llm = get_llm(APP, conn)
    msg = build_message(evidence, untrusted, profile) + "\nAnswer with the decision only."
    result = llm.complete(PROMPT, msg, json_schema=DIRECT_SCHEMA, max_tokens=20)
    data = result.data if isinstance(result.data, dict) else {}
    d = data.get("decision")
    return d if d in ssr.OUTCOMES else "escalate"
