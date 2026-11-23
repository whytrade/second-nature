"""A skill as it is kept, shown and given to an agent: one shape, by code.

``body`` (structured, what a model returns and code checks)::

    {"name", "use_when", "goal",
     "done":      ["<what done means: one observable line>", ...],
     "before":    ["<before you start>", ...],
     "steps":     [{"do": "...", "see": "<you should see>", "else": "<if instead>"}, ...],
     "decisions": [{"choice": "...", "why": "..."}, ...],
     "dont":      [{"trap": "...", "why": "..."}, ...],
     "verify":    ["<check before you say you are done>", ...]}

``render`` turns it into the text a person reads and edits and an agent is
given; ``parse`` reads that text back (a person's edit), so the text is the
one thing a person ever sees or changes.

``leaks`` is the rule that a skill never carries the finished result of the
session it came from (a skill says how, never the answer): any run of six
words, or any line of four words or more, that is in the result and not in
what the person themselves said (their opening request, their later
messages). ``strip_leaks`` takes such lines out of a body.

``check``: what code can tell about a result for one criterion (a phrase it
must have, must not have, or must open with), case-insensitive; None when
code cannot tell.
"""

from __future__ import annotations

import re
from typing import Any

MAX_LINE = 400
MAX_ITEMS = 12
MAX_NAME = 80
LIST_KEYS = ("done", "before", "verify")
PAIR_KEYS = {"steps": ("do", "see", "else"), "decisions": ("choice", "why"), "dont": ("trap", "why")}
HEADS = {
    "goal": "Goal",
    "done": "Done means",
    "before": "Before you start",
    "steps": "Steps",
    "decisions": "Decisions (and why)",
    "dont": "Don't",
    "verify": "Verify before you say you're done",
}
SEE, ELSE = "You should see:", "If instead:"


def _line(v: Any, cap: int = MAX_LINE) -> str:
    return " ".join(str(v or "").split())[:cap].strip()


def normalize(raw: Any, *, name: str = "", use_when: str = "", done: list[str] | None = None) -> dict[str, Any]:
    """Any model's or person's skill as the one shape (empty parts dropped)."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {
        "name": _line(raw.get("name") or name, MAX_NAME),
        "use_when": _line(raw.get("use_when") or use_when, 300),
        "goal": _line(raw.get("goal"), 1200),
    }
    for key in LIST_KEYS:
        vals = raw.get(key)
        if key == "done" and done is not None:
            vals = done
        out[key] = [x for x in (_line(v) for v in (vals if isinstance(vals, list) else [])) if x][:MAX_ITEMS]
    for key, fields in PAIR_KEYS.items():
        items = []
        for v in raw.get(key) if isinstance(raw.get(key), list) else []:
            if isinstance(v, str):
                v = {fields[0]: v}
            if not isinstance(v, dict):
                continue
            item = {f: _line(v.get(f)) for f in fields}
            if item[fields[0]]:
                items.append({f: x for f, x in item.items() if x})
        out[key] = items[:MAX_ITEMS]
    return out


def render(body: dict[str, Any]) -> str:
    """The skill as text (Markdown headings), in the one fixed order."""
    lines = [f"# {body.get('name') or 'Skill'}"]
    if body.get("use_when"):
        lines.append(f"Use when: {body['use_when']}")
    if body.get("goal"):
        lines += ["", f"## {HEADS['goal']}", body["goal"]]
    for key in ("done", "before"):
        if body.get(key):
            lines += ["", f"## {HEADS[key]}", *(f"- {x}" for x in body[key])]
    if body.get("steps"):
        lines += ["", f"## {HEADS['steps']}"]
        for i, s in enumerate(body["steps"], 1):
            lines.append(f"{i}. {s['do']}")
            if s.get("see"):
                lines.append(f"   {SEE} {s['see']}")
            if s.get("else"):
                lines.append(f"   {ELSE} {s['else']}")
    if body.get("decisions"):
        lines += ["", f"## {HEADS['decisions']}"]
        lines += [f"- {d['choice']}" + (f" — {d['why']}" if d.get("why") else "") for d in body["decisions"]]
    if body.get("dont"):
        lines += ["", f"## {HEADS['dont']}"]
        lines += [f"- {d['trap']}" + (f" — {d['why']}" if d.get("why") else "") for d in body["dont"]]
    if body.get("verify"):
        lines += ["", f"## {HEADS['verify']}", *(f"- {x}" for x in body["verify"])]
    return "\n".join(lines).strip() + "\n"


_HEAD = re.compile(r"^#{1,3}\s+(.+?)\s*$")
_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*)$")
_SPLIT = re.compile(r"\s+[—–]\s+|\s+--\s+")


def _section(title: str) -> str | None:
    t = title.lower().strip().rstrip(":")
    for key, head in HEADS.items():
        if t == head.lower() or t.startswith(head.lower().split(" (")[0].lower()):
            return key
    if t.startswith(("don", "do not", "avoid")):
        return "dont"
    if t.startswith(("verify", "check")):
        return "verify"
    if t.startswith(("decision", "why")):
        return "decisions"
    if t.startswith(("before", "setup", "first")):
        return "before"
    if t.startswith(("done", "finished")):
        return "done"
    if t.startswith("step"):
        return "steps"
    return None


def parse(text: str) -> dict[str, Any]:
    """A skill's text (as ``render`` writes it, or as a person edited it) back
    to a body. Lines under a heading it does not know join the goal."""
    body: dict[str, Any] = {"name": "", "use_when": "", "goal": "", "done": [], "before": [], "steps": [],
                            "decisions": [], "dont": [], "verify": []}  # fmt: skip
    where: str | None = None
    goal: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        h = _HEAD.match(line)
        if h:
            if not body["name"] and line.lstrip().startswith("# "):
                body["name"] = _line(h.group(1), MAX_NAME)
                where = None
                continue
            where = _section(h.group(1)) or "goal"
            continue
        stripped = line.strip()
        if where is None and stripped.lower().startswith("use when:"):
            body["use_when"] = _line(stripped[9:], 300)
            continue
        if where in (None, "goal"):
            goal.append(stripped)
            continue
        item = _ITEM.match(line)
        if where == "steps":
            low = stripped.lower()
            if body["steps"] and not item and low.startswith(SEE.lower()):
                body["steps"][-1]["see"] = _line(stripped[len(SEE):])
            elif body["steps"] and not item and low.startswith(ELSE.lower()):
                body["steps"][-1]["else"] = _line(stripped[len(ELSE):])
            elif item:
                body["steps"].append({"do": _line(item.group(1))})
            elif body["steps"]:
                body["steps"][-1]["do"] = _line(f"{body['steps'][-1]['do']} {stripped}")
            else:
                body["steps"].append({"do": _line(stripped)})
            continue
        said = _line(item.group(1) if item else stripped)
        if where in PAIR_KEYS:
            first, second = PAIR_KEYS[where][:2]
            parts = _SPLIT.split(said, maxsplit=1)
            body[where].append({first: parts[0], **({second: parts[1]} if len(parts) > 1 else {})})
        else:
            body[where].append(said)
    body["goal"] = _line(" ".join(goal), 1200)
    return normalize(body)


def lines_of(body: dict[str, Any]) -> list[str]:
    """Every line of a body's text a reader sees (for the leak check)."""
    out = [body.get("name") or "", body.get("use_when") or "", body.get("goal") or ""]
    for key in LIST_KEYS:
        out += list(body.get(key) or [])
    for key, fields in PAIR_KEYS.items():
        for item in body.get(key) or []:
            out += [item.get(f) or "" for f in fields]
    return [x for x in out if x]


