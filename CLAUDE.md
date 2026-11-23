# CLAUDE.md

second-nature is a self-hosted agent harness: Postgres system of record, typed audited tools, AI apps, a React front end.
Models connect through an OpenAI-compatible endpoint with an API key, or through a vendor's official CLI signed in with the operator's plan (operator-enabled `ALLOW_PLAN_CLI`, owner-only, tools disabled, text in/out; `backend/llm_cli/`). Differentiators: compiled priors and decision-first tracking.
Read `docs/architecture.md` before structural changes.

## Laws
- **Tenant isolation is structural.** Every business table: `tenant_id NOT NULL`, `apply_tenant_rls()`, `UNIQUE(tenant_id,id)`, composite FKs `(tenant_id, x_id)`. Tenant comes from the session (`tenant_conn(session)`), never a function/HTTP/tool parameter. `admin_conn()` only for migrations, seed, auth lookup, provisioning, worker find-work.
- **Propose-then-apply.** A model never writes. AI apps create proposals; a human resolves; only `tools.call` writes (audited).
- **One folder per AI app** (`backend/<name>_ai/`) on shared `backend/llm.py`. Tests use the fake provider; never make real LLM calls in tests.
- **Priors two-column rule.** `derived_value` is compiler-owned; `confirmed_value` is written ONLY by `backend/priors/confirm.py`.
- **Derived priors never gate** send/spend/delete/publish or auto-pass a human gate. Gates use `resolve_confirmed` only.
- **Delegation is explicit:** the delegate only decides review gates a human handed over or a confirmed prior covers; never questions, blockers, facts, or risky effects.
- **Policy rules are written by humans;** models propose amendments as fact proposals; `require` rules can only make the system ask more, never less.
- **Interface:** one verb per item; labels are facts, never self-praise; attention must not scale with task count.
- **No streaming.** The web app polls.
- No brand or product names in code, UI or docs.

## Map
`backend/` (config, db, session, auth, llm, worker, seed) · `backend/routers/` (auto-included under `/api`) · `backend/tools/` · `backend/engine/` · `backend/priors/` · `backend/policy/` · `backend/*_ai/` · `backend/packs/` + `packs/` · `backend/channels/` · `alembic/` · `web/` · `tests/{unit,integration,e2e,sim}`

## Commands
| | |
|---|---|
| dev | `make dev` (db → migrate → seed → api :8000 + web :5173; sets `APP_ENV=dev` — the app itself defaults to `prod`) |
| test | `make db-test && make test` |
| lint | `make lint`; web: `cd web && npm run lint` |
| migrate | `make migrate` |
| e2e | `make e2e` |
| sim | `make sim` (learning simulation, fake model; `uv run python -m tests.sim.run --owner strict --rounds 60`) |

## Add a table
- Add it to a new alembic revision; `tenant_id uuid NOT NULL`, `UNIQUE(tenant_id,id)`.
- Composite FKs to tenant tables; call `apply_tenant_rls()`.
- Grant `app_user` only what it needs (append-only → INSERT/SELECT).
- Extend `tests/integration/test_rls.py` to prove cross-tenant reads fail.

## Add a tool
- `@tool(name=, description=, effect=, pack=)` with pydantic in/out models, in `backend/tools/` or `packs/<key>/tools.py`.
- Take `conn, session, ctx`; never a tenant id argument.
- Set `effect` honestly; send/spend/delete/publish will be gated.
- Test through `tools.call` and assert the `tool_call_log` row.

## Add an AI app
- `backend/<name>_ai/` with `agent.py`, `prompt/`, `fake.py`.
- Call `get_llm("<name>", conn)`; record usage with `record_usage`.
- Return proposals via `engine.create_proposal`; never write directly.
- Register the deterministic fake handler; test with it.

## Add a pack
- `packs/<key>/` with `pack.toml`, `SKILL.md`, `tools.py`.
- List `capabilities` keywords and `system_deps`.
- Ship a tiny sample if tools need input; test with real local deps, skip if missing.

## Git
Ask the owner. History on main is kept as a single commit unless told otherwise. No attribution trailers.
