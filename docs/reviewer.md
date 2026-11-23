# The reviewer

The fourth pillar: an agent that does the human part of review — and learns
from how you review. It decides only what you hand it, or what you confirmed
it may handle; everything else stays with you.

| Piece | Where | Rule |
|---|---|---|
| Eligibility | `backend/engine/delegate.py` `eligibility()` | code, not the model: pending review/approve gates (`change`, research `insight`) whose task tool — and every tool its runs called — is not send/spend/delete/publish. Never questions, blockers, risks, plans, scopes, facts, or anything a person edited, voted on, added options to, or reopened. Each refusal has a reason |
| Evidence | same, `evidence()` | code: run status, failed/blocked journal lines, tool audit row, files on disk (exist, > 0 bytes, size as recorded), media re-probed against the requested height/format, research finding + fetched sources; `requested` args and `observed` values (probe, source count); requested args against CONFIRMED hard priors (`matches_prior`); written [policy](policy.md) rules (`policy_rule`) |
| Review | `backend/delegate_ai/agent.py` | the model writes 2–3 sentences in the owner's voice, conditioned on their behaviour profile + the evidence. It is never asked for a label |
| Mapping | `backend/delegate_ai/ssr.py` | free text → pmf over accept / reject / escalate by similarity to anchor statements, averaged over several anchor sets (each weighted by how much the text resembles it at all); the owner's own notes form one more anchor set once there are ≥ `REVIEWER_OWN_ANCHORS_MIN` per outcome (their own set: notes carry topics, and mixed into every set they turned "2 sources, ship it" into a reject). Argmax only with a margin ≥ `REVIEWER_MARGIN`, else escalate |
| Overrides | `judge()` | a failed hard check never yields accept (→ escalate unless the review said reject); accept on evidence that proves nothing (free-text results) → escalate; accept when a `require` rule cannot be shown to hold, or the args differ from a confirmed prior → escalate |
| Written rules | `backend/policy/` | first in the reviewer's context (half the profile budget); a review contradicting one maps through it (advise → reject anchor, require → escalate anchor); a `require` rule also parks a review a prior would skip |
| Send back | `resolve_proposal` | a TOOL task goes back to its plan gate (args editable, note attached; asks even where a prior would skip it); an instructions task re-runs with the note |
| Decision | `resolve_proposal(…, decided_via=)` | same door as a person, `decided_via` `delegate` (you handed it over) or `prior` (a confirmed prior did), no person recorded as decider, a `delegated` checkpoint with the reason, pmf and checks. Never fed to the priors |
| Escalate | `proposals.delegate_note` | the item stays with you, annotated with the reviewer's note (`reviewer_note` in the API) |
| Undo | `POST /api/proposals/{id}/reopen` | 24 h, reversible effects only (task done → back to waiting at the gate; a send-back whose task has not run again); a reopened item is never handed over again; else 409 |

## Behaviour profile (the "persona")

| Input | Detail |
|---|---|
| Your decisions | review/approve gates you decided in the last 90 days for the same task kind: one summary line ("accepted 27 of 31"), then items as compact diffs — what you sent back and your note, accepts you annotated |
| Weighting | recency (half-life `REVIEWER_HALF_LIFE_DAYS`), reject notes ×3, same project ×1.5; filled to a token budget (`REVIEWER_PROFILE_TOKENS`), not a count |
| Written rules | first, up to half the budget |
| Confirmed priors | facts you confirmed that are in force for this project (org, this project, this task kind), after your decisions, within the same budget |
| Untrusted | task text, fetched pages and findings go between per-call nonce markers; the code-built evidence block is separate |

## Earned trust (`backend/delegate_ai/trust.py`, pure)

Per scope = task kind × project.

| State | When | Effect |
|---|---|---|
| `shadow` | default; or any false accept in the last `REVIEWER_MISS_WINDOW` (10) settled samples | predicts only |
| `earned` | decayed samples ≥ `REVIEWER_MIN_SAMPLES` (10), decayed agreement ≥ `REVIEWER_MIN_AGREEMENT` (0.9), no recent false accept | the compiler raises ONE fact: "Let the reviewer handle *kind* reviews in *project*" (derived, amber) |
| `confirmed` | you confirmed that fact; no recent false accept | the worker hands that scope's review/approve gates over, receipts naming the prior |

| Event | Rule |
|---|---|
| Shadow sample | every time you decide an eligible gate, the reviewer predicts first (savepoint, bounded model time, skipped on error — never blocks you); `reviewer_predictions.actual/agreed` filled after |
| Agreement | predicted == what you did; an escalation is never agreement, never a miss |
| False accept | the reviewer accepted (or predicted accept) where you rejected, or you reopened its accept → scope back to `shadow` at once; a confirmed prior turns `contested` (a contested prior hands nothing over) |
| Manual hand-over | allowed in any state for eligible items — it is your act; the preview shows each scope's agreement and sample count |

## Method and its limits

The decision step is adapted from Maier et al., "LLMs Reproduce Human
Purchase Intent via Semantic Similarity Elicitation of Likert Ratings"
(arXiv 2510.08338): direct ratings regress to the safe middle; free text mapped
by similarity to anchors reproduced human distributions, and conditioning on
who is answering was essential. That result is from a survey setting. It has
**not** been validated for review decisions; agreement tracked in shadow mode
is what earns trust here. Similarity: lexical cosine (content tokens +
bigrams, offline, deterministic) by default; the endpoint's embeddings when
`EMBEDDING_MODEL` is set. Bench (fake model, illustrative only):
`uv run pytest -m eval tests/eval/bench_reviewer.py -s`. Over many rounds
with simulated owners (fake model; what is code and what is the stand-in):
[learning.md](learning.md).

## API

| Endpoint | Shape |
|---|---|
| `GET /api/delegate/preview` | `{eligible:[{proposal_id,title,kind,task_kind,project,trust,agreement,samples}], ineligible_count, ineligible:[{proposal_id,title,kind,reason}], reviewer:{agreement,samples,trust}}` |
| `POST /api/delegate {proposal_ids?}` | omit = all eligible → `{resolved:[{proposal_id,decision,reason}], left:[{proposal_id,reason}]}` (audited tool `delegate.hand_over`) |
| `POST /api/proposals/{id}/reopen` | `{proposal, effects:{tasks, withdrawn_findings}}`; 409 when not reversible |
| `GET /api/reviewer` | `{agreement, samples, by_kind:[{kind,agreement,samples}], trust, scopes:[{kind,project,state,agreement,samples,weight,misses,demoted}], recent:[{proposal_id,title,kind,mode,predicted,actual,agreed,pmf,review,reason,created_at}]}` |
| `GET /api/home` | `done_today[].delegated`, `.reason`; `stats.reviewer {agreement,samples,by_kind}` |
