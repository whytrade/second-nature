"""Channel adapter interface + the shared inbound path.

A channel is a door into the same system: messages come in as tasks (or a
project request), decisions go out as prompts with one-tap answers. Every
adapter implements ``Channel``; all of them share ``handle_inbound`` so the
rules are the same whatever the door:

* every inbound message is stored in ``channel_messages`` first;
* the text is untrusted DATA: it is never interpreted as a command beyond the
  one documented prefix ("project:" / "new project"), never executed, and is
  handed to the engine only as ``spec.instructions`` of a queued task, which
  still passes the normal gates;
* default → a one-off task in the Inbox project, kind guessed from keywords;
* "project: <name> — <goal>" / "new project …" → a project (engine + planner
  when available) or, failing that, a ``scope`` proposal for a human to route.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .. import db, engine
from ..session import Session

MAX_TEXT = 4000
_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_PROJECT = re.compile(r"^\s*(?:project\s*:|new\s+project\b[:\s-]*)\s*", re.IGNORECASE)

KIND_KEYWORDS: dict[str, tuple[str, ...]] = {
    "research": (
        "research", "find out", "look up", "look into", "compare", "investigate", "summarise",
        "summarize", "what is", "who is", "read ", "check out", "sources", "learn about",
    ),
    "ops": (
        "transcode", "convert", "compress", "resize", "deploy", "publish", "backup", "back up",
        "send", "upload", "export", "render", "thumbnail",
    ),
    "build": ("build", "make", "create", "write", "draft", "design", "implement", "prototype"),
}  # fmt: skip


@dataclass
class InboundMessage:
    channel: str
    text: str
    sender: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class InboundResult:
    message_id: str
    task: dict | None = None
    proposal: dict | None = None
    project: dict | None = None


@dataclass
class Answer:
    """One tap. ``decision`` is accept|reject|answer; ``option`` is an option key."""

    label: str
    decision: str
    option: str | None = None


@dataclass
class OutboundPrompt:
    proposal_id: str
    text: str
    answers: list[Answer]

    def as_dict(self) -> dict:
        return {
            "proposal_id": self.proposal_id,
            "text": self.text,
            "answers": [
                {"label": a.label, "decision": a.decision, "option": a.option} for a in self.answers
            ],
        }


@runtime_checkable
class Channel(Protocol):
    name: str

    def inbound(self, conn, session: Session, msg: InboundMessage) -> InboundResult: ...

    def outbound(self, conn, proposal: dict) -> OutboundPrompt: ...


_registry: dict[str, Channel] = {}


def register(channel: Channel) -> Channel:
    _registry[channel.name] = channel
    return channel


def get(name: str) -> Channel:
    return _registry[name]


def registered() -> list[str]:
    return sorted(_registry)


# --- Inbound ------------------------------------------------------------------


def guess_kind(text: str) -> str:
    low = " " + text.lower() + " "
    if _URL.search(text):
        return "research"
    for kind, words in KIND_KEYWORDS.items():
        if any(w in low for w in words):
            return kind
    return "chore"


def _title(text: str, limit: int = 80) -> str:
    first = text.strip().splitlines()[0] if text.strip() else "Message"
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def _store(conn, msg: InboundMessage, text: str) -> dict:
    return db.query_one(
        conn,
        """
        INSERT INTO channel_messages (tenant_id, channel, direction, sender, text, meta)
        VALUES (%s, %s, 'in', %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, msg.channel, msg.sender[:200], text, msg.meta or {}),
    )


def _link(conn, message_id, *, task_id=None, proposal_id=None) -> None:
    db.execute(
        conn,
        "UPDATE channel_messages SET task_id = %s, proposal_id = %s WHERE id = %s",
        (task_id, proposal_id, message_id),
    )


def _split_project(rest: str) -> tuple[str, str]:
    for sep in (" — ", " - ", ": ", "\n", ". "):
        if sep in rest:
            name, goal = rest.split(sep, 1)
            return name.strip()[:120], goal.strip()
    return rest.strip()[:120], rest.strip()


def _optional(module: str, attr: str):
    try:
        return getattr(importlib.import_module(module), attr, None)
    except ImportError:
        return None


