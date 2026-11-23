"""Engine write tools (core): the audited door through which an approved
decision changes tasks. ``resolve_proposal`` and the task endpoints call these
via ``tools.call`` so every write lands in ``tool_call_log``."""

from __future__ import annotations

from datetime import date, time
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import db, engine
from ..db import TenantConn
from ..engine import tasks as task_ops
from ..engine.projects import create_milestone
from ..engine.retitle import retitle_plan
from ..session import Session
from .registry import ToolContext, tool

Kind = Literal["research", "build", "ops", "chore"]
Stage = Literal["plan", "run", "review", "approve", "done"]


class TaskOut(BaseModel):
    task_id: UUID
    ref: str
    status: str
    stage: str


def _ref(conn, task_id) -> str:
    r = db.query_one(
        conn,
        "SELECT p.key || '-' || t.seq AS ref FROM tasks t JOIN projects p ON p.id = t.project_id"
        " WHERE t.id = %s",
        (task_id,),
    )
    return r["ref"] if r else ""


def _task_out(conn, row: dict) -> TaskOut:
    return TaskOut(
        task_id=row["id"],
        ref=row.get("ref") or _ref(conn, row["id"]),
        status=row["status"],
        stage=row["stage"],
    )


class WhenWhere(BaseModel):
    """The optional facts a lens reads. All may be absent: most work has no
    day and no place, and nothing here is ever guessed."""

    day: date | None = None  # when it is meant to happen
    from_time: time | None = None  # a time range inside that day
    to_time: time | None = None
    place: str | None = Field(default=None, max_length=200)  # an address or a site name
    who: str | None = Field(default=None, max_length=200)  # a person here, by name

    @model_validator(mode="after")
    def _range(self):
        if self.day is None and (self.from_time or self.to_time):
            raise ValueError("a time needs a day")
        if self.to_time is not None and self.from_time is None:
            raise ValueError("an end time needs a start time")
        if self.to_time is not None and self.to_time <= self.from_time:
            raise ValueError("the end time must be after the start time")
        return self


# --- tasks.apply_plan --------------------------------------------------------------


class PlanTask(WhenWhere):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(min_length=1, max_length=300)
    kind: Kind = "build"
    description: str = ""
    spec: dict[str, Any] = Field(default_factory=dict)


class PlanMilestone(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=200)
    place: str | None = Field(default=None, max_length=200)
    tasks: list[PlanTask] = Field(default_factory=list)


class Plan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    milestones: list[PlanMilestone] = Field(default_factory=list)


class ApplyPlanIn(BaseModel):
    project_id: UUID
    plan: Plan


class ApplyPlanOut(BaseModel):
    milestone_ids: list[UUID]
    task_ids: list[UUID]


@tool(
    name="tasks.apply_plan",
    description="Create the milestones and queued tasks of an approved plan in a project.",
    effect="write",
    pack="core",
)
def apply_plan(inp: ApplyPlanIn, *, conn: TenantConn, ctx: ToolContext) -> ApplyPlanOut:
    if not db.query_one(conn, "SELECT 1 AS x FROM projects WHERE id = %s", (inp.project_id,)):
        raise LookupError("project not found")
    ms_ids, task_ids = [], []
    # A person who edited an arg the title names (height 1080 → 720 under
    # "…1080p…") gets a title that says what will run. Compared against the
    # plan as proposed; a title the person wrote themselves is never touched.
    titles: dict[tuple[int, int], str] = {}
    if ctx.proposal_id is not None:
        orig = db.query_one(conn, "SELECT payload FROM proposals WHERE id = %s", (ctx.proposal_id,))
        if orig is not None:
            titles = retitle_plan(orig["payload"], inp.plan.model_dump(mode="json"))
    for mi, m in enumerate(inp.plan.milestones):
        ms = create_milestone(conn, project_id=inp.project_id, name=m.name, place=m.place)
        ms_ids.append(ms["id"])
        for ti, t in enumerate(m.tasks):
            t = t.model_copy(update={"title": titles.get((mi, ti), t.title)[:300]})
            # a name the plan carries that nobody here has is left out, not invented
            try:
                who = task_ops.person_id_for(conn, t.who) if t.who else None
            except LookupError:
                who = None
            # The accepted plan WAS the plan gate for everything it spawns.
            row = engine.insert_task(
                conn,
                project_id=inp.project_id,
                milestone_id=ms["id"],
                title=t.title,
                kind=t.kind,
                description=t.description,
                spec=t.spec,
                gate_policy={"plan": False},
                source="plan",
                stage="run",
                origin_proposal_id=ctx.proposal_id,
                assignee_person_id=who,
                on_day=t.day,
                from_time=t.from_time,
                to_time=t.to_time,
                place=t.place,
            )
            task_ids.append(row["id"])
    if task_ids:
        engine.add_checkpoint(
            conn,
            kind="note",
            summary=f"Plan applied: {len(ms_ids)} milestones, {len(task_ids)} tasks queued",
            data={"proposal_id": str(ctx.proposal_id) if ctx.proposal_id else None},
            project_id=inp.project_id,
        )
    return ApplyPlanOut(milestone_ids=ms_ids, task_ids=task_ids)