# --- no finished result in a skill -------------------------------------------------

GRAM = 6
LINE_WORDS = 4
_WORD = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")


def words(text: str) -> list[str]:
    return _WORD.findall(str(text or "").lower().replace("’", "'"))


def _grams(ws: list[str], n: int = GRAM) -> set[tuple[str, ...]]:
    return {tuple(ws[i:i + n]) for i in range(len(ws) - n + 1)}


class Leak:
    """What of a session's finished result may not appear in a skill."""

    def __init__(self, result: str, allowed: list[str] | tuple[str, ...] = ()):
        mine = [words(a) for a in allowed]
        own = set().union(*(_grams(w) for w in mine)) if mine else set()
        own_text = " " + " ".join(" ".join(w) for w in mine) + " "
        self.grams = _grams(words(result)) - own
        self.lines = []
        for raw in str(result or "").splitlines():
            ws = words(raw)
            joined = " ".join(ws)
            if len(ws) >= LINE_WORDS and f" {joined} " not in own_text:
                self.lines.append(joined)

    def hit(self, text: str) -> bool:
        ws = words(text)
        if _grams(ws) & self.grams:
            return True
        joined = f" {' '.join(ws)} "
        return any(f" {line} " in joined for line in self.lines)


def leaks(body: dict[str, Any], result: str, allowed: list[str] | tuple[str, ...] = ()) -> list[str]:
    """The lines of a body that carry the session's finished result."""
    leak = Leak(result, allowed)
    return [line for line in lines_of(body) if leak.hit(line)]


def strip_leaks(body: dict[str, Any], result: str, allowed: list[str] | tuple[str, ...] = ()) -> tuple[dict[str, Any], int]:
    """``body`` without the lines that carry the result, and how many went."""
    leak = Leak(result, allowed)
    gone = 0
    out = dict(body)
    for key in ("name", "use_when", "goal"):
        if out.get(key) and leak.hit(out[key]):
            out[key] = ""
            gone += 1
    for key in LIST_KEYS:
        kept = [x for x in out.get(key) or [] if not leak.hit(x)]
        gone += len(out.get(key) or []) - len(kept)
        out[key] = kept
    for key, fields in PAIR_KEYS.items():
        kept = []
        for item in out.get(key) or []:
            if leak.hit(item.get(fields[0]) or ""):
                gone += 1
                continue
            clean = {f: v for f, v in item.items() if not leak.hit(v)}
            gone += len(item) - len(clean)
            kept.append(clean)
        out[key] = kept
    return out, gone


# --- what code can check ---------------------------------------------------------

CHECKS = ("has", "lacks", "opens")


def clean_check(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    for k in CHECKS:
        v = _line(raw.get(k), 120)
        if v:
            return {k: v}
    return None


def check(crit: dict[str, Any], text: str) -> bool | None:
    """Whether a result meets a criterion by its code check, or None."""
    c = crit.get("check") if isinstance(crit.get("check"), dict) else None
    if not c:
        return None
    low = " ".join(str(text or "").lower().split())
    if "has" in c:
        return " ".join(c["has"].lower().split()) in low
    if "lacks" in c:
        return " ".join(c["lacks"].lower().split()) not in low
    if "opens" in c:
        first = next((x.strip() for x in str(text or "").splitlines() if x.strip()), "")
        return first.lower().startswith(c["opens"].lower())
    return None


def missed(crit: dict[str, Any]) -> str:
    """What a failed code check says, in plain words."""
    c = crit.get("check") or {}
    if "has" in c:
        return f"No “{c['has']}” in it."
    if "lacks" in c:
        return f"It has “{c['lacks']}” in it."
    if "opens" in c:
        return f"It does not open with “{c['opens']}”."
    return crit.get("text") or ""
