"""The skill pass of the priors compiler: how a kind of job gets done here
(facet ``how``; the signal and the checks live in ``backend/priors/skills.py``).
Same cadence as the rest of the compiler: ``agent.compile`` runs it, and
``maybe_compile`` decides when.

* **Code selects and counts.** Finished runs a person reviewed are grouped by
  job shape (the job's words, or kind + tool; then project). A shape gets a
  skill once ``PRIORS_SKILL_MIN_RUNS`` (3) of them went through as first
  handed in and their decayed support (``decay.net_support``) reaches
  ``PRIORS_MIN_SUPPORT`` — or at once when a person sent one back with words
  and then accepted it (what they asked for is the strongest signal there
  is: the next run of the same job is made with it, whatever the project).
  Runs of the same kind spread over projects, too few in each, count together
  toward one organisation shape (``skills.pool``); a project with enough of
  its own keeps its own shape unless the model calls it the same job.
  After a person removed a skill only runs since count, and it needs 2×, 4×…
  as many before it comes back.
* **The model words.** One JSON call names each shape (``when``), writes the
  ``steps`` from what ran on the smooth runs, folds the words people used when
  sending work back into ``avoid``, and may say a shape is the same job as
  another (``same_as``). It is called only when a shape's evidence changed.
  When it gives nothing usable (a small model), code writes the skill from
  what it has: the job as people asked for it and their own words when they
  sent it back; a skill already written keeps its words.
* **Code validates and condenses.** Lines that are too long, name a tool, a
  file, a link, a model or this system, or widen what may happen without a
  person are dropped (``skills.clean_skill``). Shapes of the same kind and
  tool that the model calls one job become one skill (the organisation's when
  they come from different projects), so a shape that overlaps a skill
  updates it instead of adding one. At most ``PRIORS_SKILL_CAP`` (12): the
  least supported go. A skill whose support decays below
  ``PRIORS_STALE_SUPPORT`` and that no longer has enough to stand on (runs
  made with it keep being sent back, or the job stopped coming) goes
  ``stale``.
* **Nothing to accept.** No proposal, question or notification is ever raised
  for a skill. It shapes how a draft is made; review of the result is
  unchanged.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import db
from ..llm import get_llm, llm_config, record_usage
from ..priors import config, skills, store
from ..priors.skills import FACET, Key, Planned, Unit

log = logging.getLogger(__name__)

APP = "priors_ai"
PROMPT = (Path(__file__).parent / "prompt" / "skills.md").read_text(encoding="utf-8")
MAX_SHAPES = 8  # per model call; the rest wait for the next compile
MAX_RUNS_SHOWN = 5
MAX_NOTES_SHOWN = 6
TAUGHT_MIN = 0.5  # decayed support a skill learned from send-backs needs to stand

SCHEMA = {
    "type": "object",
    "properties": {
        "skills": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "shape": {"type": "string"},
                    "when": {"type": "string"},
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "avoid": {"type": "array", "items": {"type": "string"}},
                    "same_as": {"type": ["string", "null"]},
                },
                "required": ["shape", "when", "steps"],
            },
        }
    },
    "required": ["skills"],
}


def _key(row: dict[str, Any]) -> Key:
    return (row["field"], row["scope_kind"], row["scope_ref"])


def _live(row: dict[str, Any]) -> bool:
    return (
        row["forgotten_at"] is None
        and row["trust"] != "stale"
        and skills.words_of(store.effective_value(row)) is not None
    )


def backoff(n_removed: int) -> int:
    """Runs needed after ``n`` removals: 1×, 2×, 4×… (as for declined facts)."""
    return 2 ** min(n_removed, 6)


@dataclass
class Draft:
    """A shape that needs words from the model: new, or a skill whose
    evidence changed."""

    id: str
    unit: Unit
    row: dict[str, Any] | None = None
    targets: list[str] = field(default_factory=list)


def banned_names(conn) -> set[str]:
    """Names a person must never meet in a skill: every tool's name and the
    model names this workspace is set up with."""
    from .. import tools  # noqa: PLC0415

    names: set[str] = set()
    try:
        regs = [*tools.list_tools(), *tools.tenant_tools(conn)]
    except Exception:  # noqa: BLE001 — the pattern checks still apply
        regs = []
    for r in regs:
        names.add(r.name.lower())
    try:
        cfg = llm_config(conn)
    except Exception:  # noqa: BLE001
        cfg = {}
    routes = [cfg.get("default_model") or "", *(cfg.get("apps") or {}).values()]
    for route in routes:
        for part in str(route).replace("@", ":").split(":"):
            part = part.strip().lower()
            if len(part) >= 3 and part not in ("cli", "http", "https"):
                names.add(part)
    return names


def _project_names(conn, units: list[Unit]) -> dict[str, str]:
    ids = sorted({p for u in units for p in u.projects()})
    if not ids:
        return {}
    rows = db.query(conn, "SELECT id, name FROM projects WHERE id = ANY(%s::uuid[])", (ids,))
    return {str(r["id"]): r["name"] for r in rows}


def _tool_words(conn, tool: str | None) -> str | None:
    if not tool:
        return None
    from .. import tools  # noqa: PLC0415

    try:
        return tools.get(tool, conn).description[:160]
    except Exception:  # noqa: BLE001
        return "a tool step"


def _defang(text: str) -> str:
    return str(text).replace("<<<", "‹‹‹").replace(">>>", "›››")


def _shape_payload(conn, d: Draft, names: dict[str, str]) -> dict[str, Any]:
    f, sk, sr = d.unit.key
    if sk == "org":
        where = "several projects"
    else:
        where = names.get(sr.split(":", 1)[-1], "one project")
    kind = (d.unit.outcomes[0].kind if d.unit.outcomes else f.split(".", 1)[0])
    tool = d.unit.outcomes[0].tool if d.unit.outcomes else None
    smooth = sorted(d.unit.smooth, key=lambda o: o.at, reverse=True)[:MAX_RUNS_SHOWN]
    out: dict[str, Any] = {
        "id": d.id,
        "kind": kind,
        "project": where,
        "smooth": [{"asked": _defang(o.asked), "result": _defang(o.result)} for o in smooth],
        "revised": [_defang(n) for n in d.unit.notes()[:MAX_NOTES_SHOWN]],
        "targets": d.targets,
    }
    step = _tool_words(conn, tool)
    if step:
        out["step"] = _defang(step)
    if d.row is not None:
        words = skills.words_of(store.effective_value(d.row))
        if words:
            out["current"] = {k: words[k] for k in ("when", "steps", "avoid")}
    return out


def _ask_model(conn, drafts: list[Draft], refs: dict[str, dict[str, Any]]) -> dict[str, dict]:
    """shape id → the model's raw item ({} on any failure)."""
    if not drafts:
        return {}
    names = _project_names(conn, [d.unit for d in drafts])
    payload = {
        "shapes": [_shape_payload(conn, d, names) for d in drafts],
        "skills": [
            {"id": rid, **{k: v for k, v in (skills.words_of(store.effective_value(row)) or {}).items()
                           if k in ("when", "steps")}}
            for rid, row in refs.items()
        ],
    }  # fmt: skip
    try:
        llm = get_llm(APP, conn)
        result = llm.complete(PROMPT, json.dumps(payload, default=str), json_schema=SCHEMA,
                              max_tokens=1600)  # fmt: skip
        record_usage(conn, APP, result)
    except Exception:  # noqa: BLE001 — what is stored stays as it was
        log.exception("priors_ai: wording skills failed")
        return {}
    data = result.data if isinstance(result.data, dict) else {}
    out: dict[str, dict] = {}
    for item in data.get("skills") or []:
        if isinstance(item, dict) and isinstance(item.get("shape"), str):
            out.setdefault(item["shape"], item)
    return out