# --- tasks.create ---------------------------------------------------------------------


class CreateTaskIn(WhenWhere):
    project_id: UUID | None = None  # default: the Inbox
    milestone_id: UUID | None = None
    title: str = Field(min_length=1, max_length=300)
    kind: Kind = "build"
    description: str = ""
    spec: dict[str, Any] = Field(default_factory=dict)
    deferred: bool = False
    source: Literal["manual", "plan", "channel"] = "manual"
    gate_policy: dict[str, bool] | None = None


@tool(
    name="tasks.create",
    description=(
        "Create a queued task (in a project/milestone, or the Inbox). Optionally say when "
        "(day, from_time, to_time), where (place) and who (a person's name)."
    ),
    effect="write",
    pack="core",
)
def create_task(
    inp: CreateTaskIn, *, conn: TenantConn, session: Session, ctx: ToolContext
) -> TaskOut:
    project_id = inp.project_id or engine.default_inbox_project(conn)["id"]
    if inp.milestone_id is not None:
        m = db.query_one(
            conn, "SELECT project_id FROM milestones WHERE id = %s", (inp.milestone_id,)
        )
        if m is None or m["project_id"] != project_id:
            raise ValueError("milestone does not belong to the project")
    spec = dict(inp.spec)
    if inp.deferred:
        spec["deferred"] = True
    # A person creating a task is the plan decision; a system/agent-created
    # task still passes the plan gate — and so does a message from an outside
    # channel: its text is untrusted data, a request rather than a decision.
    # What a signed-in person typed into the app themselves (the web channel)
    # is their own intention: starting it is not asked again.
    typed_here = (
        inp.source == "channel"
        and session.user_id is not None
        and not session.is_agent
        and session.link_id is None
        and ((inp.spec.get("origin") or {}).get("channel") == "web")
    )
    human = not session.is_system and (inp.source != "channel" or typed_here)
    policy = {"plan": False, **(inp.gate_policy or {})} if human else (inp.gate_policy or {})
    # who asked for it: the work is written as them, and comes back to them first
    # (``engine.tasks.asker``); never taken from the caller's spec
    spec.pop("asked_by", None)
    if human and session.user_id is not None:
        spec["asked_by"] = str(session.user_id)
    row = engine.insert_task(
        conn,
        project_id=project_id,
        milestone_id=inp.milestone_id,
        title=inp.title,
        kind=inp.kind,
        description=inp.description,
        spec=spec,
        gate_policy=policy,
        source=inp.source,
        # ...unless the person asked for the plan gate explicitly (e.g. a
        # teammate filing work for the owner's sign-off): then it waits there
        stage="plan" if (not human or policy.get("plan")) else "run",
        origin_proposal_id=ctx.proposal_id,
        assignee_person_id=task_ops.person_id_for(conn, inp.who) if inp.who else None,
        on_day=inp.day,
        from_time=inp.from_time,
        to_time=inp.to_time,
        place=inp.place,
    )
    engine.add_checkpoint(
        conn,
        kind="note",
        summary=f"Created{' (later)' if inp.deferred else ''}: {inp.title}",
        data={"by": session.name or None, "proposal_id": sid(ctx.proposal_id)},
        task_id=row["id"],
    )
    return _task_out(conn, row)


def sid(v) -> str | None:
    return str(v) if v is not None else None


# --- tasks.complete / requeue / cancel / update ----------------------------------------


class TaskIdIn(BaseModel):
    task_id: UUID
    reason: str | None = None


@tool(name="tasks.complete", description="Mark a task done.", effect="write", pack="core")
def complete_task(inp: TaskIdIn, *, conn: TenantConn) -> TaskOut:
    return _task_out(conn, task_ops.complete(conn, inp.task_id))


class RequeueIn(BaseModel):
    task_id: UUID
    stage: Stage | None = None
    answer: dict[str, Any] | None = None
    spec_patch: dict[str, Any] | None = None
    gate_passed: Literal["plan", "run"] | None = None


