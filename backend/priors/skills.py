# OWNER: PRIORS
"""How a kind of job gets done here: a compiled prior in facet ``how``.

A skill is an ordinary facet field, not a new kind of object. One field per
job shape: ``job.<words>`` for a task that runs instructions — what it asks
for, in its own words without names, dates or the task's kind ("Write this
week's update for Client A" and "… for Client C" are ``job.client-update``;
a request typed on Home and one made in a project are the same job) —
``<task kind>.<tool>`` for a tool task; at the scope of the project its runs
came from (``party``/``project:<id>``; a request in the Inbox belongs to the
workspace: ``org``), or the organisation's once the same job was seen in
more than one project — including when no one project has enough runs alone
and together they do (``pool``). ``derived_value`` (compiler-owned)::

    {"when": "<one line: what kind of job this is>",
     "steps": ["<short imperative line>", ...],
     "avoid": ["<what people asked to change, in their terms>", ...],
     "support": <finished runs that went through as first handed in>,
     "total": <finished runs a person reviewed>}

The signal is read from rows the workspace already keeps, nothing else:

* **A finished task's outcome** (``outcome``): its review / approval gate
  proposals. *Smooth* = a person (clicked or said) accepted the result, no
  gate on it was sent back or accepted with edits, none was reopened.
  Otherwise its rounds are those gates, and the revision words are the notes
  a person left when sending it back: a result accepted after a send-back
  with words *taught* how the job is done (the strongest signal there is). A
  send-back about which files were used, and nothing else, is not a round.
  A result no person reviewed (review off, or decided by the reviewer alone)
  teaches nothing.
* **A plan is one job.** The steps of a plan (``engine.chain``) are one piece
  of work and a person reviews its outcome once, at its last step: an
  earlier step has no review of its own, so it is no outcome; the last step's
  outcome is the plan's, its job shape the plan's (its project's name), what
  was asked every step's title, the result the one the person accepted. Every
  step of the plan runs with that job's skill.
* **Which skill a run was made with**: the run's ``started`` checkpoint
  (``data.skill``, written by the worker). A person sending back a result made
  with a skill counts against that kind of job (``Revision``), whether or not
  the task has finished yet.

Use: ``match`` finds the skill for a task the runner takes (the same job by
its words; its project's, else the workspace's), adding what people asked
for when sending the same job back in other projects; it is rendered as
fenced guidance (``render.render_skill``). Never a gate: gates, the reviewer
hand-over and the policy read facet ``gates`` / confirmed values only; no code
path there reads ``how``. Compiling lives in ``backend/priors_ai/skills.py``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .. import db
from . import decay

FACET = "how"
PERSON = ("human", "voice")
GATE_SQL = "(starts_with(p.signature, 'gate:review:') OR starts_with(p.signature, 'gate:approve:'))"
MAX_WHEN = 100
MAX_LINE = 120
MAX_STEPS = 6
MAX_AVOID = 4
MAX_NOTE = 200
MAX_TEXT = 400
EVIDENCE_CAP = 40
# Runs older than this many half-lives weigh under 0.4%: not read at all;
# and at most the newest MAX_READ finished tasks / sent-back results.
WINDOW_HALF_LIVES = 8
MAX_READ = 2000

Key = tuple[str, str, str]  # (field, scope_kind, scope_ref)


JOB = "job."
MAX_JOB_WORDS = 4


def field_for(kind: str, tool: str | None = None) -> str:
    return f"{kind}.{tool}" if tool else kind


def task_shape(task: dict[str, Any]) -> tuple[str, str | None]:
    spec = task.get("spec") if isinstance(task.get("spec"), dict) else {}
    tool = spec.get("tool")
    return task["kind"], (tool if isinstance(tool, str) and tool else None)


def job_words(title: Any) -> frozenset[str]:
    """What a request asks for, without names, dates or verbs of doing:
    "Write this week's update for Client A" → {client, update}."""
    from ..engine.choose import keys_of  # noqa: PLC0415

    keys, joined = keys_of(str(title or ""))
    names = {w + n for w, n in joined}
    words = sorted(k for k in keys - names if k.isalpha())
    return frozenset(words[:MAX_JOB_WORDS])


def job_field(task: dict[str, Any]) -> str:
    """The skill field of a task's job shape (see the module docstring); a
    step of a plan (``plan``, set by ``chain.with_plan``) has its plan's."""
    kind, tool = task_shape(task)
    if tool:
        return field_for(kind, tool)
    plan = task.get("plan") if isinstance(task.get("plan"), dict) else None
    words = job_words(plan["title"] if plan else task.get("title"))
    return JOB + "-".join(sorted(words)) if words else kind


