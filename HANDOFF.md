# Handoff — second-nature

For the next agent, working on the owner's laptop. Read `CLAUDE.md` (laws) first, then this.
State as of 2026-11-24. Everything below was built in one cloud session and pushed as a single commit on `main`.

## Run it

```sh
make dev          # db up (docker, else scripts/pg-local.sh) → migrate → seed → api :8000 + web :5173
make db-test && make test     # 491 tests, fake model, real Postgres
make e2e          # 7 browser tests (Playwright + real ffmpeg)
make sim          # learning simulation, ~6.5 min, fake model
make lint && (cd web && npm run lint && npm run build)
```

Demo logins in dev: `demo@example.com` (media studio) and `plumbing@example.com` (plumbing firm, `backend/engine/demo_plumbing.py`). If a dev database predates this commit, drop and re-create it
(`0001_initial.py` was edited in place several times; there are also `0002` and `0003`).

## Owner preferences (they are firm about these)

- Short replies, screenshots of real screens, no process noise.
- **Git:** `main` is one commit, authored and committed as `Andrew <76084590+whytrade@users.noreply.github.com>`, **no attribution trailers**. Amend + `--force-with-lease` while iterating. (Extra branches are now tolerated, but ask.)
- **Visual over text.** Cut words; show state with shape, badge and colour. Secondary info on hover. Nothing stated twice.
- **No letter/initial marks anywhere** (no "SL" badges, no A/B/C option boxes, no initials avatars).
- **Icons are "glass"** (the owner calls the style "glass" — never "gloss" or "glossy"): a solid body behind, a neutral frosted-glass pane in front, colour only in the body. All our own drawings in `web/src/components/glass/`. No icon packages.
- Never show an unavailable option struck through or disabled as decoration — if it can't be used, it is absent.
- Corners 8px cards / 6px controls (the owner asked for slightly rounder, 2026-11-24). Light + dark + system. No user-custom colours.
- Logo: the "echo bars" mark (variant 1). The owner rejected a leaf/plant mark.
- Colours: brighter and more vibrant than a muted palette; amber must never read brown.
- **No glow rings, side accent bars, or the same fact twice.** One mark per state. Keyboard focus shows only while the keyboard is in use.
- **Cost is not shown** on Home, project pages or tasks (the owner: it undercuts the point of the product). Usage belongs in Settings only.
- **Nothing takes over the screen, and no windows.** A task unfolds in place under its own row (or the card that names it), in the page's flow; click the row again to fold it. It only floats when neither is on screen.
- Home is one list of one-line items: an item unfolds in place when its title is clicked (questions and blockers start open). The explanation deck is the readiness test: what it is, the three pillars, how to start.
- The name shown is second-self; the wordmark is the one serif (Times, tight). All other text is Allo, bundled in `web/public/fonts` (OFL). Project decisions fold to one line like Home. Cost lines stay out of the project journal. README, docs and the repo itself still say second-nature.
- Onboarding: name only on a local install (`LOCAL_OWNER`, loopback, never in prod); then the person drops or pastes whatever they have on one surface (smart drop: files, folders, a repository folder or addresses become sources, a chat export is read; `docs/connections.md` → Smart drop), reads agent sessions on this machine, or writes a line in their own words. Code reads it into evidence (`backend/intake_ai/evidence.py`); with a model connected, guesses that cite it (what they do, 2–5 places to start with why, needs and limits; checked by `intake_ai/check.py`, failures dropped), read behind and shown on Home to take up, correct or set aside; Start on one asks the planner for a proposal. One start screen (name, model, work, any order; nothing a gate) and no questions on the way in. No fixed question and no stock questions. Known delivery context (`delivery.platform/format/captions`) still settles planner questions: confirmed = not asked, guessed = asked with a leaning. Second demo: `plumbing@example.com`.
- The intention: no pre-shipped workflows or stock offers. Where the person picks to start (or writes in their own words) becomes the first project and the planner's plan (which names what is missing when no linked tool can do a step, `payload.missing`); entering with nothing picked leaves Home empty. No model connected = no guesses, only the evidence and their own words. See "The intention" and "Earlier assistant use" in `docs/connections.md`.
- Storage: files live under `<PROJECT KEY>/sources|results/` (or `inbox/`), each with a fingerprint and origin; all reads and writes go through `backend/storage.py` (local only); `storage.*` tools; a read-only Files screen. See `docs/storage.md`.
- Lenses: a task may carry when (a day, a time range), where (a place) and who; the same work can then be looked at as a List, a week by day (Schedule) or by address (Places). A lens appears only where its data exists; each project remembers its own, the workspace sets Home's "In flight". No pre-shipped trade screens: the plumbing demo opens as a week because its work has days and places. `backend/engine/lenses.py`, `web/src/components/Lenses.tsx`, migration `0007_when_where`; see "Lenses" in `docs/decisions.md`.
- Connect: named access keys (read / read and write) open one agent door (`/api/agent/tools`, `/api/mcp`); gated effects never run from a key, they park for a person. Invite links and device links under Settings → People. See `docs/connections.md`.
- Wording: the reviewer "made your call first N%", never "agrees with you". Misses and guesses are gray outlines, not amber.
- Controls are glass (lit top edge, soft body) and state changes move: press-in springs, rows rise in.
- Two visual references the owner likes: a dense dark project tracker (rows = id, status ring, sentence title, right-aligned badges) and a calm charcoal dashboard (tone-separated panels, stat tiles, flat bar charts). Borrow traits; never copy or name them.