def _value(words: dict[str, Any], unit: Unit) -> dict[str, Any]:
    return {
        "when": words["when"],
        "steps": list(words["steps"]),
        "avoid": list(words.get("avoid") or []),
        "support": unit.support,
        "total": unit.total,
    }


def code_words(unit: Unit, names: set[str]) -> dict[str, Any] | None:
    """A skill written by code when the model gave nothing usable: the job as
    people asked for it (the newest request's words) and what they asked for
    when they sent it back, in their own words. None when they said nothing."""
    avoid = skills.clean_lines(unit.notes(), skills.MAX_AVOID, names)
    if not avoid:
        return None
    newest = max(unit.outcomes, key=lambda o: o.at, default=None)
    when = skills.clean_line(newest.title if newest else "", limit=skills.MAX_WHEN, names=names)
    if not when:
        words = skills.field_words(unit.key[0])
        when = " ".join(sorted(words)).capitalize() if words else "This kind of job"
    return {"when": when.rstrip("."), "steps": [], "avoid": avoid}


def _with_notes(words: dict[str, Any], unit: Unit, names: set[str]) -> dict[str, Any]:
    """A model that gave no ``avoid`` while people did ask for changes: their
    own words (validated) stand in."""
    if words.get("avoid") or not unit.notes():
        return words
    return {**words, "avoid": skills.clean_lines(unit.notes(), skills.MAX_AVOID, names)}