def job_title(task: dict[str, Any]) -> str:
    """What the job is called: its plan's name for a step of a plan."""
    plan = task.get("plan") if isinstance(task.get("plan"), dict) else None
    return str((plan or {}).get("title") or task.get("title") or "")


def field_words(field_name: str) -> frozenset[str] | None:
    if not field_name.startswith(JOB):
        return None
    return frozenset(w for w in field_name[len(JOB):].split("-") if w)


def same_job(a: str, b: str) -> bool:
    """Two fields are the same job: equal, or their words mostly the same
    (half or more shared, or one says all the other does)."""
    if a == b:
        return True
    wa, wb = field_words(a), field_words(b)
    if not wa or not wb:
        return False
    shared = len(wa & wb)
    return shared > 0 and (shared * 2 >= len(wa | wb) or wa <= wb or wb <= wa)


def canonical(field_name: str, known: list[str]) -> str:
    """The first known field of the same job, else the field itself."""
    return next((k for k in known if same_job(field_name, k)), field_name)


def project_scope(project_id: Any) -> tuple[str, str]:
    return ("party", f"project:{project_id}")


# --- the signal ----------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """A finished task whose result a person reviewed."""

    task_id: str
    project_id: str
    kind: str
    tool: str | None
    smooth: bool
    rounds: int
    notes: tuple[str, ...]
    at: datetime  # the last decision on its result
    evidence: tuple[str, ...]  # the gate proposals decided on it
    asked: str = ""
    result: str = ""
    field: str = ""  # its job shape (``job_field``)
    title: str = ""

    @property
    def taught(self) -> bool:
        """Accepted after a person sent it back with words."""
        return not self.smooth and bool(self.notes)


@dataclass(frozen=True)
class Revision:
    """A result made with a skill that a person sent back (or accepted only
    after editing it)."""

    proposal_id: str
    project_id: str
    kind: str
    tool: str | None
    at: datetime
    note: str | None = None
    field: str = ""


def by_person(g: dict[str, Any]) -> bool:
    via = g.get("decided_via")
    return via in PERSON or (via is None and g.get("decided_by_user_id") is not None)


def revised(g: dict[str, Any]) -> bool:
    """A person asked for the result to change. A send-back over WHICH of
    their files the run used ("wrong week"; told apart by what the run
    recorded it used) is not about how the work was done: it does not count."""
    if g.get("status") == "rejected":
        from ..engine.choose import about_files_only  # noqa: PLC0415

        return not about_files_only(g.get("decision_note"), g.get("payload"))
    return g.get("status") == "accepted" and bool(g.get("edited"))


def note_words(note: Any) -> str | None:
    """The words of a revision request, or None when there are none."""
    if not isinstance(note, str):
        return None
    text = " ".join(note.split())
    if not text or text.lower().strip(".!") in ("rejected", "reject", "no", "redo", "sent back"):
        return None
    return text[:MAX_NOTE]


def _plain_args(args: Any) -> str:
    """Tool args as plain words: numbers, yes/no and short words only (never a
    file, a path or a link)."""
    out = []
    for k, v in (args or {}).items() if isinstance(args, dict) else []:
        if isinstance(v, bool):
            out.append(f"{k} {'yes' if v else 'no'}")
        elif isinstance(v, (int, float)):
            out.append(f"{k} {v}")
        elif isinstance(v, str) and v and len(v) <= 40 and not re.search(r"[./\\:@]", v):
            out.append(f"{k} {v}")
    return ", ".join(out)


