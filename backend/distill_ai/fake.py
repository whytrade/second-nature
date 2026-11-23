"""Deterministic fake for distill_ai (tests, demos, no model connected).

* write: criteria from the shape of the session's result (its headings, short
  lines) and from what the person asked for later in the session ("leave out
  …", "start with …"); a first skill whose steps cover every section but the
  last when there are three or more (so its tries show what a missing step
  does); the person's later words become decisions and don'ts.
* judge: code's checks decide; a criterion code cannot check passes when the
  try has text (each item one line: every list line under 140 characters).
  None failing = match, one = close, more = miss; the first failing one is
  where it went a different way.
* revise: a step for each section the tries left out; the person's words
  either move the section they name first ("… first") or become a decision.
* change (a repository try, through the runner's app): a small diff adding one
  line to the first file given.

``follow`` is how the runner's fake follows a skill it was given (see
``runner_ai/fake.py``): one heading, then each section its steps name in
their order, the request's list lines sorted under them by their first word,
what a don't names left out.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from ..llm import FakeRequest, register_fake
from . import skill as sk

_FENCE = re.compile(r"<<<UNTRUSTED id=\w+ source=([^>]+?)>>>\n(.*?)\n<<<END_UNTRUSTED id=\w+>>>", re.S)
_HEAD = re.compile(r"^(#{1,3})\s+(.+?)\s*$", re.M)
_CRIT = re.compile(r"^- (c\d+): (.+)$", re.M)
_CODE = re.compile(r"^- (c\d+): (passes|fails)$", re.M)
_QUOTED = re.compile(r"“([^”]{1,60})”")
_LEAVE = re.compile(r"(?i)\b(?:leave out|don't include|do not include|drop|skip)\s+(?:the\s+|any\s+)?([a-z][a-z -]{2,40}?)(?=[,.;!]|$|\s+and\b)")
_START = re.compile(r"(?i)\bstart with how many (?:are |were )?([a-z][a-z ]{2,30}?)(?=[,.;!]|$)")
_VERBS = {"write", "make", "draft", "please", "can", "could", "you", "create", "do", "prepare", "turn", "put", "give", "me", "i",
          "need", "want", "add", "build"}
_FILLER = {"the", "a", "an", "below", "above", "here", "this", "these", "that", "for", "this week's", "today's",
           "week's", "month's", "weekly"}
SHORT = 140


def _fences(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for source, body in _FENCE.findall(text):
        out.setdefault(source.split(":", 1)[0], body)
    return out


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _later(session: str) -> list[str]:
    """The person's own messages after the opening one."""
    said = [m.group(1) for m in re.finditer(r"^You: (.*?)(?=\n\n(?:You|Agent): |\Z)", session, re.S | re.M)]
    return [s.strip() for s in said[1:] if s.strip()]


def name_of(request: str) -> str:
    first = _sentences(request)[0] if request.strip() else "This chore"
    ws = re.findall(r"[\w'.-]+", re.split(r"[,:;]", first)[0])
    while ws and ws[0].lower() in _VERBS:
        ws.pop(0)
    out: list[str] = []
    for w in ws:
        if any(ch.isdigit() for ch in w):
            if out and out[-1].lower() in ("for", "of", "in"):
                out.pop()
            continue
        out.append(w.strip(".,"))
    while out and out[0].lower() in _FILLER:
        out.pop(0)
    while out and out[-1].lower() in _FILLER:
        out.pop()
    name = " ".join(out[:8]) or "This chore"
    return name[0].upper() + name[1:]