def compile_skills(conn, session=None, now: datetime | None = None) -> int:
    """Recompile every skill for this tenant. Returns how many were added,
    reworded or dropped. Writes derived columns only; raises nothing."""
    cfg = config.get()
    now = now or datetime.now(UTC)
    since = now - timedelta(days=cfg.half_life_days * skills.WINDOW_HALF_LIVES)
    rows = skills.skill_rows(conn)
    live = {_key(r): r for r in rows if _live(r)}
    removed = skills.forget_counts(conn)
    # a request in the Inbox (typed on Home) belongs to the workspace, not a project
    workspace = {str(r["id"]) for r in db.query(conn, "SELECT id FROM projects WHERE is_inbox")}

    def related(key: Key) -> list[dict[str, Any]]:
        f, sk, sr = key
        return [r for r in rows if r["field"] == f and (r["scope_kind"], r["scope_ref"]) in
                ((sk, sr), ("org", ""))]  # fmt: skip

    def cutoff(key: Key) -> datetime | None:
        return max((r["forgotten_at"] for r in related(key) if r["forgotten_at"]), default=None)

    units = skills.build_units(
        skills.load_outcomes(conn, since), skills.load_revisions(conn, since), set(live), cutoff,
        workspace,
    )

    def enough(unit: Unit) -> bool:
        removals = sum(removed.get(str(r["id"]), 0) for r in related(unit.key))
        need = cfg.skill_min_runs * backoff(removals)
        if unit.support >= need and unit.net(now) >= cfg.min_support:
            return True
        # accepted after a person said what to change: that alone is enough
        return len(unit.taught) >= backoff(removals) and unit.net(now) >= TAUGHT_MIN

    planned: dict[Key, Planned] = {}
    to_stale: dict[str, dict[str, Any]] = {}
    drafts: list[Draft] = []
    for key, row in live.items():
        unit = units.get(key) or Unit(key)
        net = unit.net(now)
        if net < cfg.stale_support and not enough(unit):
            to_stale[str(row["id"])] = row
            continue
        evidence = unit.evidence()
        p = Planned(key, net, unit.support, str(row["id"]), None, evidence, unit.total)
        planned[key] = p
        if (list(row["derived_evidence"] or []) != evidence
                or (row["derived_support"], row["derived_total"]) != (unit.support, unit.total)):  # fmt: skip
            drafts.append(Draft(f"k{len(drafts) + 1}", unit, row))

    for key, unit in units.items():
        if key not in live and enough(unit):
            drafts.append(Draft(f"s{len(drafts) + 1}", unit))
    # the same kind of job spread over projects, too few runs in each: together
    for unit in skills.pool(units, set(live), enough).values():
        if enough(unit):
            drafts.append(Draft(f"s{len(drafts) + 1}", unit))

    # the model words at most MAX_SHAPES per compile, best supported first
    drafts.sort(key=lambda d: (-d.unit.net(now), d.unit.key))
    asked, waiting = drafts[:MAX_SHAPES], drafts[MAX_SHAPES:]
    refs: dict[str, dict[str, Any]] = {}  # target id → an existing skill row
    ids_by_key = {d.unit.key: d.id for d in asked}
    for d in asked:
        if d.row is not None:
            continue  # already a skill: it is the one others merge into
        f = d.unit.key[0]
        for other in asked:
            if other is not d and other.unit.key[0] == f:
                d.targets.append(other.id)
        for key, row in live.items():
            if key[0] == f and key != d.unit.key and key not in ids_by_key:
                rid = next((i for i, r in refs.items() if r is row), f"x{len(refs) + 1}")
                refs[rid] = row
                d.targets.append(rid)
    said = _ask_model(conn, asked, refs)
    names = banned_names(conn)

    words: dict[str, dict[str, Any] | None] = {}
    links: dict[str, str] = {}
    for d in asked:
        item = said.get(d.id) or {}
        words[d.id] = skills.clean_skill(item, names)
        if words[d.id] is None and d.row is None:
            words[d.id] = code_words(d.unit, names)  # the model gave nothing usable
        target = item.get("same_as")
        if d.row is None and isinstance(target, str) and target in d.targets:
            links[d.id] = target

    # updates to existing skills: new words, or the old ones with new counts
    for d in asked + waiting:
        if d.row is None:
            continue
        w = (words.get(d.id) or skills.words_of(store.effective_value(d.row))
             or code_words(d.unit, names))  # fmt: skip
        if w is not None:
            planned[d.unit.key].value = _value(_with_notes(w, d.unit, names), d.unit)

    # new shapes: alone, or merged with the same job elsewhere
    by_id = {d.id: d for d in asked}
    for group in skills.merge_groups([d.id for d in asked if d.row is None], links):
        new = [by_id[i] for i in group if i in by_id and by_id[i].row is None]
        old = [refs[i] for i in group if i in refs] + [
            by_id[i].row for i in group if i in by_id and by_id[i].row is not None
        ]
        if not new:
            continue
        source = next((d for d in new if d.id in links and words.get(d.id)), None) or next(
            (d for d in new if words.get(d.id)), None
        )
        if source is None:
            continue  # nothing valid to write: try again next compile
        f = new[0].unit.key[0]
        keys = {d.unit.key for d in new} | {_key(r) for r in old}
        target: Key = (f, "org", "") if len(keys) > 1 else new[0].unit.key
        unit = skills.merge_units(
            target, [d.unit for d in new] + [units.get(_key(r)) or Unit(_key(r)) for r in old]
        )
        w = dict(words[source.id])
        avoid = list(w["avoid"])
        for d in new:
            avoid += (words.get(d.id) or {}).get("avoid") or []
        for r in old:
            avoid += (skills.words_of(store.effective_value(r)) or {}).get("avoid") or []
        w["avoid"] = skills.clean_lines(avoid, skills.MAX_AVOID, names)
        for r in old:
            if _key(r) != target:
                planned.pop(_key(r), None)
                to_stale[str(r["id"])] = r  # taken in by the merged skill
        existing = next((r for r in rows if _key(r) == target), None)
        planned[target] = Planned(
            target, unit.net(now), unit.support,
            str(existing["id"]) if existing is not None and _key(existing) in live else None,
            _value(_with_notes(w, unit, names), unit), unit.evidence(), unit.total,
        )  # fmt: skip

    kept, dropped = skills.condense(planned.values(), cfg.skill_cap)
    for p in dropped:
        if p.row_id is not None:
            to_stale[p.row_id] = live[p.key]

    changed = 0
    for p in kept:
        if p.value is None:
            continue
        row, change = store.upsert_derived(
            conn,
            facet=FACET,
            field=p.key[0],
            value=p.value,
            scope_kind=p.key[1],
            scope_ref=p.key[2],
            mode="soft",
            label=p.value["when"][:80],
            support=p.support,
            total=p.total,
            evidence=p.evidence,
            reason=_reason_for(p),
            source="compiler",
        )
        to_stale.pop(str(row["id"]), None)
        if change in store.RAISES:  # counted only: a skill raises nothing
            changed += 1
    for fid in to_stale:
        # only an unconfirmed skill decays away (as with every prior)
        changed += db.execute(
            conn, "UPDATE facet_fields SET trust = 'stale' WHERE id = %s AND trust = 'derived'",
            (fid,),
        )  # fmt: skip
    return changed


def _reason_for(p: Planned) -> str:
    if p.total:
        return f"{p.support} of {p.total} finished runs went through as first handed in."
    return "Kept from earlier runs."
