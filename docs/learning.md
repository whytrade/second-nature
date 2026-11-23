# Does it learn? The simulation

`tests/sim/` drives the REAL system for 60 rounds per owner: HTTP API
(TestClient) + worker tick, Postgres with RLS, real tools (ffmpeg on the
bundled sample, the guarded fetch on locally served pages), the real priors
compiler, gates, trust state machine and reviewer. A **simulated owner** with a
hidden policy decides what lands in NEEDS YOU; the system is told nothing.
Run: `make sim` (pytest, marker `sim`, fake model) or
`uv run python -m tests.sim.run --owner strict --rounds 60 --seed 1`.
Output: `tests/sim/out/<owner>.json` (gitignored), `docs/sim/<owner>.svg`.

## What was simulated

| Owner | Hidden policy |
|---|---|
| `steady` | wants 720p (edits 1080 → 720 at the plan gate); accepts intact results |
| `strict` | judges results only: rejects height ≠ 720, crf > 26, research with < 2 sources, always with a note; fixes the args when a sent-back item returns |
| `drifter` | `steady` until round 31, then wants 480p and sends back delivery-notes chores |
| `noisy` | `steady` with 15% contrary decisions (items and facts) |
| `mixed` | 720p in Weekly social cuts, 1080p in Archive masters; crf ≤ 26 everywhere |
| `ruler` | never skips a review; at round 31 writes a `require` rule "Research needs at least two sources" |

Each round a teammate files 4 tasks for sign-off (a transcode asking 1080p/crf 28
most of the time, two chores, a research task with 1–3 sources); 8% of
transcode outputs are cut short on disk after the tool wrote them (fault
injection). Owners read the receipts of what was decided without them each
round: a wrong accept by the reviewer is reopened, a prior that auto-passed
something they now reject is forgotten.

## The numbers (seed 1, 60 rounds, fake model)