def write(req: FakeRequest) -> dict[str, Any]:
    f = _fences(req.last_user)
    request, result, session = f.get("request", ""), f.get("result", ""), f.get("session", "")
    heads = _HEAD.findall(result)
    top = [h for lvl, h in heads if lvl == "#"]
    sections = [h for lvl, h in heads if lvl != "#"]
    later = _later(session)
    crit: list[dict[str, Any]] = []
    if top:
        crit.append({"text": "Opens with one heading that says what it covers", "check": {"opens": "# "}})
    crit += [{"text": f"Has a section headed “{h}”", "check": {"has": h}} for h in sections]
    leave, decisions = [], []
    for said in later:
        for s in _sentences(said):
            s = re.sub(r"(?i)^(and|also|but|then)\s+", "", s)
            s = s[0].upper() + s[1:] if s else s
            m = _LEAVE.search(s)
            if m:
                what = m.group(1).strip()
                rest = s.split(",", 1)[1].strip().rstrip(".") if "," in s else "you asked to leave it out"
                leave.append((what, rest))
                crit.append({"text": f"Leaves out {what}", "check": {"lacks": what.split()[0]}})
            elif len(s.split()) >= 3 and not re.match(r"(?i)^(thanks|thank you|perfect|great|good|nice|ok)\b", s):
                decisions.append(s.rstrip("."))
                crit.append({"text": s.rstrip(".")[0].upper() + s.rstrip(".")[1:]})
    if any(re.match(r"^\s*[-*]\s+", x) for x in result.splitlines()):
        crit.append({"text": "Each item is one short line"})
    for pad in ("Uses only what the request gives", "Leaves nothing to fill in"):
        if len(crit) < 4:
            crit.append({"text": pad})
    name = name_of(request)
    steps = []
    if top:
        steps.append({"do": "Start with one heading that says what this covers.", "see": "The first line is a heading.",
                      "else": "Add the heading before anything else."})  # fmt: skip
    first = sections[:-1] if len(sections) >= 3 else sections
    for h in first:
        steps.append({"do": f"Write a section headed “{h}”, one short line per item that belongs there.",
                      "see": f"The items that belong there, under “{h}”.",
                      "else": "If an item fits no section, leave it out rather than invent one."})  # fmt: skip
    if not steps:
        steps.append({"do": "Do what the request asks, in the order it asks it.", "see": "Every part of the request answered."})
    return {
        "name": name,
        "use_when": f"When asked for {name[0].lower()}{name[1:]}",
        "criteria": crit[:10],
        "skill": {
            "goal": f"{name}, in the shape the session settled on: what the request gives, sorted and short.",
            "before": ["Read everything the request gives before you write a line."],
            "steps": steps,
            "decisions": [{"choice": d, "why": "You asked for this in the session."} for d in decisions],
            "dont": [{"trap": f"Including {w}", "why": why} for w, why in leave],
            "verify": ["Read each line of Done means against what you wrote; fix what fails before you answer."],
        },
    }


def _missed(text: str) -> str:
    if text.startswith("Has "):
        return "No " + re.sub(r"^(?:a|an|the)\s+", "", text[4:]) + "."
    if text.startswith("Leaves out "):
        return "It includes " + text[len("Leaves out "):] + "."
    if text.startswith("Opens with "):
        return "It does not open with " + text[len("Opens with "):] + "."
    return f"Misses: {text}."


def judge(req: FakeRequest) -> dict[str, Any]:
    msg = req.last_user
    f = _fences(msg)
    attempt = f.get("try", "")
    codes = {cid: ok == "passes" for cid, ok in _CODE.findall(msg)}
    block = msg.split("CRITERIA:\n", 1)[1].split("\n\n", 1)[0] if "CRITERIA:\n" in msg else ""
    checks, fails = [], []
    for cid, text in _CRIT.findall(block):
        if cid in codes:
            ok = codes[cid]
        elif text.startswith("Each item is one short line"):
            ok = all(len(x) <= SHORT for x in attempt.splitlines() if x.strip().startswith(("-", "*")))
        else:
            ok = bool(attempt.strip())
        checks.append({"id": cid, "pass": ok, "why": "yes" if ok else "no"})
        if not ok:
            fails.append(text)
    verdict = "match" if not fails else "close" if len(fails) == 1 else "miss"
    return {"checks": checks, "verdict": verdict, "divergence": _missed(fails[0]) if fails else "", "note": ""}


def revise(req: FakeRequest) -> dict[str, Any]:
    msg = req.last_user
    f = _fences(msg)
    body = sk.parse(f.get("skill", ""))
    words = f.get("words", "").strip()
    missed = msg.split("MISSED:\n", 1)[1].split("\n\n", 1)[0] if "MISSED:\n" in msg else ""
    changes: list[str] = []
    have = " ".join(s["do"] for s in body["steps"])
    for h in dict.fromkeys(_QUOTED.findall(missed)):
        if f"“{h}”" not in have:
            body["steps"].append({"do": f"Write a section headed “{h}”, one short line per item that belongs there.",
                                  "see": f"The items that belong there, under “{h}”.",
                                  "else": "If an item fits no section, leave it out rather than invent one."})  # fmt: skip
            changes.append(f"Added a step for “{h}”: the tries left that section out.")
    if words:
        low = words.lower()
        moved = False
        if re.search(r"\b(first|top|start|beginning|before everything)\b", low):
            for i, s in enumerate(body["steps"]):
                q = _QUOTED.findall(s["do"])
                if q and any(w in low for w in q[0].lower().split() if len(w) > 3):
                    at = 1 if body["steps"] and body["steps"][0]["do"].startswith("Start with") else 0
                    body["steps"].insert(at, body["steps"].pop(i))
                    body["decisions"].append({"choice": f"“{q[0]}” comes first", "why": words})
                    changes.append(f"Moved “{q[0]}” first, as you asked.")
                    moved = True
                    break
        if not moved:
            body["decisions"].append({"choice": words, "why": "You asked for this when you sent it back."})
            changes.append("Added what you asked for.")
    return {"skill": body, "change": " ".join(changes) or "Reworded the steps."}