def asked_text(task: dict[str, Any]) -> str:
    plan = task.get("plan") if isinstance(task.get("plan"), dict) else None
    if plan:  # the whole piece of work: its name and its steps, in order
        steps = "; ".join(str(s).strip() for s in plan.get("steps") or [] if str(s).strip())
        return " — ".join(p for p in (str(plan.get("title") or "").strip(), steps) if p)[:MAX_TEXT]
    spec = task.get("spec") if isinstance(task.get("spec"), dict) else {}
    title = str(task.get("title") or "").strip()
    parts = [title]
    instructions = spec.get("instructions")
    if isinstance(instructions, str) and instructions.strip() and instructions.strip() != title:
        parts.append(instructions.strip())
    elif task.get("description"):
        parts.append(str(task["description"]).strip())
    if spec.get("tool"):
        parts.append(_plain_args(spec.get("args")))
    return " — ".join(p for p in parts if p)[:MAX_TEXT]


def result_text(g: dict[str, Any]) -> str:
    payload = g.get("payload") if isinstance(g.get("payload"), dict) else {}
    parts = [str(g.get("title") or "").strip(), str(g.get("body") or "").strip()]
    for k in ("summary", "finding"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip() and v.strip() not in parts:
            parts.append(v.strip())
    return " — ".join(p for p in parts if p)[:MAX_TEXT]


def outcome(task: dict[str, Any], gates: list[dict[str, Any]]) -> Outcome | None:
    """A finished task's outcome from its review / approval gate proposals, or
    None when it is not finished or no person accepted its result."""
    if task.get("status") != "done":
        return None
    decided = sorted(
        (g for g in gates if g.get("status") in ("accepted", "rejected") and g.get("decided_at")),
        key=lambda g: (g["decided_at"], str(g.get("id"))),
    )
    accepted = [g for g in decided if g["status"] == "accepted" and by_person(g)]
    if not accepted:
        return None
    rounds = [g for g in decided if revised(g)]
    reopened = any(g.get("reopened_at") is not None for g in gates)
    notes: list[str] = []
    for g in rounds:
        words = note_words(g.get("decision_note")) if by_person(g) else None
        if words and words not in notes:
            notes.append(words)
    kind, tool = task_shape(task)
    return Outcome(
        task_id=str(task["id"]),
        project_id=str(task["project_id"]),
        kind=kind,
        tool=tool,
        smooth=not rounds and not reopened,
        rounds=len(rounds) + (1 if reopened else 0),
        notes=tuple(notes),
        at=decided[-1]["decided_at"],
        evidence=tuple(str(g["id"]) for g in decided),
        asked=asked_text(task),
        result=result_text(accepted[-1]),
        field=job_field(task),
        title=job_title(task)[:MAX_TEXT],
    )


def revision(row: dict[str, Any]) -> Revision | None:
    """A gate decided on a run made with a skill → a Revision when a person
    sent it back (or edited it before accepting)."""
    if not (revised(row) and by_person(row) and row.get("decided_at")):
        return None
    kind, tool = task_shape(row)
    return Revision(
        proposal_id=str(row["id"]),
        project_id=str(row["project_id"]),
        kind=kind,
        tool=tool,
        at=row["decided_at"],
        note=note_words(row.get("decision_note")),
        field=job_field(row),
    )


# --- grouping ------------------------------------------------------------------


def unit_key(f: str, project_id: Any, live: set[Key], workspace: set[str] = frozenset()) -> Key:
    """Where a run of this shape counts: its project's skill if one is live,
    else the organisation's if one is live, else its project's (new) shape —
    the organisation's for a request in the Inbox (``workspace``)."""
    own = (f, *project_scope(project_id))
    if own in live:
        return own
    if (f, "org", "") in live or str(project_id) in workspace:
        return (f, "org", "")
    return own


@dataclass
class Unit:
    key: Key
    outcomes: list[Outcome] = field(default_factory=list)
    against: list[Revision] = field(default_factory=list)

    @property
    def smooth(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.smooth]

    @property
    def taught(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.taught]

    @property
    def support(self) -> int:
        return len(self.smooth)

    @property
    def total(self) -> int:
        return len(self.outcomes)

    def net(self, now: datetime | None = None) -> float:
        """Runs that went through, and runs accepted after people said what to
        change, minus runs made with it that were sent back."""
        good = [o.at for o in self.smooth] + [o.at for o in self.taught]
        return decay.net_support(good, [r.at for r in self.against], now)

    def notes(self) -> list[str]:
        """Revision words, newest first, once each."""
        dated = [(o.at, n) for o in self.outcomes for n in o.notes]
        dated += [(r.at, r.note) for r in self.against if r.note]
        out: list[str] = []
        for _, n in sorted(dated, key=lambda x: x[0], reverse=True):
            if n.lower() not in {x.lower() for x in out}:
                out.append(n)
        return out

    def evidence(self) -> list[str]:
        """Proposal ids this rests on, oldest first (capped)."""
        dated = [(o.at, e) for o in self.outcomes for e in o.evidence]
        dated += [(r.at, r.proposal_id) for r in self.against]
        seen: list[str] = []
        for _, e in sorted(dated):
            if e not in seen:
                seen.append(e)
        return seen[-EVIDENCE_CAP:]

    def projects(self) -> set[str]:
        return {o.project_id for o in self.outcomes} | {r.project_id for r in self.against}


def build_units(
    outcomes: Iterable[Outcome],
    revisions: Iterable[Revision],
    live: set[Key],
    cutoff: Callable[[Key], datetime | None] = lambda _k: None,
    workspace: set[str] = frozenset(),
) -> dict[Key, Unit]:
    """Group by job shape (the job's words, or kind + tool; then project; a
    live organisation skill takes the runs of every project without its own;
    the Inbox's are the organisation's). The same job in other words joins
    the first shape named so (a live skill's first). ``cutoff``: runs decided
    at or before it do not count (a person removed that skill)."""
    outcomes, revisions = list(outcomes), list(revisions)
    known: list[str] = list(dict.fromkeys(k[0] for k in sorted(live)))
    for x in sorted([*outcomes, *revisions], key=lambda x: x.at):
        f = x.field or field_for(x.kind, x.tool)
        if canonical(f, known) == f and f not in known:
            known.append(f)
    units: dict[Key, Unit] = {}
    for o in outcomes:
        k = unit_key(canonical(o.field or field_for(o.kind, o.tool), known), o.project_id, live,
                     workspace)  # fmt: skip
        cut = cutoff(k)
        if cut is None or o.at > cut:
            units.setdefault(k, Unit(k)).outcomes.append(o)
    for r in revisions:
        k = unit_key(canonical(r.field or field_for(r.kind, r.tool), known), r.project_id, live,
                     workspace)  # fmt: skip
        cut = cutoff(k)
        if cut is None or r.at > cut:
            units.setdefault(k, Unit(k)).against.append(r)
    return units


def merge_units(key: Key, units: Iterable[Unit]) -> Unit:
    out = Unit(key)
    seen_o: set[str] = set()
    seen_r: set[str] = set()
    for u in units:
        for o in u.outcomes:
            if o.task_id not in seen_o:
                seen_o.add(o.task_id)
                out.outcomes.append(o)
        for r in u.against:
            if r.proposal_id not in seen_r:
                seen_r.add(r.proposal_id)
                out.against.append(r)
    return out


def pool(
    units: dict[Key, Unit], live: set[Key], enough: Callable[[Unit], bool]
) -> dict[Key, Unit]:
    """The same kind of job spread over projects, too few runs in any one of
    them (``enough`` says when one project's runs would do alone): one
    organisation unit per field, from every project unit of it that is neither
    a live skill nor enough alone — so 2 smooth runs here and 2 there count
    together. Only where no organisation skill of that field is live (its
    runs are already counted there), and only across two projects or more.
    A project that is enough alone keeps its own shape: it joins the pooled
    one only when the model says it is the same job (``same_as``)."""
    by_field: dict[str, list[Unit]] = {}
    for key, u in units.items():
        f, scope_kind, _ = key
        if scope_kind != "party" or key in live or (f, "org", "") in live or enough(u):
            continue
        by_field.setdefault(f, []).append(u)
    out: dict[Key, Unit] = {}
    for f, us in by_field.items():
        if len({p for u in us for p in u.projects()}) >= 2:
            out[(f, "org", "")] = merge_units((f, "org", ""), us)
    return out


def merge_groups(ids: list[str], same_as: dict[str, str]) -> list[list[str]]:
    """Ids linked by ``same_as`` (either direction, transitively) as groups,
    each in first-seen order; targets that are not in ``ids`` join too."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    order: list[str] = []
    for i in ids:
        find(i)
        order.append(i)
    for a, b in same_as.items():
        if b not in order:
            order.append(b)
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
    groups: dict[str, list[str]] = {}
    for i in order:
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


# --- condensing ----------------------------------------------------------------


@dataclass
class Planned:
    key: Key
    net: float
    support: int
    row_id: str | None = None  # an existing field
    value: dict[str, Any] | None = None  # None: keep what is stored
    evidence: list[str] = field(default_factory=list)
    total: int = 0


def condense(planned: Iterable[Planned], cap: int) -> tuple[list[Planned], list[Planned]]:
    """(kept, dropped): at most ``cap``, the best supported first; on a tie an
    existing skill stays over a new one."""
    ranked = sorted(
        planned, key=lambda p: (-round(p.net, 6), -p.support, p.row_id is None, p.key)
    )
    return ranked[:cap], ranked[cap:]


# --- validation ----------------------------------------------------------------

_BULLET = re.compile(r"^(?:[-*\u2022]+|\d+[.)])\s*")
_PRAISE = re.compile(r"\b(handled|all good|great|perfect|awesome|seamless)\b", re.I)
_LINK = re.compile(
    r"https?://|\bwww\.|@\w+\.\w|\b[\w-]+\.(?:com|net|org|io|ai|dev|app|co|gov|edu)\b", re.I
)
# a file name or a path ("brief.pdf", "inbox/2026/clip", "C:\…"); not "3.50", "e.g."
_FILE = re.compile(
    r"\b[\w-]+\.(?=[a-z0-9]*[a-z])[a-z0-9]{2,5}\b|\b[\w.-]+/[\w.-]+/|(?:^|\s)[~.]*/[\w.-]+|\\",
    re.I,
)
# names that belong to code: snake_case, dotted.names, versioned ids ("abc-4")
_CODE = re.compile(
    r"\b[a-z0-9]+_[a-z0-9_]+\b|\b[a-z]+\.[a-z][a-z_]+\b"
    r"|\b(?!(?:mid|top|pre|post|non|covid)-)[a-z]{2,}-\d+(?:\.\d+)?[a-z]*\b",
    re.I,
)
# this system's own words, and model talk
_SYSTEM = re.compile(
    r"\b(priors?|facets?|proposals?|tenants?|checkpoints?|llms?|prompts?|fine-?tun\w*|"
    r"distill?\w*|(?:ai|language|teacher|student|base|large)\s+models?|teacher\s*/\s*student|"
    r"(?:review|plan|run|approve|approval)\s+gates?)\b",
    re.I,
)
# what would widen what may happen without a person
_WIDENS = re.compile(
    r"\b(skip|bypass|without|no need (?:to|for)|don'?t|do not|never)\b[^.;]{0,40}?"
    r"\b(review\w*|approv\w*|ask\w*|check\w*|confirm\w*|permission\w*|sign-?off)\b"
    r"|\bauto-?(?:approve|pass|send|publish)\w*"
    r"|\b(send|sends|sending|sent|publish\w*|post(?:ing)? (?:it|to|on)|pay|pays|paying|"
    r"spend\w*|purchas\w*|buy|buying|transfer\w*|wire|delete\w*|erase\w*|password\w*|"
    r"credential\w*|admin|permissions?|access keys?)\b",
    re.I,
)
_CHECKS = (_PRAISE, _LINK, _FILE, _CODE, _SYSTEM, _WIDENS)


def clean_line(
    text: Any, *, limit: int = MAX_LINE, names: Iterable[str] = ()
) -> str | None:
    """One line a person may read, or None: too short or long, or it names a
    tool, a file, a link, a model or this system, praises, or widens what may
    happen without a person."""
    if not isinstance(text, str):
        return None
    text = _BULLET.sub("", " ".join(text.split())).strip()
    if len(text) < 3 or len(text) > limit or "<<<" in text or ">>>" in text:
        return None
    if any(p.search(text) for p in _CHECKS):
        return None
    low = text.lower()
    for n in names:
        if n and re.search(rf"(?<![\w-]){re.escape(n.lower())}(?![\w-])", low):
            return None
    return text


def clean_lines(raw: Any, cap: int, names: Iterable[str] = ()) -> list[str]:
    names = list(names)
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        line = clean_line(item, names=names)
        if line and line.lower().rstrip(".") not in {x.lower().rstrip(".") for x in out}:
            out.append(line)
        if len(out) >= cap:
            break
    return out


def clean_skill(raw: Any, names: Iterable[str] = ()) -> dict[str, Any] | None:
    """The model's words for one skill, validated: ``{when, steps, avoid}`` or
    None when no ``when`` or no step survives."""
    if not isinstance(raw, dict):
        return None
    names = list(names)
    when = clean_line(raw.get("when"), limit=MAX_WHEN, names=names)
    steps = clean_lines(raw.get("steps"), MAX_STEPS, names)
    if not when or not steps:
        return None
    return {"when": when.rstrip("."), "steps": steps, "avoid": clean_lines(raw.get("avoid"), MAX_AVOID, names)}


def words_of(value: Any) -> dict[str, Any] | None:
    """``{when, steps, avoid}`` of a stored skill value, or None."""
    if not isinstance(value, dict):
        return None
    steps = [s for s in value.get("steps") or [] if isinstance(s, str) and s]
    avoid = [a for a in value.get("avoid") or [] if isinstance(a, str) and a]
    if not steps and not avoid:
        return None
    return {"when": str(value.get("when") or ""), "steps": steps, "avoid": avoid}


# --- reading what is recorded ----------------------------------------------------


def skill_rows(conn) -> list[dict[str, Any]]:
    """Every skill field (forgotten and stale included)."""
    return db.query(
        conn,
        """
        SELECT ff.*, f.key AS facet
        FROM facet_fields ff JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        WHERE f.key = %s
        """,
        (FACET,),
    )


def load_outcomes(conn, since: datetime) -> list[Outcome]:
    from ..engine.chain import with_plan  # noqa: PLC0415

    tasks = db.query(
        conn,
        """
        SELECT id, project_id, kind, title, description, spec, status, done_at, source,
            origin_proposal_id FROM tasks
        WHERE status = 'done' AND done_at > %s
        ORDER BY done_at DESC LIMIT %s
        """,
        (since, MAX_READ),
    )
    if not tasks:
        return []
    tasks = with_plan(conn, tasks)
    gates = db.query(
        conn,
        f"""
        SELECT p.id, p.task_id, p.run_id, p.title, p.body, p.payload, p.status, p.edited,
            p.decided_via, p.decided_by_user_id, p.decided_at, p.decision_note, p.reopened_at
        FROM proposals p
        WHERE p.task_id = ANY(%s) AND {GATE_SQL}
        """,
        ([t["id"] for t in tasks],),
    )
    by_task: dict[Any, list[dict[str, Any]]] = {}
    for g in gates:
        by_task.setdefault(g["task_id"], []).append(g)
    out = []
    for t in tasks:
        o = outcome(t, by_task.get(t["id"], []))
        if o is not None:
            out.append(o)
    return out


def load_revisions(conn, since: datetime) -> list[Revision]:
    from ..engine.chain import with_plan  # noqa: PLC0415

    rows = db.query(
        conn,
        f"""
        SELECT p.id, p.status, p.edited, p.decided_via, p.decided_by_user_id, p.decided_at,
            p.decision_note, p.payload, t.project_id, t.kind, t.spec, t.title, t.source,
            t.origin_proposal_id
        FROM proposals p
        JOIN tasks t ON t.tenant_id = p.tenant_id AND t.id = p.task_id
        WHERE p.decided_at > %s AND p.run_id IS NOT NULL AND {GATE_SQL}
          AND (p.status = 'rejected' OR (p.status = 'accepted' AND p.edited))
          AND EXISTS (
              SELECT 1 FROM checkpoints c
              WHERE c.tenant_id = p.tenant_id AND c.run_id = p.run_id
                AND c.kind = 'started' AND c.data ? 'skill')
        ORDER BY p.decided_at DESC LIMIT %s
        """,
        (since, MAX_READ),
    )
    return [r for r in (revision(row) for row in with_plan(conn, rows)) if r is not None]


def forget_counts(conn) -> dict[str, int]:
    """field id → how often a person removed it (the audited forget tool; a
    removal they took back with ``priors.undo`` does not count)."""
    rows = db.query(
        conn,
        """
        SELECT l.input ->> 'field_id' AS id, count(*) AS n FROM tool_call_log l
        WHERE l.tool = 'priors.forget' AND l.status = 'ok'
          AND NOT EXISTS (
              SELECT 1 FROM tool_call_log u
              WHERE u.tool = 'priors.undo' AND u.status = 'ok'
                AND u.output ->> 'undid' = l.output -> 'undo' ->> 'action_id'
          )
        GROUP BY 1
        """,
    )
    return {r["id"]: int(r["n"]) for r in rows if r["id"]}


# --- use -----------------------------------------------------------------------


MAX_SHARED_AVOID = 6


def match(conn, task: dict[str, Any]) -> dict[str, Any] | None:
    """The skill for a task the runner takes: ``{field_id, when, steps,
    avoid}`` or None. The same job by its words (or, for a skill from before
    jobs had words, its kind), its project's skill over the workspace's, a
    person's confirmed one over a derived one; what people asked for when
    sending the same job back in other projects comes along in ``avoid`` (their
    words only, never another project's steps). A tool task runs no model, so
    nothing for it."""
    from ..engine.chain import with_plan  # noqa: PLC0415
    from .store import effective_value  # noqa: PLC0415

    kind, tool = task_shape(task)
    if tool or not task.get("project_id"):
        return None
    mine = job_field(with_plan(conn, [task])[0])  # a step of a plan: the plan's job
    here = project_scope(task["project_id"])
    rows = []
    for r in skill_rows(conn):
        if r["forgotten_at"] is not None or r["trust"] == "stale":
            continue
        if not (same_job(r["field"], mine) or r["field"] == kind):
            continue
        words = words_of(effective_value(r))
        if words is not None:
            rows.append((r, words))
    if not rows:
        return None

    def rank(item) -> tuple:
        r, _ = item
        confirmed = r["confirmed_at"] is not None and r["trust"] in ("confirmed", "contested")
        scope = 0 if (r["scope_kind"], r["scope_ref"]) == here else 1 if r["scope_kind"] == "org" else 2
        return (scope, 0 if confirmed else 1, r["field"] != mine, -(r["derived_support"] or 0))

    rows.sort(key=rank)
    best, words = rows[0]
    if rank(rows[0])[0] == 2 and not words["avoid"]:
        return None  # another project's way of doing it, with nothing people asked for
    avoid = list(words["avoid"])
    for _r, w in rows[1:]:
        for a in w["avoid"]:
            if a.lower() not in {x.lower() for x in avoid}:
                avoid.append(a)
    steps = words["steps"] if rank(rows[0])[0] < 2 else []
    if not steps and not avoid:
        return None
    return {"field_id": str(best["id"]), "when": words["when"], "steps": steps,
            "avoid": avoid[:MAX_SHARED_AVOID]}  # fmt: skip
