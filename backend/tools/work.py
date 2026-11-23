"""What an outside agent reports (``work.*``), and the person's side of it
(``tasks.for_agent``). Rules and state: ``backend/engine/outside.py``.

The ``work.*`` tools are for a named access key (``backend/access_keys.py``):
the reads run for any key, the reports for a ``read_write`` key, and every
call is audited in ``tool_call_log`` with the key's name. A report is never a
decision: a result lands for a person to accept or send back. Called by
anyone but a key, a report is refused. ``tasks.for_agent`` sits under
``tasks.``, which no key may write: giving work is a person's decision.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from .. import db
from ..engine import outside
from ..engine import tasks as task_ops
from ..session import Session
from .registry import GateDenied, tool

_TASK = "a task's ref (like WEB-12) or id"
_PROJECT = "a project's key (like WEB), name or id"


def _key_only(name: str, session: Session) -> None:
    if not session.is_agent:
        raise GateDenied(name, "only an outside agent's key reports work")


def _guard(tool_name: str, fn, /, *args, **kwargs):
    """Run ``fn``; "not yours" becomes a refusal, audited as ``gate_denied``."""
    try:
        return fn(*args, **kwargs)
    except PermissionError as e:
        raise GateDenied(tool_name, str(e)) from e


# --- reading ---------------------------------------------------------------------------


class ProjectsIn(BaseModel):
    pass


class ProjectOut(BaseModel):
    project: str = Field(description="its key")
    name: str
    goal: str
    status: str
    inbox: bool
    in_flight: int
    waiting_on_person: int
    for_you: int


class ProjectsOut(BaseModel):
    projects: list[ProjectOut]


@tool(
    name="work.projects",
    description=(
        "List this workspace's projects: key, name, goal, and how many tasks are in flight, "
        "waiting on the person, and waiting for you."
    ),
    effect="read",
    pack="core",
)
def work_projects(inp: ProjectsIn, *, conn: db.TenantConn, session: Session) -> ProjectsOut:
    return ProjectsOut(projects=[ProjectOut(**p) for p in outside.projects(conn, session.key_id)])


class TasksIn(BaseModel):
    state: Literal["for_you", "waiting_on_person", "in_flight", "done_recently"] = Field(
        default="for_you",
        description=(
            "for_you: given or sent back to you, not started (start with work.start); "
            "waiting_on_person; in_flight: queued or being worked on; done_recently: last 7 days"
        ),
    )
    project: str | None = Field(
        default=None, max_length=120, description=f"{_PROJECT}; omit for all"
    )
    limit: int = Field(default=25, ge=1, le=outside.LIST_MAX)


class TaskItem(BaseModel):
    task: str = Field(description="its ref")
    id: str
    title: str
    project: str
    state: str = Field(
        description="for_you · working · waiting_on_person · queued · running · later · done · failed · cancelled"
    )
    by: str | None = Field(description="the outside agent doing it; null: this app")
    step: str | None = Field(description="its place in a plan, like '2 of 3'")
    latest: str | None = Field(description="the newest journal line")
    latest_at: str | None
    result: str | None = Field(description="the newest result handed in, shortened")
    result_state: str | None = Field(description="waiting · accepted · sent_back")
    sent_back: str | None = Field(description="the person's words when they sent that result back")
    waiting: str | None = Field(description="what waits on the person")


class TasksOut(BaseModel):
    tasks: list[TaskItem]


@tool(
    name="work.tasks",
    description=(
        "List tasks by state: for_you (given or sent back to you), waiting_on_person, "
        "in_flight, done_recently; optionally in one project. Each with its title, its step "
        "in a plan, the newest journal line and the newest result."
    ),
    effect="read",
    pack="core",
)
def work_tasks(inp: TasksIn, *, conn: db.TenantConn, session: Session) -> TasksOut:
    project = outside.find_project(conn, inp.project) if inp.project else None
    rows = outside.list_tasks(conn, session.key_id, state=inp.state, project=project,
                              limit=inp.limit)  # fmt: skip
    return TasksOut(tasks=[TaskItem(**r) for r in rows])


class TaskIn(BaseModel):
    task: str = Field(min_length=1, max_length=80, description=_TASK)


class StepOut(BaseModel):
    task: str
    title: str
    state: str
    by: str | None


class ResultOut(BaseModel):
    title: str
    text: str
    state: str | None
    words: str | None = Field(description="what the person said when sending it back")
    by: str | None
    at: str | None


class LineOut(BaseModel):
    at: str | None
    kind: str
    line: str


class FileOut(BaseModel):
    id: str
    kind: str
    title: str
    path: str | None
    bytes: int | None


class TaskDetailOut(TaskItem):
    kind: str
    description: str
    instructions: str | None
    steps: list[StepOut] = Field(description="the steps of its plan, in order")
    said: list[str] = Field(description="what people said to it: answers, notes, send-backs")
    results: list[ResultOut]
    journal: list[LineOut]
    files: list[FileOut]


@tool(
    name="work.task",
    description=(
        "Read one task: what was asked, the steps of its plan, every result handed in and what "
        "the person said when sending work back, the journal and its files."
    ),
    effect="read",
    pack="core",
)
def work_task(inp: TaskIn, *, conn: db.TenantConn, session: Session) -> TaskDetailOut:
    task = outside.find_task(conn, inp.task)
    return TaskDetailOut(**outside.task_detail(conn, task, session.key_id))


# --- reporting -------------------------------------------------------------------------


class StartIn(BaseModel):
    task: str | None = Field(default=None, max_length=80,
                             description=f"to start work given or sent back to you: {_TASK}")  # fmt: skip
    project: str | None = Field(
        default=None, max_length=120, description=f"for new work: {_PROJECT}"
    )
    title: str | None = Field(default=None, max_length=400,
                              description="for new work: what you are working on, in one line")  # fmt: skip
    description: str | None = Field(default=None, max_length=8_000)


class StartOut(BaseModel):
    task: str
    id: str
    title: str
    project: str
    state: str
    run: int
    instructions: str | None
    said: list[str] = Field(
        description="what people said to it, newest last (a send-back's words too)"
    )


@tool(
    name="work.start",
    description=(
        "Start a piece of work and get a task to report against. Give `task` to start one "
        "given or sent back to you, or `project` and `title` for new work. The person sees it "
        "in flight under your key's name."
    ),
    effect="write",
    pack="core",
)
def work_start(inp: StartIn, *, conn: db.TenantConn, session: Session) -> StartOut:
    _key_only("work.start", session)
    key_id, name = session.key_id, session.key_name or "agent"
    if inp.task:
        task = outside.find_task(conn, inp.task, lock=True)
        task, run = _guard("work.start", outside.claim, conn, task, key_id=key_id, name=name)
    elif inp.project and (inp.title or "").strip():
        project = outside.find_project(conn, inp.project)
        task, run = outside.start_new(conn, key_id=key_id, name=name, project=project,
                                      title=inp.title, description=inp.description or "")  # fmt: skip
    else:
        raise ValueError("give a task to start, or a project and a title for new work")
    task = task_ops.require_task(conn, task["id"])
    detail = outside.task_detail(conn, task, key_id)
    return StartOut(task=task["ref"], id=str(task["id"]), title=task["title"],
                    project=task["project_key"], state=detail["state"], run=run["attempt"],
                    instructions=detail["instructions"], said=detail["said"])  # fmt: skip


class NoteIn(BaseModel):
    task: str = Field(min_length=1, max_length=80, description=_TASK)
    text: str = Field(min_length=1, max_length=2_000,
                      description=f"one line, kept to {outside.NOTE_MAX} characters")  # fmt: skip


class NoteOut(BaseModel):
    task: str
    noted: str


@tool(
    name="work.note",
    description="Post a short progress note on a task you are working on (one line).",
    effect="write",
    pack="core",
)
def work_note(inp: NoteIn, *, conn: db.TenantConn, session: Session) -> NoteOut:
    _key_only("work.note", session)
    task = outside.find_task(conn, inp.task, lock=True)
    cp = _guard("work.note", outside.note, conn, task, key_id=session.key_id,
                name=session.key_name or "agent", text=inp.text)  # fmt: skip
    return NoteOut(task=task["ref"], noted=cp["summary"])


class FinishIn(BaseModel):
    task: str = Field(min_length=1, max_length=80, description=_TASK)
    summary: str = Field(min_length=1, max_length=40_000,
                         description=f"what you did and what came of it (kept to {outside.SUMMARY_MAX} characters)")  # fmt: skip
    title: str | None = Field(default=None, max_length=400, description="the result in one line")
    changed: list[Annotated[str, Field(max_length=2_000)]] = Field(
        default_factory=list,
        max_length=outside.CHANGED_MAX,
        description="what changed, one short line each (files, settings…)",
    )
    files: list[UUID] = Field(default_factory=list, max_length=outside.FILES_MAX,
                              description="ids of files you saved with files.save or notes.create")  # fmt: skip


class FinishOut(BaseModel):
    task: str
    state: str
    result: str = Field(description="the result's id; the person accepts it or sends it back")


@tool(
    name="work.finish",
    description=(
        "Hand in a task you are working on: a summary, optionally what changed and files you "
        "saved with files.save. It waits for the person, who accepts it or sends it back with "
        "words; work.task shows their words, and work.start picks it up again."
    ),
    effect="write",
    pack="core",
)
def work_finish(inp: FinishIn, *, conn: db.TenantConn, session: Session) -> FinishOut:
    _key_only("work.finish", session)
    task = outside.find_task(conn, inp.task, lock=True)
    p = _guard("work.finish", outside.finish, conn, task, key_id=session.key_id,
               name=session.key_name or "agent", summary=inp.summary, title=inp.title,
               changed=inp.changed, files=inp.files)  # fmt: skip
    return FinishOut(task=task["ref"], state="waiting_on_person", result=str(p["id"]))


# --- the person's side ----------------------------------------------------------------


class ForAgentIn(BaseModel):
    task_id: UUID
    key_id: UUID | None = Field(
        default=None, description="one of your read-and-write keys; none: this app does it"
    )


class ForAgentOut(BaseModel):
    task_id: UUID
    ref: str
    status: str
    agent: str | None


@tool(
    name="tasks.for_agent",
    description=(
        "Give a task to one of your own outside agents (a read-and-write key): it waits for "
        "that agent and this app's worker leaves it alone. With no key, take it back."
    ),
    effect="write",
    pack="core",
)
def for_agent(inp: ForAgentIn, *, conn: db.TenantConn, session: Session) -> ForAgentOut:
    from .. import access_keys  # noqa: PLC0415 — access_keys imports the tool layer

    if session.is_agent or session.is_system or session.user_id is None:
        raise GateDenied("tasks.for_agent", "giving work is a person's decision")
    by = session.name or session.email
    if inp.key_id is None:
        row = outside.take_back(conn, inp.task_id, by=by)
    else:
        key = access_keys.own_reporting_key(session, inp.key_id)
        if key is None:
            raise LookupError("no such read-and-write key of yours")
        row = outside.give(conn, inp.task_id, key_id=key.id, name=key.name, by=by)
    a = outside.agent_of(row["spec"])
    return ForAgentOut(task_id=row["id"], ref=task_ops.require_task(conn, row["id"])["ref"],
                       status=row["status"], agent=a["name"] if a else None)  # fmt: skip