def change(req: FakeRequest) -> dict[str, Any]:
    f = [(s, b) for s, b in _FENCE.findall(req.last_user) if s.startswith("file:")]
    if not f:
        return {"title": "No change", "diff": ""}
    path, text = f[0][0][5:], f[0][1]
    before = text.splitlines(keepends=True)
    if before and not before[-1].endswith("\n"):
        before[-1] += "\n"
    after = [*before, "# changed by the try\n"]
    diff = "".join(difflib.unified_diff(before, after, fromfile=f"a/{path}", tofile=f"b/{path}"))
    return {"title": f"Changed {path}", "diff": diff}


def handle(req: FakeRequest) -> dict[str, Any]:
    head = req.system.lstrip()[:40]
    if head.startswith("COMPARE ONE TRY"):
        return judge(req)
    if head.startswith("REVISE A SKILL"):
        return revise(req)
    return write(req)


# --- how the runner's fake follows a skill ------------------------------------------

_SECTION = re.compile(r"headed “([^”]{1,60})”")
_TAG = re.compile(r"^\s*[-*]\s+(?:([A-Za-z][A-Za-z ]{1,24}):\s+)?(.+?)\s*$")


def _prefixes(text: str) -> set[str]:
    return {w[:3] for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 3}


def _heading(request: str) -> str:
    """What the request asks for, as a heading: "Write the release notes for 2.4 from
    the changelog below" → "Release notes for 2.4"."""
    first = _sentences(request)[0] if request.strip() else ""
    ws = first.split()
    while ws and ws[0].lower().strip(",") in _VERBS | _FILLER:
        ws.pop(0)
    text = re.split(r"\s+(?:from|based on|using|out of)\s+|[:;]", " ".join(ws), maxsplit=1)[0].strip(" .")
    return text[:1].upper() + text[1:80]


def follow(skill_text: str, request: str, files: list[str], title: str) -> str | None:
    """The fake runner's work when it was given a skill, or None when the skill
    names no section to follow."""
    body = sk.parse(skill_text)
    sections = [m.group(1) for s in body["steps"] for m in [_SECTION.search(s["do"])] if m]
    if not sections:
        return None
    out_of = [w.lower() for d in body["dont"] for w in re.findall(r"(?i)^including\s+(\w+)", d["trap"])]
    items: dict[str, list[str]] = {h: [] for h in sections}
    for line in [*request.splitlines(), *(x for f in files for x in f.splitlines())]:
        m = _TAG.match(line)
        if not m:
            continue
        tag, said = (m.group(1) or ""), m.group(2).strip()
        if any(w in (tag + " " + said).lower() for w in out_of):
            continue
        key = _prefixes(tag or said.split()[0])
        home = next((h for h in sections if key & _prefixes(h)), sections[0])
        said = said[0].upper() + said[1:]
        items[home].append(said if said.endswith(".") else said + ".")
    lines: list[str] = []
    for d in body["decisions"]:
        m = _START.search(d["choice"])
        if m:
            what = m.group(1).strip()
            home = next((h for h in sections if _prefixes(what) & _prefixes(h)), sections[0])
            lines += [f"{len(items[home])} {what}.", ""]
            break
    if body["steps"] and body["steps"][0]["do"].startswith("Start with one heading"):
        lines += [f"# {_heading(request) or body['name'] or title}", ""]
    for h in sections:
        lines.append(f"## {h}")
        lines += [f"- {x}" for x in items[h]] or ["- Nothing this time."]
        lines.append("")
    return "\n".join(lines).strip()


register_fake("distill", handle)
