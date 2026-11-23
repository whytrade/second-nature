"""Deterministic fake reviewer (tests, demos, the simulation; no key, no network).

It is a stand-in for a model, NOT an oracle: it sees exactly what a real model
is sent — the OWNER block (written rules, the owner's past decisions with
their notes, confirmed preferences) and the code-built EVIDENCE block — and
derives its free text with three plain rules:

1. a failed hard check → "This is wrong: <check>… send it back";
2. a CONCERN → the same reject wording, echoing the owner's own words: a
   written rule, a reject note from the same project, or a confirmed
   preference states a measurable constraint (``backend/policy/constraints``:
   "height must be 720", "at least two sources", "crf at most 26") that the
   evidence's ``requested``/``observed`` values break;
3. nothing checkable (incomplete evidence), or a written ``require`` rule about
   this item whose value the evidence does not carry → "I need to look";
   otherwise → "This is right… ship it".

So what it "learns" is only what the owner wrote down, read lexically: a note
that names no measurable value teaches it nothing, and it never generalises
from accepts. In direct-verdict mode (JSON schema asked; the eval baseline
only) it answers like an unconditioned model: accept when the checks pass,
the safe middle (escalate) otherwise.
"""

from __future__ import annotations

import json
import re

from ..llm import FakeRequest, register_fake
from ..policy import constraints as cons

_EVIDENCE = re.compile(r"<<<EVIDENCE>>>\n(.*?)\n<<<END EVIDENCE>>>", re.DOTALL)
_OWNER = re.compile(r"^OWNER:\n(.*?)\n\nEVIDENCE", re.DOTALL | re.MULTILINE)
_TASK = re.compile(r"<<<UNTRUSTED id=(\w+) part=task>>>\n(.*?)\n<<<END_UNTRUSTED id=\1>>>",
                   re.DOTALL)  # fmt: skip
_RULE = re.compile(r"^- \[(require|advise)\] (.+)$", re.MULTILINE)
_SENT_BACK = re.compile(r"^- sent back “.*?” \((.*?), \d+d ago\): \"(.+)\"$", re.MULTILINE)
_PREF = re.compile(r"^- confirmed preference: (.+?) = (.+)$", re.MULTILINE)


def _evidence(req: FakeRequest) -> dict:
    m = _EVIDENCE.search(req.last_user)
    try:
        return json.loads(m.group(1)) if m else {}
    except json.JSONDecodeError:
        return {}


def _statements(profile: str, project: str) -> list[tuple[str, str]]:
    """(kind, text) of everything the owner wrote that may state a constraint."""
    out = [("rule:" + m.group(1), m.group(2)) for m in _RULE.finditer(profile)]
    out += [("note", m.group(2)) for m in _SENT_BACK.finditer(profile)
            if not project or m.group(1) == project]  # fmt: skip
    out += [("pref", f"{m.group(1)} {m.group(2)}") for m in _PREF.finditer(profile)]
    return out


def handle(req: FakeRequest) -> str | dict:
    ev = _evidence(req)
    checks = [c for c in ev.get("checks") or [] if isinstance(c, dict)]
    failed = [c for c in checks if c.get("hard") and not c.get("ok")]
    if req.json_schema is not None:
        return {"decision": "escalate" if failed else "accept"}
    if failed:
        what = "; ".join(str(c.get("detail") or c.get("name")) for c in failed[:3])
        return (f"This is wrong: {what}. It does not match what I asked for; "
                "send it back to redo.")  # fmt: skip
    m = _OWNER.search(req.last_user)
    profile = m.group(1) if m else ""
    t = _TASK.search(req.last_user)
    item = " ".join([t.group(2) if t else "", str(ev.get("tool") or ""),
                     str(ev.get("task_kind") or ""), str(ev.get("facts") or "")])  # fmt: skip
    values = {**(ev.get("requested") or {}), **(ev.get("observed") or {})}
    for kind, text in _statements(profile, str(ev.get("project") or "")):
        if kind.startswith("rule") and not cons.subject_present(text, item):
            continue
        results = cons.check(cons.parse(text), values)
        broken = [(c, values.get(c.key)) for c, ok in results if ok is False]
        if broken:
            c, got = broken[0]
            return (f"This is wrong: you said “{text[:160]}”, and here {c.key} is {got}. "
                    "It does not match what I asked for; send it back to redo.")  # fmt: skip
        if kind == "rule:require" and (not results or any(ok is None for _, ok in results)):
            return (f"I am not sure about this. Nothing here shows that “{text[:160]}” holds; "
                    "I need to look at it myself before deciding.")  # fmt: skip
    if not ev.get("complete"):
        return ("I am not sure about this. Nothing here shows the result is right; "
                "I need to look at it myself before deciding.")  # fmt: skip
    facts = str(ev.get("facts") or "the checks pass")[:200]
    return f"This is right: {facts}. It matches what I asked for; ship it."


register_fake("delegate_ai", handle)
