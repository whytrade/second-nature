# Talk to the queue

Say what you decided about the items on Home ("the music track is fine, it's the client's own track"); a small, fast model routes each remark to an item and an act. It only directs: code validates every intent and commits through the same resolve door as a click.

> Status: built end to end (router, speech-to-text proxy, `via: "voice"`, "later", Home UI). Real small-model latency and accuracy are still unmeasured.

## On Home

| Piece | Behaviour |
|---|---|
| Mic (`v`) | absent when the browser cannot hear and the server has no speech endpoint. Browser recognition listens until toggled off; with server speech-to-text, the clip is sent when toggled off |
| Typed remark | a leading `>` in the New… input is routed as a remark |
| Transcript line | live words while listening, then the remark: bright when it matched an item, dim when it matched nothing |
| Item states | *heard* (amber: waits for "yes" — `needs_confirm`, an either/or, or confidence under 0.6) → *committing* (accent, 3.5 s ring) → *resolved*. The verb is replaced by what was heard, with the reason quoted; a question's option highlights |
| Undo | tap the ring, `z`, or say "undo" — before the window closes nothing has been written |
| Folded item | opens when a remark matches it |
| Later | one row under Needs you with a count; open it to bring an item back |
| Receipts | Done today: a spoken decision that finished a task carries a mic badge; one that finished none gets its own line with the reason |

## How it works

| Step | Where | Rule |
|---|---|---|
| Hear | browser recognition, or `POST /api/voice/transcribe` | server STT when `STT_BASE_URL` is set; audio held in memory for one request, never stored |
| Route | `POST /api/copilot/route` (`backend/copilot_ai/`) | items on screen (max 8 in the prompt; a folded item joins when named), tiny JSON answer; writes nothing but the usage row |
| Validate | `copilot_ai/agent.py` | item in context and pending, act allowed for its kind, option a real key; else dropped. Two items equally likely → both as low-confidence candidates |
| Fallback | `copilot_ai/lexical.py` | model down or garbage → deterministic matcher (also what the fake provider runs) |
| Commit | client, after an undo window | `POST /api/proposals/{id}/resolve {…, note, via: "voice"}` → `decided_via='voice'` |

## What voice may decide

| Act | Allowed for | Commits on its own? |
|---|---|---|
| accept | plan, change, scope, insight, risk, blocker, fact | yes, except below |
| reject | every kind (scope → not doing) | yes, except below |
| answer | questions, a listed option | yes |
| later | every kind (`POST /api/proposals/{id}/later`, hidden until 06:00 UTC next day) | yes: not a decision |
| hand_over | review/approve gates the reviewer is eligible for | yes |
| — | learned facts, tasks whose tool sends/spends/deletes/publishes, plans with edits | **never**: `needs_confirm: true` whatever the confidence |

A spoken decision is a person's decision: fed to the priors, and its note to the reviewer, exactly like a typed one.

## API

| Endpoint | Shape |
|---|---|
| `POST /api/copilot/route` | `{text, visible: id[], focus?, history?: [{proposal_id, action, option?}]}` → `{intents: [{proposal_id, kind, title, action, option, option_label, destination, note, confidence, heard, ambiguous, needs_confirm, why}], tokens, ms, source: model\|fallback\|none}` |
| `POST /api/proposals/{id}/resolve` | existing body + `via: "click"\|"voice"` |
| `POST /api/proposals/{id}/later` | `{until?: iso, back?: bool}` → proposal (`snoozed_until`) |
| `GET /api/voice/config` | `{server_stt, test_hooks}` (`test_hooks` only with `APP_ENV=test`) |
| `POST /api/voice/transcribe` | multipart `audio` → `{text}` |
| `GET /api/home` | adds `later[]`, `decided_today[]` (spoken receipts), `done_today[].voice`, `counts.later` |

## Running it locally

| Piece | How |
|---|---|
| Router model | any local OpenAI-compatible server serving a small GGUF model; Settings → Connections → Advanced: route app `copilot_ai` to it (planner/reviewer keep a stronger model). `ALLOW_LOCAL_LLM` admits localhost. `COPILOT_TIMEOUT_S` bounds a call (8 s) |
| Speech | a local OpenAI-compatible transcription server: `STT_BASE_URL`, `STT_MODEL`, optional `STT_API_KEY`, `STT_MAX_MB` |

## Privacy

Server STT keeps audio on your box. Without it, the browser's built-in recognition is used, which may send audio to the browser vendor's service.

## Measured here

Fake model: `/copilot/route` ~15–20 ms server / ~30–40 ms wall; a 6-item queue is ~170 tokens of queue context, ~390 prompt tokens in all (estimate: chars/4; the endpoint also appends the JSON schema).

Real local models, 2026-11-24, on a 16 GB Apple-silicon laptop, served by `llama-server` (`--jinja -c 4096 -ngl 99`) and drilled with `scripts/voice_drill.py` (scripted remarks over the demo queue, 8 items in the prompt). The remarks were written knowing the item titles, so read the scores as a comparison, not as accuracy in the wild.

| Model (file) | Setting | Right | Median | Slowest | Note |
|---|---|---|---|---|---|
| 4B, 4-bit (2.7 GB) | `--reasoning off` | 9/10 | 1.5 s | 2.1 s | the miss: "push that to tomorrow" on a review. ~48% memory free |
| 2B, 4-bit (1.3 GB) | `--reasoning off` | 6/10 | 1.1 s | 1.8 s | misses on multi-item and "decides nothing" remarks |
| 4B / 2B | defaults | 0/10 | 8.8 s / 4.3 s | 10.2 s / 5.4 s | reasons until `max_tokens` 320 runs out: thinking must be off |
| 26B mixture-of-experts, ~2.7-bit (8.7 GB) | defaults | 9/11 | 7.5 s | 13.8 s | reasons before every answer even with thinking "off" (7/11, 9.3 s); ~10% memory free |
| deterministic matcher alone | — | 9/10 | — | — | no model |

Through the app (`POST /api/copilot/route`, 4B): 1.5–1.9 s for a remark that decides something, 0.4 s for one that decides nothing — inside `COPILOT_TIMEOUT_S` (8 s) with room.

## Sending only the router to a local model

In Settings → Connections → Advanced, give `copilot_ai` the route `<model>@<base_url>`, e.g. `small@http://127.0.0.1:8090/v1`. That one app then calls that endpoint; every other app stays on the workspace's own connection (or the built-in fake). The host passes the same guard as any model endpoint (`ALLOW_LOCAL_LLM` for localhost) at save and again at use, and no stored or operator key is sent to it unless it is the endpoint that key was given for.
