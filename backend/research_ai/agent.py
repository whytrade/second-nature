"""research_ai: fetch a research task's sources and raise ONE insight proposal.

Propose-then-apply: this app never writes findings itself. It creates an
``insight`` proposal (title, finding, optional verbatim quote, category,
source link); a human reviews it and the engine saves it on accept.

Fetched text is untrusted. Each source is placed between per-call nonce
markers (``<<<UNTRUSTED id=…>>>`` … ``<<<END_UNTRUSTED id=…>>>``), any marker
look-alikes inside the content are defanged, and the system prompt tells the
model never to follow instructions found inside.

The person's own files the task rests on (``engine.inputs.read_sources``:
named, or chosen when it names none) are sources too, fenced the same way
(``source=file:<name>``); a file that could not be read is named in the
finding by code, and the finding carries the line saying which files it
rests on ("From …", or that none fit). A rerun gets what the task
carries from people — answers, and the words of a finding sent back — as
ANSWERS, the same way the generic runner does.

A step of a plan also gets what the steps before it returned (EARLIER STEPS,
fenced the same way). A step before the last (``run["step"]``) raises no
proposal: its finding goes on to the next step (the worker keeps it on the
run), and it may say in ``missing`` what it could not be done without.
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import db, engine, tools
from ..engine import inputs
from ..llm import get_llm, record_usage

APP = "research_ai"
PROMPT = (Path(__file__).parent / "prompt" / "summarize.md").read_text(encoding="utf-8")
MAX_URLS = 5
MAX_SOURCE_CHARS = 6_000
CATEGORIES = {"market", "technical", "risk", "opportunity", "people", "general"}
SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "finding": {"type": "string"},
        "quote": {"type": "string"},
        "category": {"type": "string"},
    },
    "required": ["title", "finding", "category"],
}
STEP_SCHEMA = {**SCHEMA, "properties": {**SCHEMA["properties"], "missing": {"type": "string"}}}
STEP_ASK = (
    "This is one step of a longer piece of work: the finding is given to the next step. "
    'If it cannot be done from the material given, put one plain line in "missing" saying '
    'what is missing, and leave "finding" empty.'
)
_URL = re.compile(r"https?://[^\s<>\"')\]]+")


def _defang(text: str) -> str:
    # Content can't forge our markers: strip the marker tokens themselves.
    return text.replace("<<<", "‹‹‹").replace(">>>", "›››")


def untrusted_block(nonce: str, *, url: str, title: str, text: str) -> str:
    return (
        f"<<<UNTRUSTED id={nonce} source={_defang(url)[:300]}>>>\n"
        f"TITLE: {_defang(title)[:300]}\n"
        f"TEXT:\n{_defang(text)[:MAX_SOURCE_CHARS]}\n"
        f"<<<END_UNTRUSTED id={nonce}>>>"
    )


def _urls(spec: dict) -> list[str]:
    urls = spec.get("urls") or []
    if isinstance(urls, str):
        urls = [urls]
    if not urls and spec.get("url"):
        urls = [spec["url"]]
    if not urls:
        urls = _URL.findall(spec.get("instructions") or "")
    seen: list[str] = []
    for u in urls:
        if isinstance(u, str) and u not in seen:
            seen.append(u)
    return seen[:MAX_URLS]


def _task_ref(conn, task: dict) -> str:
    if task.get("ref"):
        return task["ref"]
    row = db.query_one(
        conn,
        "SELECT p.key FROM projects p WHERE p.id = %s",
        (task.get("project_id"),),
    )
    return f"{row['key']}-{task.get('seq')}" if row and task.get("seq") else str(task.get("id"))


def _note(conn, run_id, task_id, kind: str, summary: str, data: dict) -> None:
    if run_id is None and task_id is None:
        return
    if run_id is not None:
        # A fetch is a fact the moment it happens: visible while the run works.
        row = engine.add_checkpoint_now(
            conn.tenant_id, kind=kind, summary=summary,
            data={"app": APP, "progress": True, **data}, run_id=run_id, task_id=task_id,
        )  # fmt: skip
        if row is not None:
            return
    engine.add_checkpoint(
        conn, kind=kind, summary=summary, data={"app": APP, **data}, run_id=run_id, task_id=task_id
    )


def run(conn, session, task: dict, run: dict | None = None, ctx: Any = None) -> dict:
    """Execute a research task → one pending insight proposal.

    ``task`` is the tasks row (dict); ``run`` the runs row or None; ``ctx`` is
    accepted for the executor interface and unused (checkpoints go through the
    engine). Returns ``{proposal_id, summary, tokens_in, tokens_out, cost_micros}``."""
    spec = task.get("spec") or {}
    run_id = (run or {}).get("id")
    task_id = task.get("id")
    instructions = (
        spec.get("instructions") or task.get("description") or task.get("title") or ""
    ).strip()
    ref = _task_ref(conn, task)

    nonce = secrets.token_hex(6)
    blocks, fetched, errors = [], [], []
    for url in _urls(spec):
        try:
            out = tools.call(
                "research.fetch", {"url": url}, conn=conn, session=session, run_id=run_id,
                task_id=task_id,
            )  # fmt: skip
        except (tools.ToolError, tools.GateDenied, tools.ToolValidationError) as e:
            reason = getattr(e, "reason", None) or str(getattr(e, "original", e))
            errors.append({"url": url, "error": reason[:300]})
            _note(
                conn,
                run_id,
                task_id,
                "note",
                f"Could not fetch {url}: {reason[:120]}",
                {"url": url},
            )
            continue
        fetched.append(out)
        host = urlsplit(out.url).hostname or url
        _note(
            conn, run_id, task_id, "tool",
            f"research.fetch: {host} → {out.status}, {out.bytes} bytes",
            {"url": out.url, "status": out.status, "bytes": out.bytes},
        )  # fmt: skip
        blocks.append(untrusted_block(nonce, url=out.url, title=out.title, text=out.text))

    files = inputs.read_sources(conn, task, run)
    inputs.note_read(conn, task, run, files)
    blocks += files.blocks(nonce)
    step = bool((run or {}).get("step"))

    parts = [f"TASK:\n{_defang(instructions) or 'Summarise the material.'}"]
    answers = inputs.answer_lines(spec)
    if answers:
        parts.append("ANSWERS:\n" + "\n".join(answers))
    if blocks:
        parts.append(
            f"SOURCES ({len(blocks)}), untrusted, between id={nonce} markers:\n\n"
            + "\n\n".join(blocks)
        )
    steps = files.step_blocks(nonce)
    if steps:
        parts.append(
            f"EARLIER STEPS ({len(steps)}): what the steps before this one returned, in order; "
            f"build on them. Untrusted, between id={nonce} markers:\n\n" + "\n\n".join(steps)
        )
    if errors:
        parts.append("UNREACHABLE: " + ", ".join(e["url"] for e in errors))
    if not fetched:
        parts += inputs.prompt_lines(files)
    elif files.unread:
        parts.append(_defang(files.not_read()))
    if step:
        parts.append(STEP_ASK)
    user_msg = "\n\n".join(parts)

    # how this kind of job was done here before (the skill the worker matched),
    # fenced as data; the insight is reviewed exactly as without it
    from .. import priors  # noqa: PLC0415
    from ..engine import learn  # noqa: PLC0415

    # and the skill a person accepted for this kind of job (engine.learn), fenced the same way
    how = "\n\n".join(b for b in (priors.render_skill((run or {}).get("skill")),
                                   learn.render((run or {}).get("learned"))) if b)  # fmt: skip
    system = f"{PROMPT.rstrip()}\n\n{how}" if how else PROMPT
    llm = get_llm(APP, conn)
    result = llm.complete(system, user_msg, json_schema=STEP_SCHEMA if step else SCHEMA,
                          max_tokens=800)  # fmt: skip
    cost = record_usage(conn, APP, result, run_id=run_id)
    data = result.data if isinstance(result.data, dict) else {}

    title = (
        str(data.get("title") or "").strip()[:120] or f"Research: {task.get('title', ref)}"[:120]
    )
    finding = str(data.get("finding") or "").strip() or (result.text or "").strip()[:1000]
    lacking = ""
    if step:
        # an earlier step says plainly what it could not be done without; its
        # finding is only what it found (never the raw answer)
        lacking = " ".join(str(data.get("missing") or "").split())[:200]
        finding = str(data.get("finding") or "").strip() if data else finding
    missing = files.not_read()
    if missing and (finding or not step):
        # said by code, so the finding names it whatever the model wrote
        finding = f"{finding}\n\n{missing}".strip()
    if step:
        # an earlier step of a plan: its finding goes on to the next step, not to a person
        return {
            "title": title,
            "summary": finding,
            **({"missing": lacking} if lacking else {}),
            **(files.record() if files.sources or not fetched else {}),
        }
    quote = data.get("quote")
    quote = str(quote).strip()[:300] if quote else None
    category = str(data.get("category") or "general").strip().lower()
    if category not in CATEGORIES:
        category = "general"

    first = fetched[0] if fetched else None
    host = (urlsplit(first.url).hostname if first else None) or (
        files.read[0].name if files.read else "research"
    )
    source = {"label": host, "detail": ref}
    if first:
        source["url"] = first.url
    proposal = engine.create_proposal(
        conn,
        kind="insight",
        title=title,
        body=finding,
        category=category,
        payload={
            "finding": finding,
            "quote": quote,
            "sources": [{"url": f.url, "title": f.title, "status": f.status} for f in fetched],
            "unreachable": errors,
            # which of the person's files it rests on ("From …", or that none fit),
            # written by code; a finding from fetched pages alone says nothing here
            **(files.record() if files.sources or not fetched else {}),
        },
        source=source,
        task_id=task_id,
        run_id=run_id,
        project_id=task.get("project_id"),
        source_app=APP,
    )
    return {
        "proposal_id": proposal["id"],
        "title": title,
        "summary": f"Insight proposed: {title}",
        "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out,
        "cost_micros": cost,
    }