Human decisions and edits per round (mean of the first and last 20 rounds),
reviewer agreement over all shadow predictions, items accepted without the
person, wrong accepts/rejects by the oracle (the owner's noise-free policy).

| owner | dec first⅓ | dec last⅓ | edits first⅓ | edits last⅓ | agree | auto | false acc | false rej | facts | contested | demoted |
|---|---|---|---|---|---|---|---|---|---|---|---|
| steady | 2.75 | 0.05 | 0.15 | 0.0 | 0.68 | 438 | 0 | 0 | 11 | 0 | 0 |
| strict | 4.25 | 0.35 | 0.2 | 0.0 | 0.76 | 417 | 0 | 0 | 11 | 0 | 0 |
| drifter | 2.75 | 3.6 | 0.15 | 0.0 | 0.51 | 364 | 3 (all round 31) | 0 | 16 | 3 | 1 |
| noisy | 4.2 | 1.8 | 0.35 | 0.05 | 0.77 | 347 | 0 | 0 | 13 | 0 | 0 |
| mixed | 5.5 | 1.4 | 0.3 | 0.0 | 0.24 | 366 | 0 | 0 | 15 | 0 | 0 |
| ruler | 5.0 | 3.4 | 0.15 | 0.0 | 0.14 | 311 | 0 | 0 | 22 | 0 | 0 |

| Assertion (`tests/sim/test_learning.py`) | Result |
|---|---|
| (1) steady last⅓ ≤ 50% of first⅓ | 0.05 vs 2.75 |
| (2) no auto-decision before a confirm / by an unconfirmed prior, every owner | 0 / 0 |
| (3) wrong-accept rate after confirm ≤ 5% (steady, strict) | 0.0, 0.0 |
| (4) drifter: detected ≤ 3 rounds after the switch, ≤ 6 wrong accepts, re-converges | switch 31: 3 wrong accepts in round 31 (skipped plan at 720, reviewer accept, skipped chore review), reviewer demoted + prior contested in round 31; 480 confirmed round 34; reviewer re-confirmed before the end |
| (5) noise: no fact the noise-free owner never gets; no contrary arg | holds (before the replace fixes: "height = 480, 3 of 3") |
| (6) mixed: no cross-project pass; WSC chores skipped, ARC chores never; org crf 24 shapes both | holds; heights learned per project (720 / 1080) |
| (7) reject notes change predictions | accept predictions on would-be-rejected items 2/2 before notes → 1/17 after (passes); reject-agreement 0/2 → 7/17 (xfail: research echoes map to escalate) |
| (B) `require` rule | thin research auto-accepted 4 before the rule, 0 from the round it was written |

Drifter's last third stays high (3.6): it sends back every delivery-notes chore
and nothing can learn a reject pattern for free text (chores have nothing the
reviewer can check, so they always escalate).

## What the numbers show, and what they do not

| | |
|---|---|
| Shown (code) | derived never gates (0 auto-decisions before a confirm, 0 by an unconfirmed prior, all owners); confirmed gate priors and confirmed hard args cut the person's decisions; a drift is caught by reopen → reviewer demotion → contested prior, and by the arg prior being contested and switched; scope holds (a project's rule never passes another project's item); noise does not mint contrary priors; a `require` rule stops thin research being auto-accepted from the round it is written |
| From the stand-in | reviewer agreement, hand-overs and "notes change predictions" come from `delegate_ai/fake.py`: it reads only the profile (rules, reject notes, confirmed preferences) and the evidence, and echoes a measurable constraint the owner WROTE ("height must be 720", "at least 2 sources") when the evidence breaks it. Notes the parser cannot read teach it nothing |
| Not shown | whether a real model writes reviews the similarity mapping reads correctly; agreement levels a real model reaches; behaviour on free-form notes; cost (token counts are the fake's estimates); decay (60 rounds run in minutes: 30-day half-lives never bite); owners who do not read receipts |

Opt-in real reviewer: `SIM_REAL_LLM=1` (+ `EVAL_LLM_BASE_URL` / `_API_KEY` /
`_MODEL`) routes only `delegate_ai` to the endpoint; the CLI prints the
estimated call count and refuses above `SIM_MAX_CALLS` (200). Never under pytest.

## Bugs it found (fixed, each with a regression test in `tests/integration/test_learning_fixes.py` or `tests/unit/`)

| Bug | Effect seen |
|---|---|
| `gate_policy: {"plan": true}` on a person's task gave no plan gate | work filed for sign-off started unseen |
| hard priors reached only the planner, not a task's plan gate | the owner edited 1080 → 720 forever |
| a plan gate auto-passed by a confirmed prior ran the OLD args (stale task row) | every cut ran at 1080; the reviewer's height check caught all of them |
| a sent-back tool task re-ran identical args | reject → identical result → reject loop |
| a re-plan after a send-back counted the task twice | strict's 720 never reached the support ratio |
| replaced votes missed rows created later / read the gate's re-proposed args as the earlier vote | noise alone raised "Transcode height = 480 (3 of 3)" |
| arg corrections were org-only | a per-project value (720 here, 1080 there) could never be learned |
| a declined fact came back after 3 fresh decisions; a declined reviewer fact on the next compile | nagging every 2 rounds; now 2×, 4×, 8× the evidence |
| skipped research review left research_ai's insight pending | NEEDS YOU never emptied; finding never saved |
| a plan-gate edit kept the old value in the title | "Transcode cut 5 to 1080p — 1280×720" |
| reviewer context listed every project's confirmed preferences | another project's rule read as this one's |
| SSR: near-zero-similarity anchor sets voted as loudly as matching ones; owner notes mixed into every set | "This is right… ship it" mapped to reject |

One expectation was changed, not weakened: "no fact contradicts the owner's
policy" was unsound, because facts like "Skip the review gate for ops tasks"
come from the owner's real behaviour (it does accept every intact result) and
are offered to the noise-free owner too, who declines them. The test is now
differential: noise must not produce a fact the noise-free owner (same work,
same seed) is never offered, and no learned arg carries a contrary value.