@tool(
    name="tasks.requeue",
    description="Queue a task again (after an answer, an unblock, or send-back feedback).",
    effect="write",
    pack="core",
)
def requeue_task(inp: RequeueIn, *, conn: TenantConn) -> TaskOut:
    row = task_ops.requeue(
        conn,
        inp.task_id,
        stage=inp.stage,
        answer=inp.answer,
        spec_patch=inp.spec_patch,
        gate_passed=inp.gate_passed,
    )
    return _task_out(conn, row)


class AddAnswerIn(BaseModel):
    task_id: UUID
    answer: dict[str, Any]


@tool(
    name="tasks.add_answer",
    description="Attach an answer to a task's spec.answers without re-queuing it.",
    effect="write",
    pack="core",
)
def add_answer(inp: AddAnswerIn, *, conn: TenantConn) -> TaskOut:
    task = task_ops.require_task(conn, inp.task_id, lock=True)
    spec = dict(task["spec"] or {})
    spec["answers"] = [*(spec.get("answers") or []), inp.answer]
    row = db.query_one(
        conn, "UPDATE tasks SET spec = %s WHERE id = %s RETURNING *", (db.Jsonb(spec), inp.task_id)
    )
    engine.add_checkpoint(
        conn,
        kind="note",
        summary=f"Answer added: {inp.answer.get('label') or inp.answer.get('answer') or ''}"[:300],
        data={"answer": inp.answer},
        task_id=inp.task_id,
    )
    return _task_out(conn, row)


@tool(
    name="tasks.retry",
    description=(
        "Queue a waiting/failed/cancelled (or stale running) task again at the stage it "
        "was parked at; its pending proposals are superseded."
    ),
    effect="write",
    pack="core",
)
def retry_task(inp: TaskIdIn, *, conn: TenantConn, session: Session) -> TaskOut:
    row, superseded = task_ops.retry(conn, inp.task_id)
    engine.add_checkpoint(
        conn,
        kind="unblocked",
        summary=f"Retry requested by {session.name or 'you'}",
        data={"superseded": superseded, "stage": row["stage"]},
        task_id=inp.task_id,
    )
    return _task_out(conn, row)


@tool(
    name="tasks.cancel",
    description="Cancel a task; its pending proposals are superseded.",
    effect="write",
    pack="core",
)
def cancel_task(inp: TaskIdIn, *, conn: TenantConn) -> TaskOut:
    row = task_ops.cancel(conn, inp.task_id)
    engine.add_checkpoint(
        conn,
        kind="note",
        summary="Cancelled" + (f": {inp.reason}" if inp.reason else ""),
        task_id=inp.task_id,
    )
    return _task_out(conn, row)


class UpdateTaskIn(BaseModel):
    task_id: UUID
    title: str | None = Field(default=None, min_length=1, max_length=300)
    milestone_id: UUID | None = None
    clear_milestone: bool = False
    gate_policy: dict[Literal["plan", "run", "review", "approve"], bool] | None = None
    # when / where / who: a value sets it, ``clear_*`` removes it, neither keeps it
    day: date | None = None
    from_time: time | None = None
    to_time: time | None = None
    clear_day: bool = False  # also clears the time range
    clear_time: bool = False
    place: str | None = Field(default=None, max_length=200)
    clear_place: bool = False
    who: str | None = Field(default=None, max_length=200)
    clear_who: bool = False


@tool(
    name="tasks.update",
    description=(
        "Change a task's title, milestone or gate policy, or when (day, from_time, to_time), "
        "where (place) and who (a person's name) it is meant to happen."
    ),
    effect="write",
    pack="core",
)
def update_task(inp: UpdateTaskIn, *, conn: TenantConn) -> TaskOut:
    keep = task_ops._KEEP
    when: dict[str, Any] = {}
    if inp.clear_day:
        when = {"on_day": None, "from_time": None, "to_time": None}
    else:
        if inp.day is not None:
            when["on_day"] = inp.day
        if inp.clear_time:
            when.update(from_time=None, to_time=None)
        elif inp.from_time is not None:
            # a new start replaces the whole range
            when.update(from_time=inp.from_time, to_time=inp.to_time)
        elif inp.to_time is not None:
            when["to_time"] = inp.to_time
    row = task_ops.update(
        conn,
        inp.task_id,
        title=inp.title,
        milestone_id=inp.milestone_id,
        gate_policy=dict(inp.gate_policy) if inp.gate_policy else None,
        clear_milestone=inp.clear_milestone,
        place=None if inp.clear_place else (inp.place if inp.place is not None else keep),
        assignee_person_id=(
            None
            if inp.clear_who
            else (task_ops.person_id_for(conn, inp.who) if inp.who else keep)
        ),
        **when,
    )
    return _task_out(conn, row)


