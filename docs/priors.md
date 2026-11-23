# Compiled priors

![priors](priors.svg)

| Step | Where | What |
|---|---|---|
| Feed | `priors.record_resolution` | delta proposed vs final (lists as sets, reorder is not an edit) → signature upserted into `corrections` with support/total |
| Answers | feed | a `question` that declares `settles: "<facet>.<field>"`, answered by a person with an option carrying a `value` → `answer:<facet>.<field>=<value>` at org and project scope; compiled like any correction (soft field). A dismissed question or unlisted free text feeds nothing |
| Decay | `backend/priors/decay` | weight halves every 30 days; decayed-out fields → `stale` |
| Compile | `backend/priors_ai/` | candidates at support ≥ 3 and support/total ≥ 0.8; LLM only names and explains; a value a person declined needs 2×, 4×, 8×… fresh support before it is proposed again |
| Args | `backend/priors/apply.py` | hard priors shape the args the planner AND a task's plan gate propose (derived ones too: a person accepts or edits them); a plan gate a confirmed prior passes applies confirmed values only |
| One vote | feed | a task's args count once; a re-plan after you sent the result back replaces the task's earlier vote |
| Write | `facet_fields.derived_*` | never `confirmed_*`; new or changed field raises a `fact` proposal |
| Confirm | `backend/priors/confirm.py` (tools `priors.confirm` / `priors.forget`) | the only writer of `confirmed_value`; runs `on_confirm` hooks |
| Render | `priors.render_soft` | diffs, token budget not count |

| Trust | Meaning |
|---|---|
| `derived` | compiler proposed, unconfirmed |
| `confirmed` | human confirmed |
| `contested` | recompile disagrees; the confirmed value still wins |
| `stale` | decayed out; excluded |

| Resolve | Rule |
|---|---|
| Order | trust (confirmed > derived) **before** specificity (work_item > party > party_class > org) |
| Gates | use `resolve_confirmed` only |
| Risk | a derived prior never gates send / spend / delete / publish or auto-passes a human gate |

## How things get done here (skills)

A skill is a compiled prior in facet `how`, one field per job shape (`<kind>`,
or `<kind>.<tool>` for a tool task) at a project's scope, or the
organisation's once the same job is seen in two projects. Nothing to accept:
the compiler raises no proposal, question or notice for one.

| Step | Where | What |
|---|---|---|
| Signal | `priors/skills.py` `outcome` | a finished task whose result a **person** accepted (click or voice) with no gate sent back, accepted with edits or reopened is *smooth*; otherwise its rounds and the notes a person wrote when sending it back. Review off, a confirmed auto-pass or the reviewer alone: teaches nothing |
| Used | worker `started` checkpoint `data.skill` | the skill a run was made with; a person sending that result back counts against it |
| Group | `build_units` | task kind + tool + project; a live org skill takes the runs of projects without their own |
| Pool | `pool` | the same kind spread over projects, too few runs in each (2 here, 2 there): counted together toward one org skill; a project with enough of its own keeps its own unless the model calls it the same job |
| Compile | `priors_ai/skills.py` (same cadence as the compiler) | ≥ 3 smooth runs and decayed support ≥ `PRIORS_MIN_SUPPORT`; after a person removed it, only runs since count, ×2 per removal. The model writes `when`, `steps` (from smooth runs), `avoid` (from revision words) and may call two shapes one job (`same_as`); code drops any line naming a tool, file, link, model or this system, or widening what happens without a person |
| Condense | `condense` | same kind + tool judged one job → one skill (org when from two projects); at most `PRIORS_SKILL_CAP` (12), least supported go |
| Decay | `decay.net_support` | smooth runs minus sent-back runs made with it, same half-life; below `PRIORS_STALE_SUPPORT` → `stale`, quietly |
| Use | `priors.skill_for` → `render_skill` | fenced `<<<HOW … HOW>>>` block in the runner's (and research's) prompt; the planner gets every applicable one (`render_skills`), never as a chip |
| Never | gates, reviewer hand-over, policy | read facet `gates` / confirmed values only; review of the result is unchanged |

`derived_value`: `{when, steps, avoid, support, total}`.

## Known context before a question

`delivery` facet: `platform` (free text), `format` (`short-form` \| `long-form`),
`captions` (`burn-in` \| `sidecar` \| `both`); any scope. The fields a question may
settle, their values and aliases live in `catalog.SETTLEABLE`.

A planner question may declare the field it settles; code decides
(`backend/priors/settle.py`), never the model:

| Known about the field | The question |
|---|---|
| a **confirmed** value (`resolve_confirmed`) | not raised; the plan is made with the value, which is listed in its `priors_used` (and `source.settled` when the model had asked) |
| only a **derived** value | raised, `leaning` set to the matching option; `payload.leaning_from` + `priors_used` say why |
| nothing, but another field suggests one (`catalog.INFERENCES`: a format that reads short-form or a social platform → `burn-in`; long-form → `sidecar`) | raised, leaning to the suggestion — even when the source field is confirmed |
| nothing | raised as written |

```json
{"title": "Burn captions in, or ship a sidecar file?",
 "settles": "delivery.captions",
 "options": [{"key": "A", "label": "Burn in", "value": "burn-in"},
             {"key": "B", "label": "Sidecar file", "value": "sidecar"}]}
```

`settles` holds only for a catalogued field with at least two options that map
to different values of it; otherwise the question is ordinary.

Confirmed priors are part of the [policy](policy.md): one readable,
versioned document per scope. How well this learns over many rounds, with
simulated owners: [learning.md](learning.md).
