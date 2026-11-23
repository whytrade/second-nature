# <img src="docs/logo.svg" alt="" width="32" height="32" align="absmiddle"> second-nature

**The harness that learns how you work.** Self-hosted agents on Postgres, any OpenAI-compatible LLM, and a human gate in front of every write.

<p align="center"><img src="docs/hero.svg" alt="Any LLM endpoint, the harness (AI apps, proposals, human gate, audited tools, Postgres with row-level security), web front end and channels" width="100%"></p>

### Compiled priors
<img src="docs/priors.svg" alt="Compiled priors loop" width="100%">

Your edits become derived facts with provenance. Nothing counts until you Confirm it. → [docs/priors.md](docs/priors.md)

### Decision-first tracking
<img src="docs/decisions.svg" alt="Decision-first tracking" width="100%">

One tree, stages as gates, one home screen of decisions. Attention does not scale with task count. → [docs/decisions.md](docs/decisions.md)

### The reviewer and your policy
A reviewer shadows your review decisions, earns hand-over per task kind and project, and drops back to predicting after one wrong accept. What it has learned, plus rules you write, is one readable, versioned policy. → [docs/reviewer.md](docs/reviewer.md) · [docs/policy.md](docs/policy.md) · [docs/learning.md](docs/learning.md)

### Capability packs
<img src="docs/packs.svg" alt="Capability packs" width="100%">

Tell it what you do; it suggests packs; Confirm installs typed, audited tools. → [docs/packs.md](docs/packs.md)

## Start

**Give this repository to your agent** and say "set this up for me". It follows
[SETUP.md](SETUP.md): it asks where it should run (this computer, this network, or a server),
starts it, and checks that it answers.

