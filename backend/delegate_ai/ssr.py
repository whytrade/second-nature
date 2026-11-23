"""Semantic-similarity rating: free-text review → pmf over outcomes.

Adapted from Maier et al., "LLMs Reproduce Human Purchase Intent via Semantic
Similarity Elicitation of Likert Ratings" (arXiv 2510.08338): instead of
asking a model for a verdict directly (which regresses to the safe middle),
the reviewer writes a short free-text review in the owner's voice and THIS
module maps it onto {accept, reject, escalate} by similarity to anchor
statements, averaged over several anchor sets. Adapted from a survey setting;
NOT validated for review decisions — shadow agreement is what earns trust.

Per anchor set: ``s_o`` = best similarity of the text to outcome ``o``'s
statements; ``p_o ∝ s_o − min(s) + ε``. The pmf is the mean over sets,
weighted by each set's best similarity (a set the text resembles not at all
says nothing: on near-zero similarities the shift amplifies noise).
``decide`` takes the argmax only when it beats the runner-up by ``margin``;
otherwise the reviewer escalates.

Similarity is pluggable: ``LexicalSimilarity`` (token + bigram TF cosine,
deterministic, offline — tests and the fake provider) or
``EmbeddingSimilarity`` (the configured endpoint's embeddings API, when
``EMBEDDING_MODEL`` is set). Pure apart from the embedding call.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

OUTCOMES = ("accept", "reject", "escalate")
EPSILON = 0.02

AnchorSet = dict[str, list[str]]

# Several small sets, worded differently, so no single phrasing decides.
ANCHOR_SETS: list[AnchorSet] = [
    {
        "accept": ["This is right. It matches what I asked for; ship it."],
        "reject": ["This is wrong. It does not match what I asked for; send it back to redo."],
        "escalate": ["I am not sure about this. I need to look at it myself before deciding."],
    },
    {
        "accept": ["Looks good to me, the output checks out and is what I wanted. Accept."],
        "reject": ["The output is broken or missing what I wanted. Reject it with this note."],
        "escalate": ["I cannot tell from this whether it is good. Leave it for me to check."],
    },
    {
        "accept": ["Fine as it is. Approved, mark it done."],
        "reject": ["Not acceptable as it is. Do it again and fix the problem."],
        "escalate": ["Too unclear to call. Ask me before doing anything with it."],
    },
    {
        "accept": ["Yes, keep this result; it is correct and complete."],
        "reject": ["No, throw this result away; it is incorrect or incomplete."],
        "escalate": ["Maybe; it depends on things I would have to judge in person."],
    },
]

_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_STOP = frozenset({"a", "an", "the", "is", "it", "this", "to", "of", "and", "i", "me", "my",
                   "for", "as", "on", "in", "be", "with", "what", "that", "am"})  # fmt: skip


class Similarity(Protocol):
    def similarities(self, text: str, statements: Sequence[str]) -> list[float]: ...


def _features(text: str) -> Counter:
    """Content tokens + bigrams of content tokens (function words carry no
    verdict, and as bigrams — "this is" — they would match everything)."""
    toks = [w for w in _WORD.findall(text.lower()) if w not in _STOP]
    feats = Counter(toks)
    feats.update(f"{a} {b}" for a, b in zip(toks, toks[1:], strict=False))
    return feats


def _cos(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


class LexicalSimilarity:
    """Token + bigram term-frequency cosine. Deterministic and offline."""

    def similarities(self, text: str, statements: Sequence[str]) -> list[float]:
        t = _features(text)
        return [_cos(t, _features(s)) for s in statements]


class EmbeddingSimilarity:
    """Cosine of embeddings from an OpenAI-compatible ``/embeddings`` API."""

    def __init__(self, client, model: str):
        self.client = client
        self.model = model

    def similarities(self, text: str, statements: Sequence[str]) -> list[float]:
        resp = self.client.embeddings.create(model=self.model, input=[text, *statements])
        vecs = [d.embedding for d in resp.data]
        head, rest = vecs[0], vecs[1:]

        def cos(a, b) -> float:
            dot = sum(x * y for x, y in zip(a, b, strict=False))
            na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
            return dot / (na * nb) if na and nb else 0.0

        return [cos(head, v) for v in rest]


def _set_scores(text: str, anchors: AnchorSet, sim: Similarity) -> dict[str, float]:
    s: dict[str, float] = {}
    for o in OUTCOMES:
        statements = [x for x in anchors.get(o) or [] if x.strip()]
        s[o] = max(sim.similarities(text, statements)) if statements else 0.0
    return s


def _pmf(s: dict[str, float]) -> dict[str, float]:
    lo = min(s.values())
    raw = {o: s[o] - lo + EPSILON for o in OUTCOMES}
    total = sum(raw.values())
    return {o: raw[o] / total for o in OUTCOMES}


def set_pmf(text: str, anchors: AnchorSet, sim: Similarity) -> dict[str, float]:
    """One anchor set → pmf: best similarity per outcome, shifted by the
    minimum, plus ε, normalised."""
    return _pmf(_set_scores(text, anchors, sim))


def rate(text: str, anchor_sets: Sequence[AnchorSet], sim: Similarity | None = None) -> dict:
    """The pmfs of ``anchor_sets`` (each rated independently), averaged with
    each set WEIGHTED BY how much the text resembles it at all (its best
    similarity). Shift-by-minimum turns a set where nothing matches — every
    similarity ≈ 0 — into a confident verdict on noise (a shared "720"); such
    a set must not outvote one the text clearly matches. All sets at zero →
    plain mean (≈ uniform)."""
    sim = sim or LexicalSimilarity()
    sets = [a for a in anchor_sets if a] or ANCHOR_SETS
    scores = [_set_scores(text or "", a, sim) for a in sets]
    pmfs = [_pmf(s) for s in scores]
    w = [max(s.values()) for s in scores]
    if sum(w) <= 0:
        w = [1.0] * len(pmfs)
    total = sum(w)
    return {o: round(sum(wi * p[o] for wi, p in zip(w, pmfs, strict=True)) / total, 4)
            for o in OUTCOMES}  # fmt: skip


def decide(pmf: dict[str, float], margin: float) -> tuple[str, float]:
    """(decision, margin): argmax if it beats the runner-up by ``margin``,
    else ``escalate``. Ties never pick accept."""
    ranked = sorted(OUTCOMES, key=lambda o: (-pmf.get(o, 0.0), OUTCOMES.index(o) != 2))
    top, second = ranked[0], ranked[1]
    gap = pmf.get(top, 0.0) - pmf.get(second, 0.0)
    if gap < margin:
        return "escalate", round(gap, 4)
    return top, round(gap, 4)


def with_owner_anchors(
    own: dict[str, list[str]], min_per_outcome: int, base: Sequence[AnchorSet] = ANCHOR_SETS
) -> list[AnchorSet]:
    """The base sets plus ONE set of the owner's own past notes: once an
    outcome has at least ``min_per_outcome`` notes, they are that outcome's
    statements in the owner's set (the other outcomes keep the first base
    set's wording). A set of its own, not mixed into every base set: notes
    carry the owner's TOPICS ("…at least 2 sources; this has 1"), so mixed in
    they let a review that merely mentions the topic ("2 sources, ship it")
    read as a reject in every set whose verdict wording it does not share.
    (Found by the learning simulation; ``docs/learning.md``.)"""
    extra = {
        o: [n.strip() for n in own.get(o) or [] if isinstance(n, str) and n.strip()]
        for o in ("accept", "reject")
    }
    extra = {o: v for o, v in extra.items() if len(v) >= min_per_outcome}
    if not extra:
        return list(base)
    first = base[0] if base else {}
    owner = {o: list(extra.get(o) or first.get(o, [])) for o in OUTCOMES}
    return [*base, owner]


# --- written policy rules as anchors ---------------------------------------------------

_NEGATION = re.compile(
    r"\b(not|no|never|fewer|only|missing|lacks?|breaks?|broken|wrong|violates?|too|"
    r"does ?n[o']t|isn't|aren't|without|instead)\b"
)


def contradicted(text: str, rules: Sequence[dict]) -> list[dict]:
    """The written rules a review CONTRADICTS: it talks about the rule's
    subject (shared content words) and says something is not so. A review
    that merely mentions a rule it meets is not a contradiction."""
    from ..policy.constraints import content_words  # noqa: PLC0415

    low = (text or "").lower()
    if not _NEGATION.search(low):
        return []
    words = content_words(low)
    return [r for r in rules if content_words(str(r.get("text") or "")) & words]


def with_rule_anchors(base: Sequence[AnchorSet], rules: Sequence[dict]) -> list[AnchorSet]:
    """Contradicted rules join EVERY anchor set: an ``advise`` rule as a reject
    statement, a ``require`` rule as an escalate statement (a require rule
    only ever makes the reviewer ask more)."""
    if not rules:
        return list(base)
    extra: dict[str, list[str]] = {"reject": [], "escalate": []}
    for r in rules:
        rule = " ".join(str(r.get("text") or "").split())[:300]
        if r.get("enforce") == "require":
            extra["escalate"].append(f"This does not show your rule holds: {rule}. I need to look.")
        else:
            extra["reject"].append(f"This breaks your rule: {rule}. Send it back to redo.")
    return [{o: [*a.get(o, []), *extra.get(o, [])] for o in OUTCOMES} for a in base]
