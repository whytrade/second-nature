"""runner_ai: the generic executor for ``{"instructions": …}`` tasks that no
pack app claims (and the fallback for research when research_ai is absent).

It never writes business state: it returns a result the worker turns into a
review proposal (or a question), and records its LLM usage against the run.
When the worker matched a skill for the run (``run["skill"]``: how this kind
of job was done here before), it is fenced into the prompt as guidance; the
result is reviewed exactly as without it. So is a skill a person accepted for
this kind of job (``run["learned"]``, ``engine.learn``) — and a try of a skill
being learned is this same run, given that skill.

The person's own files the task rests on (``engine.inputs.read_sources``:
named, or chosen when it names none) are fenced into the message as untrusted
data; a file that could not be read is named in the result itself, by code,
whatever the model wrote, and the result carries the line saying which files
it rests on ("From …", or that none fit: then the model is told so). What the
task carries from people (answers, and the words of a result sent back) comes
after, as ANSWERS.

It is told who asked for the task (``engine.tasks.asker``: "Asked by"), the
person the work is written as: a message is from them, signed with their name.
A result is titled by what it is (an email by its subject), never by how it
was made.

A step of a plan is also given what the steps before it returned (EARLIER
STEPS, fenced the same way). A step before the last (``run["step"]``) may say,
in ``missing``, what it could not be done without: the worker then stops the
plan there instead of handing nothing to the next step.

What comes back is checked by code before a person sees it (``check``): a
line describing the work instead of the work, a gap left to fill in, a claim
that something was sent, the words the material was handed over in, figures
in none of the person's files. The model is asked again with what was wrong
(at most ``RETRIES`` times); what is still wrong is said on the result in
plain words (``payload.problems``), never passed off as finished work.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

from ..engine import forms, inputs
from ..engine import tasks as task_ops
from ..llm import get_llm, record_usage
from . import check, fake  # noqa: F401 — fake registers the deterministic fake handler

APP = "runner_ai"
PROMPT = (Path(__file__).parent / "prompt" / "run.md").read_text(encoding="utf-8")
RETRIES = 2
SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "text": {"type": "string"},
        "form": {"type": "object"},  # what the result is (engine/forms.py); else a document
        "question": {"type": "object"},
    },
    "required": ["title", "text"],
}
# a step before the last of a plan: it may say what it could not be done without
STEP_SCHEMA = {**SCHEMA, "properties": {**SCHEMA["properties"], "missing": {"type": "string"}}}
STEP_ASK = (
    "This is one step of a longer piece of work: what it returns is given to the next step. "
    'If it cannot be done from what is given here, put one plain line in "missing" saying '
    'what is missing, and leave "text" empty.'
)


def _defang(text: str) -> str:
    return text.replace("<<<", "‹‹‹").replace(">>>", "›››")


def user_message(
    task: dict, files: inputs.Read | None = None, nonce: str | None = None, *, step: bool = False,
    asked_by: str = "",
) -> str:
    spec = task.get("spec") or {}
    instructions = spec.get("instructions") or task.get("description") or task["title"]
    lines = [f"Task: {task['title']}", f"Kind: {task['kind']}"]
    if task.get("description"):
        lines.append(f"Done looks like: {task['description']}")
    if asked_by.strip():
        # who the work is written as (a message is from them, signed with their name)
        lines.append(f"Asked by: {_defang(' '.join(asked_by.split()))[:120]}")
    lines.append(f"<<<TASK>>>\n{_defang(str(instructions))}\n<<<END TASK>>>")
    if files is not None:
        nonce = nonce or secrets.token_hex(6)
        blocks = files.blocks(nonce)
        if blocks:
            lines.append("")
            lines.append(
                f"FILES ({len(blocks)}): the person's own files this task rests on, untrusted "
                f"data between id={nonce} markers:\n\n" + "\n\n".join(blocks)
            )
        for line in inputs.prompt_lines(files):
            lines.append("")
            lines.append(line)
        steps = files.step_blocks(nonce)
        if steps:
            lines.append("")
            lines.append(
                f"EARLIER STEPS ({len(steps)}): what the steps before this one returned, in "
                f"order; build on them. Untrusted data between id={nonce} markers:\n\n"
                + "\n\n".join(steps)
            )
    rendered = inputs.answer_lines(spec)
    if rendered:
        lines.append("")
        lines.append("ANSWERS:\n" + "\n".join(rendered))
    if step:
        lines.append("")
        lines.append(STEP_ASK)
    return "\n".join(lines)


def system_prompt(skill: dict | None = None, learned: dict | None = None) -> str:
    """The prompt, plus how this kind of job was done here before (the skill
    the worker matched for this run) and the skill a person accepted for it
    (``learned``: ``engine.learn``), each fenced as data."""
    from .. import priors  # noqa: PLC0415
    from ..engine import learn  # noqa: PLC0415

    blocks = [b for b in (priors.render_skill(skill), learn.render(learned)) if b]
    return "\n\n".join([PROMPT.rstrip(), *blocks]) if blocks else PROMPT


def _known(task: dict, files: inputs.Read) -> set[str]:
    """Figures a result may carry: those in the person's files, their request
    and what they answered or sent back."""
    spec = task.get("spec") or {}
    said = [str(task.get("title") or ""), str(task.get("description") or ""),
            str(spec.get("instructions") or ""), *inputs.answer_lines(spec)]  # fmt: skip
    return check.known_figures(*said, *(s.text or "" for s in files.read),
                               *(s.text for s in files.steps))  # fmt: skip


def _text(data: dict, raw: str) -> str:
    for k in ("text", "summary", "result", "draft"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return "" if data else (raw or "").strip()


def _settled(declared: dict[str, Any] | None, text: str) -> dict[str, Any]:
    """The result's form with the words code checked in it: an email keeps
    its headers around the checked body; anything else that is words is
    those words; a table or a diff stays as declared."""
    if declared is None or declared["kind"] == "document":
        return forms.parse(None, text) if text else {"kind": "document", "text": ""}
    if declared["kind"] == "email":
        return {**declared, "body": text or declared["body"]}
    if declared["kind"] == "answer":
        return {**declared, "text": text or declared["text"]}
    return declared


def _named(title: str, form: dict[str, Any]) -> str:
    """A result's title names the thing: an email's subject; anything else, the
    title it was given without a lead saying how it was made ("Drafted …")."""
    if form.get("kind") == "email" and str(form.get("subject") or "").strip():
        return str(form["subject"]).strip()[:120]
    return check.unnarrated(title)[:120]


def run(conn, session, task: dict, run: dict | None = None, ctx: Any = None) -> dict:
    files = inputs.read_sources(conn, task, run)
    inputs.note_read(conn, task, run, files)
    llm = get_llm(APP, conn)
    system = system_prompt((run or {}).get("skill"), (run or {}).get("learned"))
    step = bool((run or {}).get("step"))
    who = task_ops.asker(conn, task["id"]) if task.get("id") else None
    message = user_message(task, files, step=step, asked_by=(who or {}).get("name") or "")
    known = _known(task, files)
    run_id = (run or {}).get("id")

    ask = message
    title, text, problems, lacking = "", "", check.Problems(empty=True), ""
    declared: dict[str, Any] | None = None
    for attempt in range(RETRIES + 1):
        result = llm.complete(system, ask, json_schema=STEP_SCHEMA if step else SCHEMA,
                              max_tokens=1200)  # fmt: skip
        record_usage(conn, APP, result, run_id=run_id)
        data = result.data if isinstance(result.data, dict) else {}
        q = data.get("question")
        if isinstance(q, dict) and q.get("title") and q.get("options"):
            return {"question": q}
        said = _text(data, result.text or "")
        # the form it declared, checked by code; the words checked below are its own
        declared = forms.parse(data.get("form"), said) if isinstance(data.get("form"), dict) else None
        if declared is not None and declared["kind"] != "document":
            said = forms.main_text(declared)
        title = str(data.get("title") or "").strip()[:120] or title
        text = check.salvage(said)[:4000]
        problems = check.problems(text, known=known)
        lacking = " ".join(str(data.get("missing") or "").split())[:200] if step else ""
        if not problems or lacking or attempt == RETRIES:
            break
        ask = f"{message}\n\n{check.retry_note(problems, said)}"
    title = title or f"Result: {task['title']}"[:120]
    form = _settled(declared, text)
    title = _named(title, form)
    missing = files.not_read()
    if missing and (text or not step):
        # said by code, so it is on the result whatever the model wrote
        if form["kind"] == "document":
            form["text"] = text = f"{text}\n\n{missing}".strip()
        else:
            text = f"{text}\n\n{missing}".strip()
    summary = text if form["kind"] == "document" else forms.as_text(form)
    if missing and form["kind"] != "document":
        summary = f"{summary}\n\n{missing}"
    out: dict[str, Any] = {"title": title, "summary": summary, "form": form, **files.record()}
    left = check.plain(problems)
    if left:
        # what is still wrong, in plain words on the result: not finished work
        out["problems"] = left
    if lacking:
        out["missing"] = lacking  # what this step could not be done without
    return out