# --- tasks.set_urgent ------------------------------------------------------------------------


class SetUrgentIn(BaseModel):
    task_id: UUID
    urgent: bool


@tool(
    name="tasks.set_urgent",
    description="Mark a task urgent (it comes first wherever work is listed), or not urgent.",
    effect="write",
    pack="core",
)
def set_urgent(inp: SetUrgentIn, *, conn: TenantConn) -> TaskOut:
    task_ops.require_task(conn, inp.task_id, lock=True)
    row = db.query_one(
        conn, "UPDATE tasks SET urgent = %s WHERE id = %s RETURNING *", (inp.urgent, inp.task_id)
    )
    return _task_out(conn, row)


# --- milestones.update ---------------------------------------------------------------------


class UpdateMilestoneIn(BaseModel):
    milestone_id: UUID
    name: str | None = Field(default=None, min_length=1, max_length=200)
    place: str | None = Field(default=None, max_length=200)
    clear_place: bool = False


class MilestoneOut(BaseModel):
    milestone_id: UUID
    name: str
    place: str | None


@tool(
    name="milestones.update",
    description="Rename a milestone, or say where it happens (place: an address or a site name).",
    effect="write",
    pack="core",
)
def update_milestone(inp: UpdateMilestoneIn, *, conn: TenantConn) -> MilestoneOut:
    place = (inp.place or "").strip() or None
    row = db.query_one(
        conn,
        """
        UPDATE milestones SET name = coalesce(%s, name),
            place = CASE WHEN %s THEN NULL ELSE coalesce(%s, place) END
        WHERE id = %s RETURNING id, name, place
        """,
        (inp.name, inp.clear_place, place, inp.milestone_id),
    )
    if row is None:
        raise LookupError("milestone not found")
    return MilestoneOut(milestone_id=row["id"], name=row["name"], place=row["place"])


# --- lenses.set --------------------------------------------------------------------------

Lens = Literal["list", "schedule", "places"]


class SetLensIn(BaseModel):
    project_id: UUID | None = None  # None: the workspace's Home
    lens: Lens


class SetLensOut(BaseModel):
    lens: Lens


@tool(
    name="lenses.set",
    description=(
        "Remember how a project (or, with no project, Home) is looked at: as a list, a week "
        "by day, or grouped by place. Changes no work."
    ),
    effect="write",
    pack="core",
)
def set_lens(inp: SetLensIn, *, conn: TenantConn) -> SetLensOut:
    from ..engine import lenses  # noqa: PLC0415

    lenses.remember(conn, inp.lens, project_id=inp.project_id)
    return SetLensOut(lens=inp.lens)


# --- artifacts.save_finding --------------------------------------------------------------


class SaveFindingIn(BaseModel):
    project_id: UUID | None = None
    task_id: UUID | None = None
    title: str = Field(min_length=1, max_length=500)
    content: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)


class SaveFindingOut(BaseModel):
    artifact_id: UUID


@tool(
    name="artifacts.save_finding",
    description="Save an accepted insight as a finding on its project.",
    effect="write",
    pack="core",
)
def save_finding(inp: SaveFindingIn, *, conn: TenantConn, ctx: ToolContext) -> SaveFindingOut:
    project_id = inp.project_id
    if project_id is None and inp.task_id is not None:
        t = db.query_one(conn, "SELECT project_id FROM tasks WHERE id = %s", (inp.task_id,))
        project_id = t["project_id"] if t else None
    row = db.query_one(
        conn,
        """
        INSERT INTO artifacts
            (tenant_id, project_id, task_id, run_id, kind, title, content, mime, bytes, meta)
        VALUES (%s, %s, %s, %s, 'finding', %s, %s, 'text/markdown', %s, %s) RETURNING id
        """,
        (
            conn.tenant_id,
            project_id,
            inp.task_id,
            ctx.run_id,  # set when a run saves its own finding (review off)
            inp.title,
            inp.content,
            len(inp.content.encode()),
            db.Jsonb(inp.meta),
        ),
    )
    engine.add_checkpoint(
        conn,
        kind="artifact",
        summary=f"Finding saved: {inp.title}",
        data={"artifact_id": str(row["id"]), "kind": "finding"},
        run_id=ctx.run_id,
        task_id=inp.task_id,
        project_id=project_id if inp.task_id is None else None,
    )
    return SaveFindingOut(artifact_id=row["id"])
