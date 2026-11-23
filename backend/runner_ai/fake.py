"""Deterministic fake for the generic task runner. Asks one question when the
instructions contain "?" and no answer is present yet; otherwise returns the
work in its form (engine/forms.py), from the words of the task: an email when
it asks for a message, a table for a comparison or a list of rows, an answer
when it asks to find something out, else a document. Each rests on the first
line of each file it was given and of each earlier step's result, and on any
answer. It never says how it was made (the line naming the files is code's).
An email is titled by its subject and signed by who asked ("Asked by: …")."""

from __future__ import annotations

import difflib
import re

from ..llm import FakeRequest, register_fake

_TASK = re.compile(r"<<<TASK>>>\n(.*?)\n<<<END TASK>>>", re.DOTALL)
_TITLE = re.compile(r"^Task: (.*)$", re.MULTILINE)
_ASKER = re.compile(r"^Asked by: (.*)$", re.MULTILINE)
_ANSWERS = re.compile(r"^ANSWERS:\n(.*?)(?:\n\n|$)", re.MULTILINE | re.DOTALL)
_TEXT = re.compile(r"^<<<UNTRUSTED id=\w+ source=(file|step):.*?>>>\nTITLE: .*?\nTEXT:\n(.*?)\n<<<END_UNTRUSTED", re.MULTILINE | re.DOTALL)
_FILE = re.compile(r"^<<<UNTRUSTED id=\w+ source=file:(.*?)>>>\nTITLE: .*?\nTEXT:\n(.*?)\n<<<END_UNTRUSTED", re.MULTILINE | re.DOTALL)
_CHANGE = re.compile(r"\b(patch|diff|edit the file|change the file|add a line|in the repo(sitory)?)\b", re.IGNORECASE)


_SKILL = re.compile(r"<<<SKILL\n(.*?)\nSKILL>>>", re.DOTALL)


def handle(req: FakeRequest) -> dict:
    from ..distill_ai import fake as learned  # noqa: PLC0415

    if req.system.lstrip().startswith("MAKE ONE CHANGE"):
        return learned.change(req)  # a try of a repository chore (distill_ai.change)
    msg = req.last_user
    m = _TASK.search(msg)
    instructions = (m.group(1) if m else msg).strip()
    t = _TITLE.search(msg)
    title = (t.group(1) if t else "the task").strip()
    answers = _ANSWERS.search(msg)
    skill = _SKILL.search(req.system)
    if skill:
        # a skill a person accepted (or one being tried): follow its sections
        files = [b for source, b in _TEXT.findall(msg) if source == "file"]
        done = learned.follow(skill.group(1), instructions, files, title)
        if done:
            return {"title": title[:80], "text": done}
    if "?" in instructions and not answers:
        parts = re.split(r"\s+\bor\b\s+", instructions.rstrip("?").split(":")[-1], maxsplit=1)
        a = parts[0].strip()[-40:] or "Option A"
        b = parts[1].strip()[:40] if len(parts) > 1 else "Option B"
        return {
            "title": f"Need a decision for {title}"[:80],
            "summary": "",
            "question": {
                "title": instructions[:200],
                "options": [{"key": "A", "label": a}, {"key": "B", "label": b}],
                "leaning": "A",
            },
        }
    # an answer the person gave is part of the work (feedback is for the model, not shown)
    chosen = answers.group(1).strip().splitlines()[0][:120] if answers else ""
    chosen = "" if chosen.startswith("Feedback on the last attempt") else chosen.removeprefix("Note: ")
    chosen = re.sub(r"\s*\(for: .*\)$", "", chosen)
    # the first line (not a heading) of each file it was given, as a draft would rest on
    # them, then of what each earlier step returned
    said: dict[str, list[str]] = {"file": [], "step": []}
    for source, block in _TEXT.findall(msg):
        lines = [x.strip() for x in block.splitlines() if x.strip() and not x.startswith("#")]
        if lines:
            said[source].append(lines[0][:120])
    built = said["file"][:3] + said["step"][-3:] + ([chosen] if chosen else [])
    first = _FILE.search(msg)
    if first and _CHANGE.search(instructions):
        # a change to a file it was given: that file, with one line added, as a diff
        name, body = first.group(1), first.group(2)
        before = body.splitlines(keepends=True) or ["\n"]
        if not before[-1].endswith("\n"):
            before[-1] += "\n"
        line = _sentence(re.sub(r"^.*?\b(?:add|change|fix|update)\b\s*", "", instructions, flags=re.IGNORECASE))
        diff = "".join(difflib.unified_diff(before, [*before, f"{line or title}\n"], fromfile=f"a/{name}", tofile=f"b/{name}"))
        return {"title": f"Changed {name}"[:80], "text": diff, "form": {"kind": "diff", "text": diff}}
    asker = _ASKER.search(msg)
    form = _form(instructions, title, built, asker.group(1).strip() if asker else "")
    # a result is titled by what it is: an email by its subject
    named = form["subject"] if form["kind"] == "email" else title
    return {"title": named[:80], "text": _plain(form), "form": form}