By hand, on this computer: `make start`. It names anything missing, then prints the address
to open. Only this computer opens it until you pick **This network** in Settings → Where it
runs. A server: [SETUP.md](SETUP.md#4-a-server).

**Developers:** `make dev` (needs `uv`, Node, and Postgres 16 by docker or locally): demo
seed, then the API on :8000 and the web app on :5173 with hot reload. Sign in on the computer
running it as `demo@example.com` (a small media studio) or `plumbing@example.com` (a small
plumbing firm); neither sees the other's data. The model defaults to a deterministic fake.
`LAN=1 make dev` opens the web app to your network. Media in the seed is skipped when ffmpeg
is missing. A private workspace of your own: a `run()` in `backend/local_demo.py` (gitignored).

<details><summary><b>Configuration / LLM endpoint</b></summary>

For developers and servers (a person's own install needs none): copy `.env.example` to `.env`. Every value has a working default.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://sn:sn@localhost:5432/second_nature` | dev database |
| `TEST_DATABASE_URL` | `…:5433/second_nature_test` | test database |
| `LLM_PROVIDER` | `fake` | `fake` (deterministic, offline) or `openai_compat` |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | empty | any OpenAI-compatible endpoint with an API key |
| `APP_ENV` | `prod` (`make dev` sets `dev`, `make start` sets `local`) | `dev` / `test` / `local` / `prod`. dev/test: dev-login (loopback only) and instant signup. local: a person's own install, name-only start on this computer and none of dev's shortcuts. prod (a server): signup waits for the emailed magic link |
| `ALLOW_LOCAL_LLM` | on in dev/test/local, off in prod | let a tenant's base URL point at loopback/private hosts (local model servers) |
| `LOCAL_OWNER` | on in dev/test/local, never in prod | name-only start: someone on this machine (loopback, not behind a forwarding proxy) creates the workspace with a name alone; the sign-in address is generated. `0` = always ask for an email. In prod signup always needs an email |
| `ALLOW_PLAN_CLI` | on in dev/test/local, off in prod | let the workspace owner run models through a vendor's official CLI signed in with their own plan on the server's machine (tools disabled, text in/out); Log in on the connect step sets the client up in `DATA_DIR/clients/` when missing and runs its own sign-in |
| `PLAN_CLI_TIMEOUT` | `180` | seconds one plan-CLI call may take |
| `DATA_DIR` | `./data` if it already holds files, else `~/Library/Application Support/second-self` (macOS) / `~/.local/share/second-self` | where files are kept, one folder per workspace, plus `reach` (This computer / This network). To move it, one line in `.env`: `DATA_DIR=/path/you/choose`. `make dev` prints where it is; nothing in it is served, watched or linted |
| `WORKER_INLINE` | `1` | run the worker loop inside the API process |
| `WORKER_CONCURRENCY` | `3` | tasks the worker runs at once, each on its own connection; steps of one plan still go one at a time, in order. A run cut off by a restart starts again once on its own; cut off again, it stops with a blocker |
| `STALE_MINUTES` | `10` | minutes without a checkpoint before a task shows stale |
| `BIND_HOST` | `127.0.0.1` | where the API listens. `make start` listens on every address and lets in only this computer until its owner picks This network in the app (`backend/reach.py`) |
| `PORT` | `8000` | the port `make start` serves on |
| `LAN` (`make dev` only) | off | `LAN=1 make dev`: the web dev server listens on your network (IPv4 and IPv6) and links use this machine's network name (`http://<name>.local:5173`, else its address). The API stays on loopback behind the web server; dev login, the name-only start, opening a workspace from the list and instant signup stay this-machine-only (`docs/connections.md`) |
| `PUBLIC_URL` | `http://localhost:5173` under `make dev`; under `make start` it follows Where it runs | base URL for magic links (opening one shows a Sign in button; the POST signs in), join links and the agent address (`<PUBLIC_URL>/api/mcp`); a server sets its https address |
| `INVITE_TTL_DAYS` | `7` | how long an owner's invite link for a new member stays usable (single use) |
| `DEVICE_LINK_TTL_MINUTES` | `15` | how long a person's own link for another device stays usable (single use) |

A tenant can override provider, base URL, per-app models and prices in Settings; its key is then stored per tenant and never returned by any API. Models connect either through an OpenAI-compatible endpoint with an API key, or through a vendor's official CLI signed in with the operator's plan (see `docs/connections.md`); per-app routes may mix the two. The server's `LLM_API_KEY` is only ever sent to `LLM_BASE_URL`: a tenant with its own base URL needs its own key.
</details>

<details><summary><b>Tests</b></summary>

| Command | What |
|---|---|
| `make db-test` | test Postgres on :5433 (`docker compose --profile test`, else local) |
| `make test` | `uv run pytest -q` — unit + integration (e2e and eval deselected), always `LLM_PROVIDER=fake` |
| `make lint` | `uv run ruff check .` (web: `cd web && npm run lint`) |
| `make e2e` | real stack in a browser: own db on :5433, API + vite, real ffmpeg (`pytest -m e2e`) |
| `pytest -m eval` | priors bench (lift / harm / token overhead); real model only with `RUN_EVALS=1` |
</details>

<details><summary><b>Repo layout</b></summary>

| Path | What |
|---|---|
| `backend/` | FastAPI app: `config`, `db`, `session`, `auth`, `llm`, `worker`, `seed` |
| `backend/routers/` | HTTP API under `/api`, auto-included |
| `backend/tools/` | typed tool registry + audited `call` |
| `backend/engine/` | projects, tasks, proposals, gates, journal, home |
| `backend/priors/` | diff, feed, store, resolve, confirm door, render, decay |
| `backend/*_ai/` | AI apps (planner, priors compiler, research, runner) |
| `backend/packs/`, `packs/` | pack loader; `core`, `media`, `research` |
| `backend/channels/` | channel adapters |
| `alembic/` | migrations |
| `web/` | React + Vite front end |
| `tests/` | unit, integration, e2e, eval |

More: [architecture](docs/architecture.md).
</details>

<details><summary><b>Safety model</b></summary>

| Rule | How |
|---|---|
| Tenant isolation | Postgres row-level security on every business table; tenant comes from the session, never a parameter |
| A model never writes | AI apps return proposals; a human accepts; then the audited tool layer writes |
| Every tool call is logged | `tool_call_log`, append-only, same transaction |
| Risky effects | `send` / `spend` / `delete` / `publish` always need a human unless a **confirmed** prior covers that exact tool |
| Derived priors | never gate a risky effect, never auto-pass a gate |
| Fetched content | treated as untrusted; private IPs blocked |
| Network exposure | `make start`: this computer only until its owner picks This network (local network only); a server: TLS in front, sign-in by email |
</details>

<details><summary><b>Front doors</b></summary>

| Door | Status |
|---|---|
| Web app | default; polls every 3s |
| Web channel | `POST /api/channels/web/inbound` |
| Telegram | optional adapter, off unless a token is configured |

See [docs/channels.md](docs/channels.md).
</details>

<details><summary><b>Licence</b></summary>

MIT — see [LICENSE](LICENSE).
</details>