## What exists and is verified here

| Area | State |
|---|---|
| Tenant isolation (RLS, composite FKs), audited tool registry, auth | Built, tested |
| Decision-first tracking: plan → run → review → approve gates, worker, journal, Home strata | Built, tested, e2e |
| Compiled priors (derived vs confirmed, feed, compiler, decay, contested) | Built, tested, simulated |
| Skills: how a kind of job gets done here (facet `how`, `backend/priors/skills.py`, `backend/priors_ai/skills.py`): learned from finished runs a person accepted as first handed in, fenced into the runner's (and research's, planner's) prompt, recorded on the run; nothing to accept, never a gate; Settings → Priors "How things get done here" (read-only, remove) | Built, tested (fake model); **wording never run on a real model**; Priors section seen only with mocked rows; `make sim` not re-run |
| Reviewer (`backend/delegate_ai/`): shadows the owner's reviews, earns hand-over per kind × project, one wrong accept demotes it | Built, tested, simulated with a stand-in model |
| Policy (`backend/policy/`): one readable, versioned policy per org/project; human-written rules; markdown export | **Backend + API only — no UI** |
| Packs: core, media (real ffmpeg), research | Built, tested |
| Onboarding: one start screen (name, model, work; any order) → workspace; the read lands on Home; server-folder linking | Built, e2e |
| Settings: connections, priors, packs, people, workspace | Built |
| Linked tools (`backend/linked_tools.py`, Settings → Connections → Tools): plug in any Model Context Protocol server over HTTP; read-only tools run, every other tool stops for a person until a confirmed `auto_pass.tool.<name>` prior; changed tools ask again | Built, tested against an in-process server and our own `/api/mcp`; **never linked to a third-party server**; populated screen not looked at |
| Plan connections: run a vendor's own CLI signed in with the operator's plan (`backend/llm_cli/`) | Built; **never run against a real signed-in client** |
| Voice co-pilot (`backend/copilot_ai/`, `/api/copilot/route`, `/api/voice/*`, snooze, Home UI) | Built, e2e; **router never run on a real model** |
| Channels: web; Telegram and iMessage adapters | Adapters tested against fakes only |
| Sign-in links with link previews; email/chat delivery | Tested against fakes |
| Linked folders (Files → Link a folder; `backend/folder_links.py`, client `scripts/link.py`, `docs/connections.md`): a folder on another computer linked once; its files come in as `linked` files (changed = replaced, removed = marked gone, never mid-run), results accepted in review go back into `second-self results/` | Built, tested with the real client over HTTP on this machine (integration + e2e); **never run from a second computer or on Windows** |
| Docker (`Dockerfile`, compose `app` profile) | **Never built** (no daemon in the build environment); `docker compose config` passes |

## Learning simulation — what it showed (`docs/learning.md`, `docs/sim/*.svg`)

Six simulated owners, 60 rounds each, real API + worker + Postgres + ffmpeg, **stand-in model**.

| Owner | Human decisions per round, first third → last third | False accepts |
|---|---|---|
| steady | 2.75 → 0.05 | 0 |
| strict | 4.25 → 0.35 | 0 |
| drifter (changes behaviour at round 31) | 2.75 → 3.6 | 3, all in round 31; detected and corrected that round |
| noisy (15% contrary) | 4.2 → 1.8 | 0 |
| mixed projects | 5.5 → 1.4 | 0 |
| ruler (adds a written rule mid-run) | 5.0 → 3.4 | 0 |