def _start_project(conn, session: Session, name: str, goal: str, msg: InboundMessage) -> dict:
    """Project via the engine (+ planner) if present, else a scope proposal."""
    starter = _optional("backend.engine", "start_project") or _optional(
        "backend.engine.projects", "start_project"
    )
    if starter is not None:
        out = starter(conn, session, name=name, goal=goal)
        return {"project": out.get("project"), "proposal": out.get("proposal")}
    create = _optional("backend.engine.projects", "create_project")
    if create is not None:
        project = create(conn, name=name, goal=goal)
        # A model failure becomes a blocker proposal; it never loses the message.
        planner = _optional("backend.planner_ai", "propose_plan_or_blocker")
        proposal = planner(conn, session, project) if planner is not None else None
        if proposal is not None:
            return {"project": project, "proposal": proposal}
        return {"project": project, "proposal": None}
    proposal = engine.create_proposal(
        conn,
        kind="scope",
        title=f"New project: {name}",
        body=goal,
        payload={"project": {"name": name, "goal": goal}},
        source_app=f"channel:{msg.channel}",
        source={"label": msg.channel, "detail": msg.sender or "inbound message"},
    )
    return {"project": None, "proposal": proposal}


def handle_inbound(conn, session: Session, msg: InboundMessage) -> InboundResult:
    text = (msg.text or "").replace("\x00", "").strip()[:MAX_TEXT]
    if not text:
        raise ValueError("empty message")
    stored = _store(conn, msg, text)
    origin = {"channel": msg.channel, "sender": msg.sender, "message_id": str(stored["id"])}

    if _PROJECT.match(text):
        rest = _PROJECT.sub("", text, count=1)
        name, goal = _split_project(rest or "Untitled project")
        out = _start_project(conn, session, name or "Untitled project", goal, msg)
        prop = out.get("proposal")
        _link(conn, stored["id"], proposal_id=prop["id"] if prop else None)
        return InboundResult(
            message_id=str(stored["id"]), proposal=prop, project=out.get("project")
        )

    inbox = engine.default_inbox_project(conn)
    kind = guess_kind(text)
    spec: dict[str, Any] = {"instructions": text, "origin": origin}
    urls = _URL.findall(text)
    if urls:
        spec["urls"] = urls[:5]
    # Through the audited tool layer (tool_call_log), like every other write.
    from .. import tools  # noqa: PLC0415
    from ..engine import tasks as task_ops  # noqa: PLC0415
    from ..tools import tasks as _task_tools  # noqa: F401, PLC0415 — registers tasks.*

    out = tools.call(
        "tasks.create",
        {"project_id": str(inbox["id"]), "title": _title(text), "kind": kind,
         "description": text, "spec": spec, "source": "channel"},
        conn=conn, session=session,
    )  # fmt: skip
    task = task_ops.require_task(conn, out.task_id)
    engine.add_checkpoint(
        conn,
        kind="note",
        summary=f"Received via {msg.channel}" + (f" from {msg.sender}" if msg.sender else ""),
        data={"channel": msg.channel, "message_id": str(stored["id"])},
        task_id=task["id"],
    )
    _link(conn, stored["id"], task_id=task["id"])
    return InboundResult(message_id=str(stored["id"]), task=task)


# --- Outbound -----------------------------------------------------------------


def decision_prompt(proposal: dict) -> OutboundPrompt:
    """A pending proposal → text + one-tap answers (one verb per item)."""
    kind = proposal["kind"]
    body = (proposal.get("body") or "").strip()
    text = f"{proposal['title']}" + (f"\n{body[:400]}" if body else "")
    options = proposal.get("options") or []
    if kind == "question" and options:
        answers = [Answer(label=o.get("label") or o["key"], decision="answer", option=o["key"])
                   for o in options[:8]]  # fmt: skip
    elif kind in ("change", "insight"):
        answers = [Answer("Looks right", "accept"), Answer("Reject", "reject")]
    else:
        answers = [Answer("Accept", "accept"), Answer("Reject", "reject")]
    return OutboundPrompt(proposal_id=str(proposal["id"]), text=text, answers=answers)


def record_outbound(conn, channel: str, prompt: OutboundPrompt, *, sender: str = "") -> dict:
    return db.query_one(
        conn,
        """
        INSERT INTO channel_messages (tenant_id, channel, direction, sender, text, proposal_id, meta)
        VALUES (%s, %s, 'out', %s, %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, channel, sender, prompt.text, prompt.proposal_id, prompt.as_dict()),
    )


def resolve_answer(conn, session: Session, proposal_id: str, decision: str, option: str | None):
    """Apply a one-tap answer through the engine's resolve door if it exists.
    Returns the engine's result, or None when no resolve door is available
    (the caller then points the person at the web app)."""
    resolver = _optional("backend.engine.proposals", "resolve_proposal") or _optional(
        "backend.engine", "resolve_proposal"
    )
    if resolver is None:
        return None
    kwargs: dict[str, Any] = {"decision": decision}
    if option is not None:
        kwargs["answer"] = option
    return resolver(conn, session, proposal_id, **kwargs)
