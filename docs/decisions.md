# Decision-first tracking

![decisions](decisions.svg)

| Concept | Detail |
|---|---|
| Tree | project → milestone → task → run; every tenant has an Inbox project |
| Ref | `<PROJECT KEY>-<seq>`, e.g. `DEMO-4` |
| Stages | plan → run → review → approve; `gate_policy` marks which need a human (default plan + review) |
| Auto-pass | only via a **confirmed** prior `gates.auto_pass.<stage>.<kind>`; leaves an `auto_approved` checkpoint |
| Checkpoints | append-only journal of every step, visible as it happens (run progress is written on its own connection; a rolled-back tool appends `failed`, never deletes); stale after `STALE_MINUTES` of real silence |
| Reviewer | decides review/approve gates you hand over (`POST /api/delegate`) or a **confirmed** prior covers; `decided_via` delegate/prior, a `delegated` receipt, undo within 24 h; never fed to the priors. See [reviewer.md](reviewer.md) |

| Stratum | Shows |
|---|---|
| NEEDS YOU | pending proposals and stale tasks, each with one verb |
| IN FLIGHT | latest checkpoint per running task |
| DONE TODAY | a count, expandable; each item says if the reviewer decided it (`delegated`, `reason`) and lists its `artifact_ids` |
| RESULTS | the latest 12 outputs (files + saved findings), newest first; video posters via `GET /api/artifacts/{id}/poster` |
| STATS | last 14 days: decided, done, queue size, spend, reviewer-decided; reviewer agreement |

| Proposal kind | Verb | On accept |
|---|---|---|
| plan | Accept | milestones + tasks spawn |
| change | Review | task done |
| scope | Accept | task created at destination |
| insight | Review | saved as finding |
| risk | Accept | acknowledged |
| blocker | Accept | unblocked, re-queued |
| question | Answer | answered, re-queued |
| fact | Accept | priors confirm door |

A `question` the planner raised with a plan, answered while that plan is
pending, re-proposes the plan with the answer (old plan `superseded`); answered
after the plan was accepted, it is added to the plan's open tasks
(`spec.answers`). An edited tool arg that a task title names ("…1080p…")
retitles the task on accept; that rewrite is not a correction of its own.

Before a planner question is raised, code checks what is known about the
field it says it settles (`settles`, e.g. `delivery.captions`): a confirmed
prior answers it (no question; the plan lists the prior under "why this"), an
unconfirmed one only sets the `leaning`, and an answer a person gives is fed
to the priors so the same answer three times becomes a fact to confirm. See
[priors.md](priors.md#known-context-before-a-question). The reviewer never
answers questions.

Interface laws: attention must not scale with task count · one verb per item · labels are checkable facts, never self-praise.

## Lenses: the same work, looked at another way

A task may carry three optional facts: **when** it is meant to happen (`on_day`, with an
optional time range), **where** (`place`: an address or a site name; a task without one
reads its milestone's) and **who** (`assignee_person_id`). They are set through the audited
`tasks.create` / `tasks.update` / `milestones.update`, or by a plan when the goal states
them. Nothing guesses them: the planner copies a date, place or person only when the goal
names it.

A lens lays the same tasks out by one of those facts. It adds no workflow and belongs to no
kind of business.

| Lens | Answers | Offered when |
|---|---|---|
| List | what exists, by milestone (project) or in flight (Home) | always |
| Schedule | who is where on which day this week | some task has a day |
| Places | what is happening at each place, and who is on it | some task has a place |

- A lens whose data does not exist is absent, not disabled. With only the list, no switch is drawn.
- Each project remembers its lens (`projects.lens`); the workspace remembers one for Home's
  "In flight" (`tenants.settings.home_lens`, owner only). Both through the audited `lenses.set`.
  A remembered lens whose data has gone falls back to the list.
- Schedule: one row per person; work nobody is on sits in a row for its job. Today is a
  column of a different tone. What has no day yet stays below as the usual rows. On a phone
  the same week reads day under day.
- Places is a grouped view drawn from our own data. No map tiles, no outside requests.
- A block or row opens its task in place, like any other row.
- "Needs you" is not a lens: one list, one verb per item.
- Feeds: `GET /api/lens/schedule?start=YYYY-MM-DD[&project_id=]`, `GET /api/lens/places[?project_id=]`;
  `lens` and `lenses` come with `GET /api/home` and `GET /api/projects/{id}`; `PUT /api/lens`.
- The demos differ because their work differs: the plumbing firm's week has days, addresses
  and people, so Jobs, Call-outs and Home open as a week; the studio has one dated delivery
  and stays a list.