- Nothing was ever auto-accepted before a confirmation, for any owner.
- The simulation found and fixed 11 real product bugs (list in the commit's `tests/integration/test_learning_fixes.py` and `docs/learning.md`).
- **Not proven:** anything about a real model's judgement. The stand-in reviewer only reads constraints written in phrases its parser understands. Run `SIM_REAL_LLM=1` (needs a key; never run so far).
- One assertion is `xfail`: after reject notes exist, the reviewer should *reject* similar items; today research cases map to *escalate* instead (safe, but not the intended agreement). See `tests/sim/test_learning.py`.
- `make sim` was not re-run after the last test-file edit (it passed 13/14 + the xfail on the run before).

## Not done — in rough priority order

1. **Home voice UI** — built (`web/src/lib/voice.ts`, Home, `ProposalItem`; `docs/voice.md`; e2e `test_spoken_remark_commits_after_the_undo_window`). Left: the router has only run on the fake model's lexical matcher, which mixes up similar items (it took the music-licence *blocker* for the *risk*); with server speech-to-text the mic is push-to-talk (one clip per toggle), not continuous.
   - Local model: drilled three with `scripts/voice_drill.py` (table in `docs/voice.md`). A 4B model at 4-bit (2.7 GB, `~/models/qwen3.5/`) gets 9/10 at ~1.5 s with `--reasoning off`; the owner's first pick (26B MoE, 8.7 GB, `~/models/inkling-2-mini/`) is as accurate but ~7.5 s here. `llama-server` is built from source at `~/.local/src/llama.cpp` (the packaged build is too old for the 26B's architecture). The demo workspace routes `copilot_ai` to `qwen3.5-4b@http://127.0.0.1:8090/v1` (new per-app endpoint route, `backend/llm.py`); when the server is not running the matcher answers. Nothing starts the model server automatically.
2. **Policy UI** — a Settings → Policy section (or replace Priors as the readable face): rules as sentences, pending amendments as diffs to merge, history, add/retire written rules, export. API in `docs/policy.md`.
3. **Glass icons, second pass.** Dark graphite is close to the reference. Light theme washes out (bell, camera, lightbulb, star lose separation). Bell and lightbulb have too little body behind the glass. At ≤18px icons fall back to a flat two-tone drawing, so most sidebar/card icons don't show the frosted effect — decide whether to raise sizes or improve the flat form.
4. **Demo data cleanup** (`backend/engine/demo.py`): the blocker and the risk both talk about the music licence; "Export captions file" and the vertical teaser clash with the captions question. Make every Needs-you item distinct and nameable in speech; avoid act words like "cleared" in titles.
5. **Home still shows 15 "need you"** on the demo data. It folds after five cards and the reviewer can take eligible reviews, but the count itself is large.
6. **Verify on a real machine:** plan CLIs with a real sign-in (one of them has no login-status command; one fails closed if a disabled feature is renamed), the newer-model `max_tokens` vs `max_completion_tokens` question in `backend/llm.py`, docker build and `docker compose --profile app up`, iMessage on macOS (needs Full Disk Access), SMTP and Telegram delivery, provider Test button against real endpoints.
7. **Migrations:** policy tables and several columns were added by editing `0001_initial.py` in place. Before anyone has a database worth keeping, that is fine; after that, add revisions.
8. **Small things:** `ruff format --check` would reformat ~20 files (lint itself is clean); `docs/architecture.md` lacks a `copilot_ai` row; README has no pillar entry for the reviewer or policy beyond a link; the mobile install-command row breaks mid-word; unused onboarding/priors/pack rules remain in `web/src/styles.css`.
9. **Brand names:** `CLAUDE.md` says none in code/UI/docs. The owner asked for the provider preset tiles to name the AI services, so those names appear in `backend/routers/connections.py`, `backend/llm_cli/`, the connect screen and `docs/connections.md`. Keep them to those places.

## Things the owner asked about that are still open questions

- "Accepting after a certain point" / "push through stuff" — read as the reviewer taking over reviews once trusted. Confirm with the owner.
- Whether automated use of a provider plan through its CLI is permitted is governed by each provider's terms; `docs/connections.md` says to check. Not asserted either way.
- The paper the reviewer's decision step adapts (free-text elicitation mapped by similarity to anchor statements) was validated on consumer surveys, not review decisions; `docs/reviewer.md` says so.

## Where things are

`docs/architecture.md` (map) · `docs/priors.md` · `docs/reviewer.md` · `docs/policy.md` · `docs/learning.md` · `docs/voice.md` · `docs/connections.md` · `docs/channels.md` · `docs/decisions.md` · `docs/packs.md`
Screens: `docs/screens/` (regenerate with `node scripts/screenshots.cjs` while `make dev` runs).
