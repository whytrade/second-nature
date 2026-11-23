# Policy

One readable, versioned face over what the system follows: for a scope (the
whole organisation, or one project) the ordered rules in force, as plain
sentences. Workflows as a codebase: a document you can read, diff and keep
in a repo; the system proposes changes, you merge them.

| Source | Example sentence | Comes from | Changed by |
|---|---|---|---|
| `written` | "Research needs at least two sources (require · research)" | `policy_rules` | a person: `policy.add_rule` / `policy.retire_rule` |
| `prior` | "Ops reviews in Weekly social cuts pass without asking (confirmed · 12/12)", "Transcode to 720p (confirmed)" | confirmed priors ([priors.md](priors.md)) | the confirm door (`/api/priors/{id}/confirm\|forget`) |
| `reviewer` | "The reviewer handles chore reviews in Website Refresh (earned · 94% over 12 · awaiting your confirm)" | trust scopes ([reviewer.md](reviewer.md)) | earned in shadow; handed over only once you confirm |

Derived priors are not policy: they are **pending amendments** (their `fact`
proposals), listed under `pending` as add / change / remove against the rules.

## Written rules

| Field | Rule |
|---|---|
| `text` | 3–500 chars, a person's words. Never written by a model |
| `scope` | `org` or `project:<id>`; a project's policy = its own rules + the org's (`inherited`) |
| `applies_to` | task kinds (`research`, `build`, `ops`, `chore`) or tool names; empty = anything whose words meet the rule's |
| `enforce` | `advise`: context for the planner and the reviewer. `require`: the reviewer never accepts an item the rule is about unless the evidence shows it holds, and a review a prior would skip is parked again |
| Reviewer | rules come FIRST in its context (token-budgeted); a review that contradicts a rule maps through it (reject anchor for advise, escalate for require) |
| Code check | `backend/policy/constraints.py` reads measurable phrases ("at least two sources", "longer than 60 seconds", "720p", "crf at most 26") and checks them against the evidence (`requested` args, `observed` probe / source count). Violated → failed hard check; unreadable or missing value → escalate |
| Never | a written rule auto-passes nothing by itself; `require` only makes the system ask more |

## Versions

`policy_versions` (append-only) gets a row per scope whenever that scope's own
rules change (a project's versions track its own rules; the org's are
inherited at read time). Support counts are not a change; wording and trust are.

| Cause | Hook |
|---|---|
| `confirm`, `forget` | the confirm door (`backend/priors/confirm.py`) |
| `rule_added`, `rule_retired` | the rule tools |
| `reviewer_earned`, `reviewer_demoted`, `contested` | end of every compile that changed something |

## API

| Endpoint | Shape |
|---|---|
| `GET /api/policy?scope=org\|project:<id>` | `{scope, version, rules:[{id, key, source, sentence, line, trust, support?, total?, enforce?, applies_to?, field_id?, rule_id?, editable, since, scope, inherited}], pending:[{proposal_id, sentence, kind:add\|change\|remove, scope, body}]}` (+ `name`, `org_version` for a project) |
| `GET /api/policy/history?scope=` | `{scope, versions:[{version, cause, cause_ref, created_at, rendered, diff:{added, removed, changed:[{from,to}]}}]}` newest first |
| `GET /api/policy/export?scope=` | `text/markdown`: the whole policy, stable ordering, no clock |
| `POST /api/policy/rules {scope, text, applies_to?, enforce?}` | 201 `{rule, version}` |
| `DELETE /api/policy/rules/{id}` | `{rule, version}` (retired, kept in history) |

No import in v1. Code: `backend/policy/`, `backend/tools/policy.py`,
`backend/routers/policy.py`; tests: `tests/integration/test_policy.py`.