_ROLES = ("client", "team", "venue", "supplier", "customer", "agency", "editor", "printer", "studio",
          "landlord", "crew", "partner")  # fmt: skip
_EMAIL = re.compile(r"\b(email|e-mail|message|reply|write to|note to)\b", re.IGNORECASE)
_TABLE = re.compile(r"\b(table|csv|spreadsheet|compare|comparison|rows)\b", re.IGNORECASE)
_ASK = re.compile(r"^(find out|check whether|check if|tell me|how many|how much|what|when|which|who)\b",
                  re.IGNORECASE)  # fmt: skip


def _sentence(text: str) -> str:
    text = " ".join(text.split()).strip().rstrip(".")
    return f"{text[:1].upper()}{text[1:]}." if text else ""


def _form(instructions: str, title: str, built: list[str], asker: str = "") -> dict:
    flat = " ".join(instructions.split())
    if _EMAIL.search(flat):
        to = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", flat)[:3]
        role = re.search(r"\b(?:the|our)\s+(" + "|".join(_ROLES) + r")s?\b", flat, re.IGNORECASE)
        if not to and role:
            to = [role.group(1).capitalize()]
        about = re.search(r"\babout\s+(.+?)(?:[.;]|$)", flat, re.IGNORECASE)
        that = re.search(r"\bthat\s+(.+?)(?:[.;]|$)", flat, re.IGNORECASE)
        subject = _sentence(about.group(1)).rstrip(".") if about else title
        lines = [_sentence(that.group(1))] if that else []
        lines += [_sentence(x.lstrip("-*• ")) for x in built] or ([] if lines else [f"A short note on {subject.lower()}."])
        sign = f"Thanks,\n{asker}" if asker else "Thanks"  # signed as who asked, when known
        return {"kind": "email", "to": to, "subject": subject[:120],
                "body": "Hi,\n\n" + "\n\n".join(lines) + f"\n\n{sign}"}  # fmt: skip
    if _TABLE.search(flat):
        items = [x.strip() for x in re.split(r",|\band\b", flat.split(":", 1)[1])] if ":" in flat else []
        rows = [[x[:60], ""] for x in items if x][:12] or [[x[:60], ""] for x in built][:12]
        if rows:
            return {"kind": "table", "columns": ["Item", "Note"], "rows": rows}
    if _ASK.search(flat):
        return {"kind": "answer", "text": _sentence(built[0]) if built else "Nothing here says yet."}
    lines = [f"- {x}" for x in built] or [_sentence(flat)]
    return {"kind": "document", "text": f"# {title}\n\n" + "\n".join(lines)}


def _plain(form: dict) -> str:
    from ..engine import forms  # noqa: PLC0415

    return forms.main_text(form)


register_fake("runner_ai", handle)
