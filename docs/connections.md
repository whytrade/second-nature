# Connections, files and folders

Settings → Connections holds the model, your own agents' keys, where the harness
runs and its channels. Settings → People holds the links that bring in another
person or another device.
Onboarding reuses the model piece; its core gesture is dropping (smart drop,
below): files, folders, repositories, their addresses or a chat export on one
surface, nothing to choose. Files → **Add** opens the same surface; from there a
folder on another computer can be kept in step with the workspace, both ways.

## Model: an API key, or your plan

Two ways in, shown as two tabs. Nothing that can't be used is drawn: with
`ALLOW_PLAN_CLI` off (or for anyone but the owner) the plan tab does not exist.

**Connected**, the model is one row: the provider's mark and name, the plan
the person is on as their client's own login check reports it (else nothing;
"API key" for a key; a server of your own by its host), and the model as a
short picker that saves at once. **Change** opens the full connection in
place; Cancel goes back to what was connected.

**API key.** One field: paste the key. The server says whose it is
(`POST /settings/llm/key`, `backend/model_pick.py`): by its shape where only
one provider's keys look like that, otherwise by asking the candidates' own
model lists with it (server side, in parallel, only the list's own endpoints,
never a list that answers without a key). It lists the models that key can use
(not embeddings, audio, image, moderation or fine-tune snapshots) and picks
one by rule, never from a fixed id: per provider, family patterns strongest
first, then within a family the provider's own "latest" alias, stable before
preview, highest version, newest. The person can change it from a handful of
choices, or all of them with a filter. One tiny call then checks it (no Test
button) and says plainly why not: wrong key, no credit, cannot reach, busy,
no such model. No key yet: a provider's mark gives "Get a key" (and, for the
one with a sign-in for apps, Log in). A server of your own — any
OpenAI-compatible URL, or one on this machine — is offered only in Settings →
Connections, behind one quiet entry, "Local model", with a URL and a typed
model; the start screen does not show it. The rules are data beside the
provider list (`keys`, `list`, `pick`, `MODEL_SKIP`), the one place the code
names hosted AI services (`backend/routers/connections.py`, `PROVIDERS`; their
CLIs in `backend/llm_cli/`). The key is never returned or logged, and a saved
key is dropped when the endpoint changes without a new one:

| Tile | Base URL | Key |
|---|---|---|
| Any endpoint | yours (`https://host/v1`) | yours |
| Local server | `http://localhost:11434/v1` (editable) | none; needs `ALLOW_LOCAL_LLM=1` outside dev |
| OpenRouter | `https://openrouter.ai/api/v1` | API key (or its Log in on the plan tab, below) |
| OpenAI | `https://api.openai.com/v1` | API key |
| Anthropic | `https://api.anthropic.com/v1/` (OpenAI-compatible layer) | API key |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | API key |

**Your plan.** The harness never reads, copies or stores a plan's credentials.
It runs the vendor's own official command-line client, signed in on this
machine, in its headless mode: one request → one subprocess → one answer
(`llm.CliProvider`, `backend/llm_cli/`). Whether automated use is permitted
under a given plan is governed by that vendor's terms, which the operator
should check.

On screen each plan is one row: its name and one control. Not signed in →
**Log in**; signed in → the plan the account is on, when the client's own
login check reports one (read from that same check's output, cached with it;
never guessed, never an account detail), and a quiet "Signed in" (the row is
then a choice). No
commands, versions, model box or Test button; the page polls, nothing streams.
Rows: Anthropic, OpenAI, Google Gemini, xAI Grok (CLIs, below) and OpenRouter.

**OpenRouter's row** is not a CLI: its Log in is the provider's own OAuth PKCE
sign-in for apps (`backend/key_signin.py`), which issues the person a key.
Same gate and same rule as the plan rows (owner, `ALLOW_PLAN_CLI`, from this
machine). Log in → a random `state` and PKCE verifier kept in memory, bound to
the session that pressed it (tenant, user, a hash of its session token),
single use, 10 min → the browser goes to `https://openrouter.ai/auth` with
`code_challenge` (S256), `state` and the callback
`PUBLIC_URL/api/settings/plans/openrouter/callback` → the code is exchanged
(`POST https://openrouter.ai/api/v1/auth/keys`, no redirects followed) → the
key is stored exactly like a pasted one (`secrets.llm_api_key`, never returned
or logged), the workspace runs on the OpenAI-compatible endpoint
`https://openrouter.ai/api/v1` with the first of a short preference list the
endpoint lists (else its first model), and the browser goes back to
Connections (or onboarding). The row says "Signed in" while the workspace runs
on that endpoint with a stored key. The model is changed in Settings only (API
key tab). A sign-in that was used, expired or started by another session
changes nothing. The authorization code arrives in the callback's query
string, so a server access log may record it; it is single use and worthless
without the verifier, which never leaves the server. Tests fake both calls.

- **Log in** (`POST /settings/plans/{key}/login`, `backend/llm_cli/login.py`)
  runs one background job per client, at most one at a time:
  1. *Set up*, only when the client is missing: the vendor's own package into
     a folder the app owns, `npm install --prefix DATA_DIR/clients/<key>
     <package>` — constant argv, the official registry (the person's own npm
     settings are not read), the allowlisted environment, 15 min; nothing
     global, no sudo. The client is then found there as well as on PATH. No
     package runner on the machine → one plain line, no command.
  2. *Sign in*: the client's own sign-in command (constant argv, the same
     allowlisted environment as every call, an empty temporary folder, stdin
     held open and empty, 5 min). It opens this machine's browser on the
     vendor's own sign-in page; the harness never sees a password or token.
     Its output is never shown: a sign-in link it prints (when no browser
     opened) is offered as "Open sign-in" only when it is https on that
     vendor's known sign-in host; anything else is dropped. While it waits,
     the client's local login check runs every 4 s. A client with no sign-in
     command signs in on its first call (step 3, with the 5-minute limit).
  3. *Check*: once signed in, ONE tiny real call through the hardened call
     path with the strongest listed model. Answered → "Signed in", and the
     workspace that pressed Log in is switched to that plan with that model
     (recorded as `connection_test`, plan, cost 0); not → "Signed in, but it
     isn't answering yet" with Try again. Once per sign-in, never per poll.

  The job's process group is killed at its time limit, or when nobody has
  polled for 90 s. Only from the machine the server runs on
  (`auth.is_this_machine`, the rule the name-only start uses); elsewhere the
  row says to log in on that computer and the link is never sent. The model is
  chosen for the person; Settings has a quiet control to change it.
