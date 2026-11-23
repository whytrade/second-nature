"""Reviewer bench: direct verdict vs free text + semantic-similarity rating.

The reviewer's decision step follows Maier et al. (arXiv 2510.08338): elicit a
short free-text review in the owner's voice, then map it onto
accept/reject/escalate by similarity to anchor statements (``delegate_ai.ssr``)
instead of asking for the label. This bench replays the demo tenant's seeded
human review decisions through both paths and prints the agreement of each
with what the person decided.

THESE ARE FAKE-MODEL NUMBERS. The default provider is the deterministic fake
(``delegate_ai/fake.py``): it shows the plumbing works end to end and how the
two paths differ by construction, NOT how a real model behaves. The method
was validated in the paper's survey setting, not for review decisions; trust
in a real deployment is earned only by shadow agreement.

Evidence per case: the seeded decision's checks, plus — for a decision the
person sent back — one failed hard check carrying their note (the evidence
showed what they saw).

Run: ``uv run pytest -m eval tests/eval/bench_reviewer.py -s``.
"""

from __future__ import annotations

import pytest

from backend import db
from backend.delegate_ai import agent
from backend.delegate_ai.demo import seed_history

pytestmark = pytest.mark.eval


def _cases(conn) -> list[dict]:
    rows = db.query(
        conn,
        """
        SELECT pr.status, pr.decision_note, t.kind, t.project_id, t.title
        FROM proposals pr JOIN tasks t ON t.id = pr.task_id
        WHERE pr.decided_via = 'human' AND starts_with(pr.signature, 'gate:review:')
        ORDER BY pr.decided_at
        """,
    )
    out = []
    for r in rows:
        checks = [{"name": "run_finished", "ok": True, "hard": True, "detail": "run 1 succeeded"}]
        if r["status"] == "rejected":
            checks.append({"name": "output_matches", "ok": False, "hard": True,
                           "detail": r["decision_note"] or "the output does not match"})  # fmt: skip
        ev = {"checks": checks, "complete": True, "facts": "1920×1080 h264",
              "hard_failed": [c["name"] for c in checks if not c["ok"]]}  # fmt: skip
        out.append({"evidence": ev, "kind": r["kind"], "project_id": r["project_id"],
                    "title": r["title"],
                    "actual": "accept" if r["status"] == "accepted" else "reject"})  # fmt: skip
    return out


def test_direct_verdict_vs_semantic_similarity(make_tenant):
    s = make_tenant("Bench Studio")
    with db.tenant_conn(s) as conn:
        seed_history(conn, s)
        cases = _cases(conn)
        direct = ssr_hits = 0
        for c in cases:
            untrusted = {"task": c["title"]}
            d = agent.direct_verdict(conn, evidence=c["evidence"], untrusted=untrusted,
                                     kind=c["kind"], project_id=c["project_id"])  # fmt: skip
            r = agent.review(conn, evidence=c["evidence"], untrusted=untrusted, kind=c["kind"],
                             project_id=c["project_id"])  # fmt: skip
            direct += d == c["actual"]
            ssr_hits += r["decision"] == c["actual"]
    n = len(cases)
    rejects = sum(1 for c in cases if c["actual"] == "reject")
    print(f"\nreviewer bench (FAKE MODEL — illustrative only): {n} seeded human decisions, "
          f"{rejects} sent back")  # fmt: skip
    print(f"  direct verdict agreement:          {direct / n:.2f}")
    print(f"  free text + similarity agreement:  {ssr_hits / n:.2f}")
    assert n >= 25