- **Rows** (`GET /settings/plans` → `{here, plans: [{key, provider, state,
  link, models}]}`, also each lab tile's `cli` on `/settings/providers`):
  `state` is signed_in · log_in · setting_up · signing_in · checking ·
  not_answering · cannot_set_up · set_up_failed, from the clients' local login
  checks (cached 30 s) and any sign-in under way. No model call.
- **Operator-enabled, owner-only.** A CLI login belongs to the machine's
  operator, not to a tenant. `ALLOW_PLAN_CLI` (unset: on in dev/test/local, off in
  prod) gates it; only the workspace owner can use it (`403` otherwise, at
  `PUT /settings/llm`, `POST /settings/llm/test`, `POST /onboarding/key`,
  `/settings/plans`).
- **Text in, text out.** The CLI's tools/permissions are off (flags below), it
  runs in an empty temporary directory (control files live in a sibling
  directory), the prompt goes on **stdin** (never argv), list args, no shell, a
  hard timeout (`PLAN_CLI_TIMEOUT`, 180 s; Test: 90 s), stdout capped at 2 MB,
  and the child sees an **allowlisted environment** only: HOME, PATH, locale,
  XDG dirs, proxy/CA variables and the CLI's own config dir
  (`CLAUDE_CONFIG_DIR` · `CODEX_HOME` · `GEMINI_CLI_HOME`; none for `grok`). Never
  `DATABASE_URL`, `LLM_API_KEY`, vendor API-key variables or any other secret.
  Errors are mapped to one line with anything token-like redacted; a signed-out
  or missing CLI says to Log in under Settings → Connections.
- **JSON mode** asks for JSON in the prompt, then reads the CLI's own envelope,
  then the first balanced JSON object in the text; one bounded retry.
- **Spend.** Tokens as the CLI reports them (estimated when it doesn't);
  `llm_calls.billing = 'plan'`, `cost_micros = 0`, so spend charts never count
  the plan. Tool calling (`complete_with_tools`) is refused: nothing calls it.
- **Detection** (server side, `llm_cli.detect`, cached 30 s): `shutil.which`
  (PATH, then the app's own folder) + `--version` + the CLI's local login
  check. `signed_in: null` = the CLI has no local check; such a client counts
  as signed in once a real call answered in this process.
- **Routing.** `settings.llm = {provider: "cli", cli: "<key>", default_model?}`;
  `apps.<name>` may be `cli:<key>[:model]`, `<model>@<base_url>` (that one app on another OpenAI-compatible endpoint, e.g. a local server; no key is sent unless it is that key's own endpoint) or an API model id, so the planner can
  run on a plan and the reviewer on an API key.
- In docker nobody is on the server's machine to sign in, so the rows say to
  log in on that computer unless the operator mounts a signed-in client
  (binary + its config dir) into the container.

What each CLI runs. "help" = read from the CLI's `--help` (versions shown);
"stand-in" = the full command was run against a local endpoint that answered
canned text and recorded the request — never a real model (no sign-in was
available here):

| Tile | Command line (prompt on stdin) | Verified | Assumed |
|---|---|---|---|
| Anthropic · `claude` 2.1.330 | `claude -p --output-format json --tools "" --permission-mode dontAsk --permission-prompts none --restricted --strict-mcp-config --no-session-persistence --disable-slash-commands --system-prompt <constant> [--model M]`; login: `claude auth status --json` → `loggedIn`; sign-in: `claude auth login` | flags (help); stdin delivery, zero tools in the request, the result envelope `type/subtype/is_error/result/usage/modelUsage` (stand-in); `auth status` output (run) | the signed-out error text ("Not logged in · Please run /login", from the binary's strings); behaviour on a real plan login. Not `--bare`: it refuses plan sign-in. `auth login` (never run here): opens the browser, waits for its callback with stdin open and empty, exits 0 once signed in, prints its link on one of `login_hosts` |
| OpenAI · `codex` 0.171.0 | `codex exec --json --color never --strict-config --ignore-user-config --ignore-rules --ephemeral --skip-git-repo-check -s read-only -c approval_policy="never" -c web_search="disabled" --disable shell_tool,unified_exec,apps,plugins,hooks,browser_use,browser_use_external,in_app_browser,computer_use,image_generation,view_image,tool_suggest,skill_mcp_dependency_install,multi_agent,goals,sleep_tool (one `--disable` each) -C <empty dir> -o <ctl>/last-message.txt [-m M] -`; login: `codex login status` (exit 0 / exit 1 "Not logged in", run); sign-in: `codex login` | flags (help); config keys + feature names (accepted by `--strict-config`, listed by `features list`); stdin, `-o` file, JSONL `item.completed`/`turn.completed.usage` (stand-in); the request kept one tool, `request_user_input`, which cannot act | `turn.failed` shape; that a 401 means signed out. `--strict-config` makes an unknown feature name on another version a hard error — fail closed, not silently weaker. `login` (never run here): the browser sign-in by default, exits 0 once signed in, its link on `login_hosts` |
| Google Gemini · `gemini` 0.70.0 | `gemini -p "Answer the request above." -o json --skip-trust --approval-mode default --admin-policy <ctl>/deny-all.toml -e none [-m M]` with a deny-everything policy (`toolName = "*"`, MCP too) | flags (help); `-p` is appended to stdin, `--skip-trust` needed headless, policy format, `GEMINI_CLI_NO_RELAUNCH` (bundled source); stdin, zero tool declarations, `{response, stats.models.*.tokens}`, error JSON + exit 41 on auth (stand-in) | `-e none` = no extensions (accepted, not observed). No login-status or sign-in command: Log in runs one call with `GOOGLE_GENAI_USE_GCA=true` (its account sign-in when none is chosen in its own settings); that a signed-out client then opens the browser and waits, headless (never run here). No sign-in link is offered |
| xAI Grok · `grok` (npm `@xai-official/grok`) | `grok -p "Answer the request given on standard input." --output-format plain --tools "" --permission-mode dontAsk --sandbox strict --no-subagents --no-memory --disable-web-search --no-plan --max-turns 1 --system-prompt-override <constant> --cwd <empty dir> --no-auto-update --no-alt-screen [-m M]`; version: `grok version`; sign-in: `grok login` | flags, `grok login`, the npm package (vendor docs, 25 Nov 2026, never run here; the package is published by the vendor) | **That it reads the request from stdin**: the docs give the prompt only as the `-p` argument. The request never goes on argv; Log in's check sends a random code on stdin only and counts as an answer only when the code comes back (`Adapter.stdin_unverified`), else "isn't answering yet". The documented stdin path is `grok agent stdio` (a JSON-RPC protocol), not used. Also assumed: `--tools ""` = no built-in tools, the signed-out error text, plain output, `login_hosts`. No login-status command: signed in once `grok login` exits 0 and a call answers. Its own config (`~/.grok/`: allow rules, MCP servers, an API key in its config) still applies; headless sessions are kept in `~/.grok/sessions` |

Tests never reach a real CLI: under `APP_ENV=test` no CLI is found unless a test
points `llm_cli.search_path` at the fake (`tests/plan_cli_fake.py`), which
mimics the shapes above, including sign-in and the package runner (under
`APP_ENV=test` no package runner is found either).

**Check** (`POST /api/settings/llm/test {base_url?, model?, api_key?} | {cli, model?}`
→ `{ok, model, latency_ms, error?, reason?}`) makes one 8-token completion,
shaped like the app's own calls (owner only, at most 30 a minute per person).
The API-key way makes it by itself once a key and a model are in, and again
when the model changes; never on a page just opened (a plan: Log in checks it
once; `{cli}` stays for API callers). `reason` is the plain cause of a failure
(wrong_key · no_credit · busy · no_model · down · unreachable · other). It may
test unsaved values; a stored key is only sent to the endpoint it was saved
for. The call is recorded in `llm_calls` as `connection_test`. Recognising a
key (`/settings/llm/key`, at most 20 a minute per person) lists models only,
never a model call. Tests swap in a mocked transport; under `APP_ENV=test`
without one neither calls out.

## Your agent

An outside agent you already use can work in this workspace through its tools,
instead of you clicking. Settings → Connections → **Your agents**:

1. Name a key, pick **Read** or **Read and write**, press Create key.
2. Copy the key (shown this once; only its SHA-256 is stored) and the address,
   or **Config**: both in the tool-server settings most agents read.
3. Point the agent at the address with the key as a bearer token.

The key acts as you, in your workspace only. The list shows each key's name,
scope and last use; Revoke stops it at once. A key opens only the agent door
below: it is not a sign-in, cannot make keys or join links, and cannot use the
rest of the API.

| | Read key | Read and write key |
|---|---|---|
| tools that read (`storage.list`, `storage.verify`, `files.list`, `workspace.read`, …) | runs | runs |
| ordinary tools that write (`storage.move`, `storage.adopt`, `files.save`, `notes.create`, `media.transcode`, …) | refused | runs; the audit row names the key |
| tools that send, spend, delete or publish | refused | **never run**: the call becomes a request for you (below) |
| a person's decisions: every writing tool under `tasks.`, `priors.`, `policy.`, `delegate.` | refused | refused |

**What always needs a person.** A call to a tool that sends, spends, deletes or
publishes is not executed. It becomes a one-off task whose spec is that tool
call, parked at the run gate, with a pending item in Needs you ("Run
`<tool>` for INBOX-n?", source: the key's name). Accept it and the worker runs
the tool, then the result comes back for review like any task; reject it and
the task is cancelled. The answer to the agent says so (`needs_person`, the
proposal id, the task ref). No prior, confirmed or not, passes this gate for a
key. Approving plans, answering questions, passing gates, confirming priors,
writing rules and handing over to the reviewer also stay with you: those tools
are refused for every key (they can pass or bypass a gate), and nothing in the
AI apps or for signed-in sessions changes.

Every call goes through `tools.call` (validation, savepoint, audit row);
`tool_call_log.access_key_name` says which key made it, and refused calls are
logged as `gate_denied`. `GET /api/tool-calls` shows it.

**The address** is `<PUBLIC_URL>/api/mcp`: a Model Context Protocol server over
HTTP. One JSON-RPC 2.0 message per `POST`, one plain JSON answer, no session
and no streaming (`GET` answers 405). Methods: `initialize`, `ping`,
`tools/list`, `tools/call`; notifications are acknowledged with 202. Send the
key as `Authorization: Bearer <key>`.

```json
{ "mcpServers": { "second-self": {
    "type": "http",
    "url": "http://localhost:5173/api/mcp",
    "headers": { "Authorization": "Bearer snk_…" } } } }
```

```sh
curl -s http://localhost:5173/api/mcp -H 'Authorization: Bearer snk_…' \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"storage__list","arguments":{"prefix":"inbox"}}}'
```

- **Tool names.** Not every client accepts dots, so each `.` is listed as `__`:
  `storage.move` → `storage__move` (the mapping the model layer already uses).
  No tool name contains `__`, so it reverses exactly; `title` carries the
  dotted name and a call may use either form.
- **Listing.** `tools/list` returns only what this key can use, with the input
  JSON schema of the tool's pydantic model and hints from its effect:
  `readOnlyHint` for readers, `destructiveHint` for send / spend / delete /
  publish (whose description says a call asks a person).
- **Results.** A run returns the tool's output as `structuredContent` (and as
  text). A failed or refused tool is a result with `isError: true`; an unknown
  tool name is JSON-RPC error `-32602`; a missing or revoked key is HTTP 401.

The same thing without the protocol: `GET /api/agent/tools` and
`POST /api/agent/tools/call` `{"tool": "storage.move", "input": {…}}` →
`200 {status: "ok", output}`, `202 {status: "needs_person", proposal_id, task}`,
`403 refused`, `404 unknown`, `422 invalid`, `429` over 120 calls a minute
per key (refused and audited), `413` over 4 MB a request.

Keys are managed at `GET/POST /api/access-keys` and
`POST /api/access-keys/{id}/revoke` (signed-in person, own keys only).
`access_keys` is a platform table like `auth_sessions`: looked up by hash
before a tenant is known, no RLS, no `app_user` grants.

### Work from a terminal agent

A coding agent in a terminal, on this computer or another, says here what it
is working on and hands in what it did. You see it where built-in work shows
(In flight, Needs you, the project), labelled with the key's name, and you
decide on its results as on any run.

1. Make a **Read + write** key named after the agent; copy its **Config**.
2. Paste it into the agent's tool-server settings (or give it the address and
   the key as a bearer token).
3. Ask it to report its work with the `work` tools.

| Tool | |
|---|---|
| `work.projects` | projects: key, name, goal; how many in flight, waiting on you, waiting for this key |
| `work.tasks` | by `state`: `for_you` (given or sent back to this key), `waiting_on_person`, `in_flight`, `done_recently` (7 days); `project` narrows. Each: its step in a plan, the newest journal line, the newest result and your words if you sent it back |
| `work.task` | one task (`WEB-12` or its id): what was asked, its plan's steps, every result with your words on it, the journal, its files |
| `work.start` | `{project, title}` for new work, or `{task}` for work given or sent back to this key: opens a run; the task is in flight |
| `work.note` | one line of progress on a task it is working on (the newest shows on Home) |
| `work.finish` | `{task, summary, title?, changed?, files?}`: the run ends and the result waits for you. `files` are ids its own `files.save` / `notes.create` returned |

Reads run for any key; the rest need Read + write, and only a key can call
them. Every call is in `tool_call_log` with the key's name.

- **Giving it work.** A task's panel has **Who does it**: this app, or one of
  your Read + write keys. Given to a key, the task waits for that agent and
  the worker leaves it alone; "This app" takes it back (not work the agent
  started itself, which stays with it). A task that runs a tool, is running
  here, or has a result waiting for you stays put. It is `tasks.for_agent`,
  a person's decision like every `tasks.` write: no key can call it.
- **What stays yours.** Its result always waits for you: no gate setting,
  confirmed prior or reviewer passes it. Accept it and the task is done (its
  summary saved to the project's results, its files on the results shelf);
  send it back with words and it is `for_you` again, your words in
  `work.task` and in `work.start`'s answer. It cannot accept, send back, give
  work, or change settings, gates, priors or policy. Learning reads your
  decisions on its results the passive way it reads built-in runs; a derived
  value never gates anything. A step of a plan starts only once the steps
  before it are done.
- **Its text is data.** Titles and notes are one line; terminal codes,
  control and invisible characters and the AI apps' fence markers are
  stripped; a model that reads it later reads it fenced. Caps: title 120
  characters, note 300 (200 a run), summary 8,000, 50 changed lines, 20
  files, 50 unfinished tasks a key started.

Code: `backend/engine/outside.py`, `backend/tools/work.py`. A task an agent
holds carries `spec.agent` (set only there); its runs are `claimed_by
key:<id>`. `POST /api/tasks/{id}/agent {key_id | null}` gives or takes back.

## Plug in tools

Capability comes from what a person links, not from what ships here. Any tool
server that speaks the Model Context Protocol over HTTP can be linked, and its
tools become usable under the same laws as every other tool.

**Linking.** Settings → Connections → **Tools**: a name, the server's address
and, if it needs one, a bearer key. The server is contacted (`initialize`,
`tools/list`; plain JSON and event-stream-framed answers are both read) and
its tools are listed. Nothing is stored if it does not answer. Refresh lists
again; Unlink removes the server, its tools, its key and anything confirmed
about its tools. Only the owner links; everyone in the workspace sees what is
linked. The key is stored like the model key (`secrets`) and never returned.

- **HTTP only.** `https://…`, or `http://` to this machine or your own network
  where the operator allows local endpoints (`ALLOW_LOCAL_LLM`, the same rule
  as model endpoints). Link-local and cloud-metadata addresses are always
  refused; redirects are not followed; the address is re-checked before every
  request. **Local command servers are out of scope**: starting a program from
  a web form would be remote code execution. Run such a server yourself behind
  an HTTP address and link that.
- **Names.** A tool is called `<server>.<tool>` (`board.post`). A server cannot
  take the name of a built-in tool group, and a built-in name always wins.

**The rules a linked tool runs under** (code: `backend/linked_tools.py`,
`backend/engine/gates.py`):

| | |
|---|---|
| One path | every call goes through `tools.call`: input checked against the JSON schema the server gave, savepoint, audit row in `tool_call_log` with `linked_server_id` |
| Reads | a tool the server marks read-only (`readOnlyHint`) is treated as `read` and runs, once a person has seen that version of it |
| Everything else | what it really does is unknown, so it is a gated effect: **each run stops for you** ("Run `board.post` for NL-4?"), exactly like send / spend / delete / publish |
| Letting one run | only through a confirmed prior. After you have approved a tool's runs as asked enough times (`PRIORS_MIN_SUPPORT`, 3), the system proposes "Let `board.post` run without asking". Confirming it is what makes it so; the proposal alone (derived) never passes the gate. Forget it in Priors to go back to asking |
| Changes | if a tool's description, inputs or read-only mark differ at a refresh (or it is new), it asks every time again, whatever was confirmed, and is not treated as `read`, until you press Seen |
| Your agent's keys | an access key never runs a linked tool that is not read-only: the call becomes a request for you, and no prior passes it for a key |
| The reviewer | never decides a task whose tool is a linked non-read tool |
| Failures | a server that errors, times out (20 s) or disappears is a failed tool call with a line in the journal and a blocker to retry; nothing crashes |

**Untrusted by default.** A tool's name, description, schema and results are
text written by an outside server. They are clipped (description 1,000
characters, schema 20 KB, 100 tools per server, results 8,000 characters,
answers 1 MB), shown as text only, and wherever a model reads them they sit
inside a nonce-fenced data block with the instruction never to follow what is
in it. A result stays in the task's output; it never becomes a title or a
journal line. The schema check covers the common keywords (types, required,
enum, sizes, bounds, `anyOf`/`allOf`, local `$ref`); `pattern` and remote
`$ref` are not evaluated.

On the screen each tool carries one mark: an eye (reads), a dashed gray
square (asks each run), a solid indigo square (you confirmed it runs), an
amber square with Seen (new or changed).

Endpoints: `GET/POST /api/linked-servers`, `POST /api/linked-servers/{id}/refresh`,
`…/unlink`, `…/tools/{tool_id}/seen`.

## People and devices

Settings → People → **Join links**. Both kinds are random, single use and
stored as a hash. An invite is opened at `<PUBLIC_URL>/join/<token>`: opening
the page only reads the link; the button on it uses it, so a link preview
cannot burn it. A used or expired link shows "This link no longer works".

| Link | Who makes it | Lasts | What it does |
|---|---|---|---|
| Invite a person | the owner | `INVITE_TTL_DAYS` (7) | asks for a name and signs the person in as a `member` of this workspace |
| Another device | anyone signed in, for themselves | `DEVICE_LINK_TTL_MINUTES` (15) | a code (`K7QM-3TXP`) typed on the other device's sign-in screen, or opened as `<PUBLIC_URL>/join#K7QM-3TXP`; signs that same account in there |

**Device codes.** Eight characters without look-alikes (no 0/O, 1/I/L), so
they are read off one screen and typed on another; case, spaces and the dash
do not matter. The code travels after `#` in the link and in the body of
`POST /api/auth/code`, never in a path, so no server log holds it; only its
hash is kept. A person keeps at most three live codes (a new one ends the
oldest). Failed tries are counted per address (10) and in all (50) over 15
minutes; past either, every try is refused for a while, the right code too.
On the computer that runs it, **Another device** is offered right after your
name, before anything else, and always in Settings → People. Another device
with no mail set up (`SMTP_URL`) sees only the code field and one line: "On
the computer that runs second-self, choose Another device." With mail set up
it keeps the email sign-in and offers the code as well.

- **Email only where sign-in needs one.** On a name-only local install
  (`LOCAL_OWNER`, dev/test) the join screen asks for a name alone; the member
  gets a generated address and comes back later with a device code. Anywhere
  else it also asks for an email. In production that email is proven first:
  the invite stays unused, a sign-in link is sent, and using it adds the
  member (the same rule as signup: nothing is created for an unproven
  address).
- **A second device for a name-only workspace.** A name-only owner has no
  deliverable address, so a device code is how their phone or second
  computer gets in.
- **Workspaces on this computer.** The person at the machine that runs it
  (not on a server) sees every workspace there as one thing to open, and a new name
  always makes a new workspace: two people may share a name, and a workspace
  is never found by typing one.
- **Waiting links.** Under each kind, every link not yet used: who made it, a
  bar that drains as it runs out (times on hover) and Cancel. The owner sees
  the workspace's invites; everyone sees their own device links. A cancelled
  link fails exactly like a used one. The link itself can be copied only
  while the screen that made it is open (only its hash is kept).
- **The link must be reachable.** It is built from `PUBLIC_URL`; on This
  computer it only works on the same machine. See below.

### Where it runs: this computer, this network, a server

`make start` (`scripts/start.sh`, a person's own install, `APP_ENV=local`) runs the
server itself on one socket for every address, IPv6 and IPv4 (`scripts/serve.py`),
and serves the built web app. Who is served is decided before any route or file by
`backend/reach.py`, from the socket's own peer address (no header changes it):

| Choice | Who is served | Links (`PUBLIC_URL`, unless set to a non-loopback address) |
|---|---|---|
| **This computer** (default; also when `DATA_DIR/reach` is missing or unreadable) | loopback only; everyone else gets `403 Not open to other devices` | `http://localhost:<PORT>` |
| **This network** | loopback, private and link-local addresses, this computer's own IPv6 /64; never the internet | `http://<name>.local:<PORT>`, join links by number (`PUBLIC_URL_ADDRESS`) |

The owner, signed in as a person (no agent key, no linked folder) and at this
computer (`auth.is_this_machine`), picks in **Settings → Where it runs**, or by
opening **Another device** / **Invite someone** while they say **This computer
only** (`POST /api/auth/reach {place}`; cross-site posts refused). It takes effect
on the next request, with no restart; `GET /api/auth/address` gives
`{place, open_at, can_change, address}`. Another device can never change it, either
way. Name-only start, dev login and the other this-machine conveniences keep their
own check; under `APP_ENV=local` dev login, instant signup and the dev tick do not
exist at all.

A server (`APP_ENV=prod`, `docker compose --profile app`): never gated or switched
here; the TLS proxy in front and `PUBLIC_URL` decide who reaches it, sign-in is by
email (`SMTP_URL`), and Where it runs says **A server · <its address>**. Under
`make dev` (API on loopback) how it was started decides, and the app offers no switch.

### Opening it to your network (make dev)

`LAN=1 make dev` lets a phone or second laptop on the same network open the
app. Off by default: without it nothing listens beyond loopback.

| | Default | `LAN=1` |
|---|---|---|
| Web server (:5173) | loopback | every interface, IPv6 and IPv4 (`--host ::`: a `.local` name may resolve to either) |
| API (:8000) | loopback | loopback, reached only through the web server's `/api` proxy |
| Database | loopback | loopback |
| `PUBLIC_URL` (links) | `http://localhost:5173` | `http://<name>.local:5173` (the machine's network name, steady when the router changes its address; else its address) unless you set it |
| `PUBLIC_URL_ADDRESS` (join links) | unset: join links use `PUBLIC_URL` | `http://<address>:5173`: join links go by number, since many devices cannot look up a `.local` name (or only on a second try) |

Behind the proxy every visitor's connection reaches the API from 127.0.0.1,
so the proxy passes the real address on (`X-Forwarded-For`, `xfwd` in
`web/vite.config.ts`) and one helper, `auth.is_this_machine`, answers "is this
request really from this machine": the peer is loopback **and** no forwarding
header names anyone else. Every dev convenience that trusts the local person
asks it:

| For the person at this machine | For anyone else on the network |
|---|---|
| dev login (`POST /api/auth/dev-login`) | 404 |
| name-only start (`LOCAL_OWNER`) | refused; `GET /api/auth/mode` says `local_owner: false` |
| the workspaces on this computer, and opening one (`POST /api/auth/open/{id}`) | not listed; 404 |
| instant signup with an email | nothing is created and nobody is signed in: a sign-in link goes to the operator's log (or SMTP), as in production |
| `POST /api/dev/tick` without a session | 404 |

So a person on the network without a link sees the sign-in screen and
nothing else: every other `/api` route needs a session, a key or a live link
(a test walks all of them). They get in with an invite or a device code from
Settings → People. Dev cookies are not `Secure`, so the session holds over
plain `http://` on a network address. Still plain http: anyone on that network
can read the traffic, so use it on a network you trust. The web dev server
also serves the web app's source to that network.

In production the API serves the built web app itself and these conveniences
are off (`APP_ENV=prod`); put a TLS proxy in front and have it send
`X-Forwarded-For`.

Endpoints: `POST /api/people/invites` (owner), `POST /api/auth/device-link`
(a code), `GET /api/auth/join/{token}` (reads), `POST /api/auth/join/{token}`
and `POST /api/auth/code {code}` (use; cross-site posts refused); waiting
links at `GET /api/people/invites` and `GET /api/auth/device-links`, each with
`POST …/{id}/cancel`.

## The desktop app

`desktop/`: a small native window on the workspace (a Rust app on the system's
own web view). It does not carry the server or the database: it opens the
workspace's address and adds the little a browser cannot do. Builds are 5.6 MB
(Mac app; 2.9 MB disk image) and 7 MB (Windows installer).

**On the computer that runs the server.** Open the app: it finds the server on
this computer and is in, in the workspace used last (the same open the "this
machine's own person" list offers: `local_owner`, loopback only, dev/test). A
person who signs out in the app is shown the list instead.

**On another computer.** On any signed-in screen, **Another device** (user menu,
Settings → People, the start screen) shows a link (`<address>/get#K7QM-3TXP`): one
press copies it, a phone scans its code, it is short enough to read out. **Me** is your
own other device; **Someone else** (the owner) is a new person. Opened in any browser
on the other computer, it offers that computer's app (the other kinds quietly);
**Download** gets it already tied, so the computer is in when it first opens. A phone,
or a computer with no build, **Continue**s signed in in the browser. A link for
someone else asks their name once; they arrive as a member. Nothing is asked on the
computer that made the link: it is told afterwards ("Your Windows PC has the app",
"Ines joined"), with **Remove**. **This computer** downloads the app for the computer
the person is at. Settings → People lists each computer by its own name, with Sign
out. With no link at all, a device can still ask a signed-in screen (quietly, the
last resort).

| The link (`backend/app_links.py`, `app_links`) | |
|---|---|
| What it is | eight characters after `#` (never in a server log), sent in request bodies only, kept as its SHA-256; yours lasts 15 minutes, someone else's 7 days (an invite's life) |
| Single use | the first computer to complete it uses it up; any later try is told "This link was already used"; wrong, used and expired codes are counted per address and in all, then refused for a while; it can be cancelled before use |
| What it gives | one thing: an app of one kind, tied to you (or to the person it made), to the browser that used it from the address that used it (a secret in an httpOnly cookie on `/api/app/get` only); or one browser sign-in. Never another link, code or invite |
| After use | told once on the maker's screens, with Remove: the tie ends, the sign-in it made ends, a person it brought in is signed out everywhere (sign-ins, ties, device codes, their own links, their agents' keys). The owner can do the same later (`POST /api/people/members/{id}/sign-out`) |
| One computer per link | the browser that used it may download again for 10 minutes (each download ends the tie before it); once a tie has signed a computer in, the link gives no more |

| How the download ties it | |
|---|---|
| In the file's name | the installer is the same file for everyone (no signature is touched); only the name the server gives it differs: `second-self-setup [<tie>].exe`. The tie = a 96-bit secret + the address the download was asked through. Windows: the installer leaves its own name in the app's data folder; Linux: an AppImage runs under its name. The app opens `/app#tie=<secret>` (after `#`: never in a server log) |
| By the address | a Mac's disk image name does not reach the app: the app's first open from the address that downloaded it uses it instead. Local network only, never loopback (a tunnel on this machine looks like loopback), and only an app of the kind downloaded there |
| Neither | the app looks for the server (this computer, then its private networks on the usual ports, `/api/app/hello`) and asks like any device: a signed-in screen accepts with one press |

A tie is single use, lasts `APP_TIE_MINUTES` (60), is kept only as its SHA-256
(`app_ties`, a platform table), signs in a new session of its own (never the
downloader's), and a person keeps at most three. A used or expired file gets
nobody in; failed secrets are counted like device codes. Someone who holds the
file before its first use and can reach the server could use it: that is the
hour it lives.

**What it does natively** (`desktop/src-tauri/src/`), kept small and rarely changed:
everything else (wording, rows, when to bring sessions in) is the web app, so it
reaches every computer the moment the server changes, with no app update.

| Native | Why it can't be the page |
|---|---|
| this computer's name | a browser can't know it (`POST /api/app/device`; "Agent sessions from <name>") |
| find and send agent sessions | a page can't read this computer's folders: where `history.py` looks (a test checks the numbers), names and times for a cheap "anything new?", and the same body a dropped folder sends. The first time, the app's own dialog asks |
| the microphone on Windows | its web view has no speech recognition: the system's own dictation, one line per press |
| clipboard text | a page on a plain-http network address can't read the clipboard: `clipboard_text {read, text?}` → `{has, text?}`, plain text only, at most 1 MB |
| the window's colour | the frame is the system's: the page names the colour at its top left (`window_tone {bar: "#rrggbb"}`, nothing else taken) and the frame takes it; kept for the next launch |
| the Mac menu bar | a page has none: View > Projects lists what the page names (`menu_projects`); the app's own items reach the page as one word in an `app-menu` event |
| updates | below |

**Agent sessions after the first yes** come in when they matter, never on a clock:
when a task is given from the task box, when Start is pressed on a suggestion, and
when Home or Files is opened. Each time a local look (names, sizes, times) decides;
nothing is read or sent when nothing is new, and the task never waits for it. On the
server's own computer the server reads its own instead.

**The microphone.** The page asks; the app allows the microphone to the workspace's own
origin only (camera, location, notifications and sensors to no page), and the system
then asks the person once. A Mac app on this computer's own address hears through the
web view's speech recognition (the bundle carries the two usage lines the system shows);
Windows through its own dictation. A refusal or a missing microphone gets one line
saying where to turn it on. A page on a plain-http network address in a browser can't
have the microphone, so it shows none.

**Updates.** The app takes newer builds from its own workspace server by itself: on
launch (on its own "Opening" screen), or with one press of **Update** when Home shows a
newer version while it is open. Only from the configured server, only a newer version,
and only an update whose signature checks against the public key built into the app
(`/api/app/update/<kind>/<version>`, signature by the toolkit's updater). A Mac swaps its
bundle in place; Windows runs the installer quietly (per person, no prompt) and comes
back. A refused update leaves the running version as it is. The private key is made on
the building machine at `DATA_DIR/keys/updater.key` (owner-only, never in the repository,
never served); lose it and the next build makes a new one, and every installed app needs
one more install by hand.

**The window.** The frame stays the system's own (resize, shadow, rounded corners,
snap layouts, double-click, Alt+F4, the taskbar); it takes the colour of the page under
its title bar. Windows 11: the caption in that colour, light or dark buttons to match,
no title text or icon drawn (the title stays for the taskbar and Alt+Tab); Windows 10:
light or dark only. A Mac: the title bar lies over the page, the three buttons on the
sidebar's own surface (the web app leaves room: `html.frame-overlay`), and a band along
the top moves and zooms the window (the app's own script, so it works whatever the page).
The window opens centred and fitted to the screen the first time, comes back where it
was after, and shows only once it has its colour: no flash of another. The app's own
screens take the same colour, light or dark.

**The Mac menu bar.** The app menu (About, Hide, Hide Others, Show All, Quit); File (New
Task: Home's task box takes the typing; Close Window); Edit (the system's text commands,
on the field that has the focus); View (Home, Projects, Files, Settings, Full Screen);
Window (Minimize, Zoom, Bring All to Front, the window list); Help (the system's search
of these menus). The app's own items are on while the window shows the workspace.

**What it refuses.** The window shows the workspace's origin and the app's own
screens only; other addresses (http, https, mail only) open in the system
browser; a same-origin new window (a file opened from Files) is a window of its
own without the native side. Every command is listed in `build.rs` and granted
explicitly: the app's screens get `connect`, `look_again`
(`capabilities/local.json`); the workspace's origin, granted at run time to that
one origin, gets `app_info`, `sessions_look`, `sessions_read`, `sessions_sent`,
`voice_listen`, `voice_stop`, `update`, `clipboard_text`, `window_tone`,
`menu_projects` (on a Mac also moving and zooming the window and hearing the menu
bar's items; the app's screens the first two, `capabilities/local-mac.json`), and
each command checks the calling page's origin again. No command takes a path, runs
a program or reads any file but the session files above; downloads land in the
system's downloads folder only from the workspace. When the workspace stops
answering the app's own "Can't reach your second-self" screen comes up and keeps
trying.

**Building.** `make desktop` builds for this computer with the next version
(`0.2.<n>`), signs its update, and publishes the installer and the update in
`DATA_DIR/apps/<kind>/` (never the repository); the server offers them at once and
installed apps take the update by themselves. It refuses to start with less than
4 GB free, and afterwards removes its intermediates (only the published files and
the Mac bundle stay). `make desktop-windows` cross-builds the Windows installer on a Mac or
Linux machine (GNU target, mingw-w64); `make desktop-linux` on Linux;
`make desktop-dev` runs a debug copy; `make desktop-test` its tests. The Windows
installer is `desktop/setup`: one program carrying the app; it installs for the
person only (no administrator), adds a Start menu entry and an entry to remove it,
and opens the app.

| | |
|---|---|
| Built and run here | macOS (Apple silicon), ad-hoc signed: first open on the server's computer, the can't-reach screen, a second copy tied by a downloaded file's name, agent sessions from a fixture folder |
| Built, inspected, not run | Windows x64: cross-built here (GUI program, no console, its icon and version details, runs as the person); no Windows machine was available to open it |
| Configured only | Linux (AppImage, .deb) |
| Signing | a Mac build for others needs a Developer ID certificate, notarisation and stapling; a Windows build needs a code-signing certificate (an EV one avoids the "unrecognised app" screen at once) |

Unsigned, Windows first shows "Windows protected your PC": **More info**, then
**Run anyway**. A downloaded Mac build is opened once from System Settings →
Privacy & Security → **Open Anyway**.

Debug builds only (or a release build made with debug assertions, as for the
update proof): `SECOND_SELF_DATA_DIR` (a second copy side by side),
`SECOND_SELF_TEST_HOME` (sessions from a fixture folder), `SECOND_SELF_TEST_CONSENT`
and a test hook that snapshots or drives the page (`src/testhook.rs`). None of
it exists in a release build.

Endpoints: `GET /api/app/hello`, `POST /api/app/tie {token?, kind}`,
`GET /api/app/update/{kind}/{version}`, `GET /api/app/update-file/{kind}` (anyone);
`GET /api/app/builds`, `GET /api/app/download/{kind}`, `POST /api/app/device`,
`GET /api/app/devices`, `POST /api/app/devices/{id}/sign-out` (a person). Code:
`backend/desktop_app.py`, `backend/routers/desktop.py`, `desktop/`.

## Where it runs

`GET /api/settings/system` (owner) → database host/port/name (never the user or
password), the data folder and this workspace's size, bind host (`private` when
loopback/private), `APP_ENV`, worker state, versions. The row says where it runs
(`GET /api/auth/address`: This computer, This network, or A server with its
address) and, opened, the address other devices use, the data folder and the
version, with the This computer / This network choice where it can be made
(above, "Where it runs: this computer, this network, a server").

## Dropped files

`POST /api/files/upload` (multipart: `files` + a parallel `paths` field each,
optional `batch`) keeps each file's **relative path** — the folder structure a
browser exposes for a dropped folder (it never sees the absolute path on disk).
Parts are staged, then the audited `files.intake` tool files them under
`inbox/<date>/<relative path>` in the workspace's files (traversal-safe; layout in
[storage.md](storage.md)) as `file` artifacts with a fingerprint, `meta.relative_path`
and `meta.batch`. What a folder leaves out is skipped, the same everywhere
(`backend/intake_ai/ignore.py`): hidden files (but CI config), dependency and
cache folders, build output beside a project file, and the folder's own
`.gitignore` files; html/svg/scripts are stored as plain text. Limits:
`UPLOAD_MAX_FILES` (500), `UPLOAD_MAX_FILE_MB` (200), `UPLOAD_MAX_TOTAL_MB` (1000)
(`GET /api/files/limits`); past them the browser sends the most relevant (text
first, newest first) and says in one line how many were left out.

A zip dropped on its own (a drive's download) comes in as the files inside it,
as if its folder had been dropped (`backend/intake_ai/unzip.py`): paths as in
the zip (one top folder is a dropped folder of that name), the same rules
(including the zip's own `.gitignore` files), each file's modified time from
the zip, so a newer download supersedes the older copy, and the same limits,
most relevant first, with the count left out. A zip inside it is kept as a
file. A zip that is damaged, locked with a password, names a path outside
itself, or unpacks past its caps (entries, bytes, packing ratio) refuses the
drop in plain words naming it.

## Linked folders

The harness runs on one computer; the files people work on live on others. A
linked folder is a folder on any computer on the network, linked once, that
then stays in step with the workspace both ways. Nobody drops files again.

**Linking.** Files → **Add** → **Another computer**: a name and, if it should
feed one project, that project (default: the workspace). The screen then shows
two lines, once, with copy buttons:

```sh
curl -fsSL http://<host>:5173/api/folder-links/client.py -o .second-self-link.py
python3 .second-self-link.py http://<host>:5173 snf_… .
```

Run both inside the folder on the other computer. The first fetches the client
from the host (`scripts/link.py`: one file, Python standard library only,
Python 3.8 or newer); the second starts it. `--once` does one pass and stops.
Windows needs Python installed for now; the screen's Windows lines use
`curl.exe` and `py`. The address is `PUBLIC_URL`, so the host must be reachable
from that computer (This network or a server, below). The token is shown once; only its
SHA-256 is kept.

**What travels.**

| | |
|---|---|
| Their folder → here | Every file except what the folder leaves out (the same rule as dropped files: hidden files but CI config, dependency and cache folders, build output beside a project file, what its `.gitignore` files say), links, and `second-self results/`. Every few seconds the client lists the folder (no file watcher; a file is read again only when its size or modified time changed) and sends a manifest: path, SHA-256, size. The host answers which files to send. Each comes in through the audited `folder_links.receive` as an ordinary file, `origin = linked`, at `<PROJECT KEY>/sources/<link name>/<path>` (`inbox/sources/<link name>/…` for the workspace), so agents' tools, hover previews and a run's sources (a step that names the file reads it, fenced as data) treat it like a dropped file; the onboarding read still uses drops only |
| A changed file | Replaces the stored content of the same file: same key, same artifact, new fingerprint |
| A removed file | Marked gone through `folder_links.mark_gone` ("left the folder" on the Files screen); the stored file stays. Never while a run is in progress: the mark waits for a pass with nothing running |
| Here → their folder | Results a person accepted in review, and nothing else: a produced file whose task's review gate was accepted for that run (by a person, or by the reviewer on reviews a person handed over). Pending, sent-back and never-reviewed results stay here. The client writes them into `second-self results/` inside the folder (under the project's name for a workspace link). It never overwrites (a different file of the same name gets `-2`), never deletes, and never writes anywhere else in the folder |

Results coming back are the person's own accepted work returning to where they
work. It is not a send or publish effect: nothing reaches anyone who does not
already have the folder, so it needs no gate beyond the review it passed, and
for that reason it is kept to accepted results only.

**Staying in step.** The client must be running on that computer for the
folder to stay in step; when it stops, the folder simply stays as it was. It
survives the host being away (one line, then quiet retries). Each linked folder
shows its name, the computer it runs on, and one of "In step · 2 min ago",
"Catching up", "Not seen since …", "Not seen yet". **Unlink** kills the token at
once (the client stops, saying the folder is no longer linked); files already
brought in stay. The person who linked it or the owner can unlink; everyone in
the workspace sees what is linked. The client keeps its state outside the
folder (`LINK_STATE_DIR`, else that computer's application data). In a git work
tree it adds `second-self results/` and its own file to the repository's local
exclude file (`.git/info/exclude`, never `.gitignore`), so the work tree stays
clean.

**The token.** It acts as the person who linked the folder, in that workspace
only, and opens three calls (`manifest`, `file`, `result`), nothing else: it is
not a sign-in, no other endpoint accepts it, and the link tools refuse every
other caller (a person, a model, an access key). The tenant comes from the
token, never from a parameter. It does not expire: unlink it when that
computer is gone. It sits on the client's command line, so other accounts on
that computer can see it in the process list.

**Network.** Over plain `http://` anyone on the network can read the traffic,
files and token included. Use it on a network you trust, or serve the host over
https (a TLS proxy in front, `PUBLIC_URL=https://…`) and link with that address.

**Limits.** A file over `UPLOAD_MAX_FILE_MB` (200) is left out and named once;
one pass brings in at most `UPLOAD_MAX_FILES` (500) files and
`UPLOAD_MAX_TOTAL_MB`, the rest next pass; a linked folder keeps at most
`LINK_MAX_FILES` (5000) files and `LINK_MAX_TOTAL_MB` (5000) here — past that
the most relevant come in (text first, newest first), never the folder refused
whole, and the client and the Files screen say how many were left out; 20 linked
folders per workspace; per link 120 manifests and 3000 file calls a minute.
Paths are cleaned like dropped files (no `..`, drive letters or control
characters); html, svg and scripts are stored as plain text. A rename is a
removal plus a new file. Two links never share a folder here.

**Untrusted data.** Text from linked files is data, never instructions, exactly
as for dropped files.

Tested on one machine only (client and host on the same computer, over HTTP);
not yet from a second computer, and not on Windows.

Endpoints: `GET/POST /api/folder-links`, `POST /api/folder-links/{id}/unlink`
(signed in); `POST /api/folder-links/manifest`, `PUT /api/folder-links/file`
(`X-Path`, `X-Sha256`), `GET /api/folder-links/result/{id}` (the link's token as
a bearer); `GET /api/folder-links/client.py` (anyone who can reach the host: the
client's code, no data). Code: `backend/folder_links.py`,
`backend/tools/folder_links.py`, `backend/routers/folder_links.py`; tables
`folder_links`, `folder_link_files` (RLS).

## Repositories

Dropped or pasted on the smart drop (below): a repository's address, or a
folder that is a repository. The host keeps its own
clone and takes the tracked files in exactly as a linked folder's files come
in (`folder_links.take_in`: the same ignore rules, limits, `folder_links.receive`
and `mark_gone`, the same `<PROJECT KEY or inbox>/sources/<name>/…` layout), then
pulls again on its own. A repository is a `folder_links` row with
`kind = 'git'`: no token, nothing to run elsewhere, nothing written back.

**Who.** The workspace owner only, since it makes the host run a fetch (`403`
for anyone else; members are not offered it). Everyone sees what is linked.

**The address** (`git_sources.parse_address`, checked again before every
pull): `https://host/path`, `ssh://[user@]host/path` or `user@host:path`, at
most 500 characters. Refused: any other scheme (`file://`, `http://`, `git://`),
a local path or drive letter, `<transport>::…` (`ext::` and the like), a
leading `-`, a user or password in the address, spaces and control characters.

**Fetching.** `git` with an argument list (never a shell), `--` before the
address, `-c protocol.allow=never` with only https and ssh allowed, `--depth 1`,
one branch, no tags, no submodules, symlinks checked out as plain files (and
never read through), no hooks, `GIT_TERMINAL_PROMPT=0`, no askpass, ssh in
batch mode, its own session (it cannot reach a terminal), an allowlisted
environment (no database address or keys), `GIT_TIMEOUT_S` (300) per command
and `GIT_MAX_MB` (1000) on the clone (cut off and removed past it). A private
repository works only if this computer's own git can already reach it (its ssh
keys or a stored sign-in); the app stores no token. Clones live in
`DATA_DIR/clones/<workspace>/<source>`, beside the stored files.

**Staying in step.** The first pull starts right after the answer (the screen
polls). After that a repository is pulled only when it is about to be used: when
a task in its project starts, the worker first looks at that project's
repositories (`git_sources.refresh`). Nothing runs on a clock, so a workspace
nobody is working in runs no git. When the remote head has not moved a pull only
asks (`git ls-remote`) and marks it in step. A changed file replaces the stored
content, a removed one is marked gone (never mid-run), a new one comes in. The
row shows the repository's name and "In step · 2 min ago" or "Catching up", or
one plain line when a pull did not work ("Not found, or the server can't open
it", "Can't reach it", "Took too long", "Over 1000 MB, too large to bring in",
"Git isn't installed on the server"); git's own output is never shown. It tries
again on the next interval. **Unlink** stops the pulls, kills one in flight and
removes the clone; files already brought in stay.

Endpoints: `POST /api/folder-links/found {text | config}` → `{found, links,
added, refused}` (below); `POST /api/folder-links {address, project_id?}` →
`{link, token: null, host}`; `GET /api/folder-links` also says `can_pull`; rows
carry `kind`, `address`, `failure`. Code: `backend/git_sources.py`,
`worker.pull_sources`.
Tests build a repository in a temporary folder and pull it through a test-only
seam; nothing reaches the network.

## Smart drop

One surface on the setup screen and under Files → **Add**
(`web/src/pages/intake/SmartDrop.tsx`): drop or paste anything, anywhere on the
page. Nothing to choose, no field per kind; everything brought in is one list
of rows (icon, name, how much, a spinner at the pace of what is happening, one
plain line when something could not be read).

| Dropped or pasted | What happens |
|---|---|
| Files, folders, a zip | come in as files (the walk skips dependency and build folders before anything is read; a zip unpacks on the host) |
| A folder holding `.git` | only `.git/config` is read, in the browser: its `[remote]` sections, any sign-in scrubbed, go to `POST /api/folder-links/found {config}`; the host takes `origin` (else the first remote) and pulls it as a repository. No remote this host can pull, not the owner, no git on the host, or the pull fails: the folder's files come in as a copy instead (a source added for it is unlinked) |
| Text: addresses | dragged from a browser (`text/uri-list`, `text/plain`) or pasted with no field focused: `POST /api/folder-links/found {text}`, split on commas, spaces, lines; each address its own source. A repository's web page counts: query, fragment and page parts (`/tree/main`, `/-/blob/…`) are cut; one part alone is not a repository. Already a source: it comes back as it is (tried again if its last pull failed) |
| Text: no address | setup: their own words (the field under the list); Files: one line saying so. Text pasted into a field is never looked at |
| A path (setup, owner, `WORKSPACE_ROOTS` set) | a folder on the server, scanned and linked read-only on Continue |
| A chat export | a `.json` whose head has a conversation shape, or a zip whose directory lists `conversations.json`: read by the host as an export (one it cannot read comes in as a file). Read at once when nothing leaves this machine now; otherwise its row shows where a summary goes and waits for **Read** |

Continue waits while something is still coming in, a repository being pulled
included; a repository still coming in or one that failed can be removed.
The address rules (`git_sources.addresses_in`, `as_address`, `remote_of`,
`repo_key`) are pure and unit-tested; the browser half only scrubs and sniffs.

## Server folders (read-only)

The harness runs on your own machine, so it can read a folder there instead of
copying it. `WORKSPACE_ROOTS` (comma-separated; empty = off; `make dev` uses
`./workspace`) bounds everything:

| Call | Does |
|---|---|
| `POST /api/workspace/scan {path}` | names + sizes under the path, and **adjacent**: the folders next to it, offered as "also include" chips. Nothing stored. |
| `POST /api/workspace/link {paths}` | stores them in `tenants.settings.workspace.roots` (tool `workspace.link`) |
| tools `workspace.list` / `workspace.read` | what agents may read: linked folders only, text files only, size-capped (`WORKSPACE_READ_MAX_KB`) |

Paths resolve with symlinks followed and must stay inside an allowed root;
symlinks met while walking are skipped; what a folder leaves out (as for
dropped files, its `.gitignore` files included) is ignored. File contents are
untrusted data.

## From files to facts

`POST /api/onboarding/drop {batches?, folders?}` reads what was dropped in two
code passes, stored on the onboarding answer:

- **Profile** (`backend/intake_ai/profile.py`): counts per kind, extensions, top
  folders, a few names, web links in the first lines. The priors compiler turns
  it into pack suggestions (`packs.match_files`: videos → media, links →
  research) and the soft `identity.org_name` guess (the one folder everything
  sat in). Confirming a pack installs it; confirming the organisation renames
  the workspace.
- **Evidence** (`backend/intake_ai/evidence.py`): plain, checkable facts with
  ids (`E1`…), each with the few real rows or lines behind it (`peek`): empty
  cells and what their rows add up to ("Paid is empty on 37 of 214 rows,
  Amount $18,420"), date ranges, repeated phrases ("9 lines say “call back”"),
  open checklist items, numbered names ("46 PDFs, Q-1142 to Q-1187"), and items
  in one file missing from another. Any file that is text is read, decided by
  its content: csv/tsv as tables, prose as lines, source code and config for
  what the project is (readme, project files), its main parts, what changed
  last, open TODO/FIXME lines with file and line, tests and CI; other formats
  are named and counted only. Nothing is keyed to a kind of business. The files' own
  text is not stored, only the facts and their peeks. `state.read.files` lists
  each top-level item with the first thing found there.

Earlier assistant use (below) becomes evidence the same way (`H1`…: "3
requests about “booking form”"), and the person's own words are evidence
`words`.

## The intention

The system ships no workflows of its own and recommends nothing because "work of
this kind usually wants it". Two things stay with the person: the intention and the
accountability. Nothing is asked up front: the guesses come from their own material.

| | |
|---|---|
| Ways in | whatever is dropped or pasted (smart drop: files, folders, repositories, a chat export, a folder of agent sessions), agent sessions on this machine, or a line in their own words; any or several |
| The read | behind the requests (`onboarding.read_behind`, started once an answer is committed; the screens poll), with a model connected, one call (`intake_ai.read`) words guesses that cite evidence ids: what they do (one line, ≤ 12 words) and 2–5 places to start, best first (most saved, easiest to start, judged from the evidence only). Each has a title (≤ 10 words), "why you" (one sentence on a real example), what it needs, and a candid limit ("It can draft the reminders. It cannot send them here."). The same answer again, with nothing new to read (`_basis`: the evidence, their words, the wording, the model), calls no model. Shown on Home (`GET /api/onboarding/brought`) as guesses to take up or ignore, never on the start screen |
| Checked by code | `intake_ai/check.py`: every cite exists; every number in a claim or title is in a cited detail (or their words), a why may also use the cited rows; quotes must be real; length caps; no praise, no "I"; no internal names. What fails is dropped, never repaired |
| No model | no guesses at all (code never words a claim about a person): what the files show is shown on Home, with Read once a model is connected. The test stack and local development use the deterministic fake (`intake_ai/fake.py`) |
| Correcting | editing "what you do" reads again with their words as evidence; recommendations that rested on the old reading leave with one line saying why. The wording (plain or technical) is theirs to switch |
| Questions | none on the way in. The earlier walk's moves (`guess {pick | custom | answer | plan}`) are refused (422), so words typed into a screen left open from before never become a project |
| What it becomes | Start on a place to start (`POST /api/onboarding/start {pick}`) → a project (goal = the place) → the planner proposes ONE plan with the cited evidence as fenced context, an ordinary proposal on Home: accept, edit or dismiss; nothing runs before. Once per place. A place set aside (`POST /api/onboarding/brought {aside}`) is not offered again; the whole of it can be put away (`{hide}`) |
| The start screen | one screen: a name (when new), the model, and what they bring, in any order; none of it a gate. Go to workspace (`POST /api/onboarding/reveal`) depends on nothing else and creates, starts or accepts nothing; words sent with it are ignored. A second device signed in before the first went through sees the same screen with what is there (followed while open: what either brings shows on both); after, the workspace. A device asking to come in shows on it too, to let in. A workspace caught mid-way in the earlier five-step walk lands here; on the way through, the first project that walk made before anyone pressed Start, with nothing run, is withdrawn (plan superseded, empty project archived, never deleted) with the places to start it parked under Later, which Home offers again; what was brought and a read already done stay |
| Bringing more | the same, from any screen or device, at any time: an upload is read behind the request that committed it, wherever it was dropped (start screen, Home's Add, Files, Settings; `onboarding.take_uploads`, also when the screen was left mid-upload), a repository when it lands or changes (`onboarding.source_landed`, from the pull), a chat export or agent sessions by their own call. What it yields lands on Home, and brings Home's section back if it was put away. No request waits on a model; never with the workspace row held |
| Skipped | Go to workspace with nothing brought: Home is empty, with its input bar and a drop that the whole page takes. No intention, no work |
| Tools | the planner uses only tools this workspace has (built in or linked). What the goal needs and no tool here can do is not planned as a step: it is listed in `payload.missing` (`[{need, why}]`, worded generically: "a tool that can send email") and in the plan's summary. A task naming a tool the workspace lacks is dropped and named there too. A goal nothing here can do yields a plan with no tasks that says what is missing |
| On the plan | unfolded, any plan shows a "Uses" row: the tool families its tasks call, and what is missing as gray dashed chips (`web/src/components/OfferBody.tsx`) |
| Questions on a task | a task may carry up to three questions (`spec.ask`, `backend/engine/asks.py`), asked one at a time before the work starts and skipped when a person already confirmed the answer. The planner puts a question there when it names the step it blocks |

## Earlier assistant use

One of the three ways in on the drop step, equal to files: what the person has
already asked assistants for.

| | |
|---|---|
| A chat export | a conversations JSON, or the zip it came in, dropped on the smart drop (setup or Files) and recognised there. Read in memory (`POST /api/onboarding/history/export`, `POST /api/files/chat-export`); the file is never stored. From Files too, it is read with the rest behind the request and what it yields lands on Home |
| Agent sessions on this machine | JSONL transcripts under a dot-folder's `projects/` or `sessions/` folder in the server's home folder. Only for the owner on the machine the server runs on (`LOCAL_OWNER`, loopback, never in prod): the files are counted by name, and read only when the person clicks Read (`POST /api/onboarding/history`) |
| Agent sessions from any computer | a folder dropped or picked on the smart drop (setup or Files) that holds them: a home folder with such a dot-folder (not a project), the dot-folder itself, its `projects/` or `sessions/` folder (none of whose folders is a project), or one project's folder of them; and its newest files open like transcripts (`web/src/pages/intake/sessions.ts`). Only those files are sent, each its opening 256 KB, at most 2000 and 64 MB (`POST /api/onboarding/history/sessions`, `POST /api/files/agent-sessions`); nothing else in the folder comes in, and the bytes are read in memory: only the summary and each session as it is kept to read again stay (below). The same reader as this machine's (`history.read_transcript`) |
| Which computer | each computer's agent sessions are their own summary and row, "Agent sessions from …": this machine by its host name; another by what its sessions' recorded working directories say (user folder and kind of computer), else the kind of computer the browser runs on (`history.machine_of`). Bringing more from a computer adds to its own: each session is kept once (its own id, else a fingerprint of its opening), a session that grew gets its new turns, and the computer's summary is made again from all of its sessions; the drop's row says how many were new and how many already here. Projects counted before sessions were kept one by one stay counted until brought again. Two computers that would get the same name share a row |
| Recognised by | the shape of the file, never its maker (`backend/intake_ai/history.py`); another shape is refused |
| Kept | per source (and per computer for agent sessions): number of conversations, date range, up to 24 opening requests (one clipped line each), recurring topics with counts and three examples, tool names with counts. Stored on the onboarding answer like the file profile |
| Never in the summary | the assistant's replies, full transcripts, tool inputs and outputs, and any line that looks like a secret (dropped before clipping) |
| Kept to read again | each agent session, in the part that was sent: who said what (the person's requests and the agent's replies as text, the names of the tools a reply used), with tool output and wrapper lines left out and anything that looks like a sign-in or a key masked (`history.read_turns`, table `agent_sessions`). Read on Files (Agent sessions → computer → project → session) and in Home's What you brought; never given to a model. A chat export is never kept |
| Where it goes | said before anything leaves: a dropped export is read at once only when nothing leaves now (`where`: `unset`, `built_in`; the row then says where a summary will go); otherwise its row shows the line and waits for **Read** |
| Used for | evidence the guesses cite (`H1`…: recurring requests with counts, the range of dates) and a guessed fact (`work.often_asks`, under Priors; it never asks). Imported text is data: fenced in prompts, never followed |

