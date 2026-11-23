"""Deterministic stand-in for the intake model (registered with the fake
provider under ``intake_ai``), so tests and local development exercise the
guess screen. It words guesses from the evidence lines in the fence, cites
them, and asks three questions one at a time. Everything it returns still
goes through ``check.py`` like a real model's answer."""

from __future__ import annotations

import json
import re

from ..llm import FakeRequest, register_fake
from . import profile as profile_mod

APP = "intake_ai"
_LINE = re.compile(r"^(E\d+|H\d+|words) \| (.*?) \| (.*)$")
_PICKED = re.compile(r"^# what they picked \(data\)\n(.*?) \| (.*)$", re.M)
_TITLES = (
    (re.compile(r"^(?P<col>.+?) is empty on (?P<n>\d+) of \d+ rows"), "Fill in {col} on the {n} open rows"),
    (re.compile(r"^(?P<n>\d+) lines say “(?P<p>.+)”"), "Sort out the {n} lines that say “{p}”"),
    (re.compile(r"^(?P<n>\d+) of \d+ checklist items open"), "Close the {n} open checklist items"),
    (re.compile(r"^(?P<n>\d+) requests about “(?P<p>.+)”"), "Take over the {n} requests about “{p}”"),
    (re.compile(r"^(?P<n>\d+) of \d+ in (?P<f>\S+) have no"), "Match the {n} unmatched files in {f}"),
)  # fmt: skip


def _material(user: str) -> tuple[dict, str]:
    head, _, fenced = user.partition("\n<<<MATERIAL")
    try:
        data = json.loads(head)
    except (json.JSONDecodeError, ValueError):
        data = {}
    return (data if isinstance(data, dict) else {}), fenced


def _evidence(fenced: str) -> list[tuple[str, str, str]]:
    return [m.groups() for m in map(_LINE.match, fenced.splitlines()) if m]


def _base(name: str) -> str:
    return name.rstrip("/").rsplit("/", 1)[-1] or name


def _want(eid: str, where: str, detail: str) -> dict:
    title = f"Go through {_base(where)}"
    for rx, fmt in _TITLES:
        m = rx.match(detail)
        if m:
            title = fmt.format(**m.groupdict())
            break
    if len(title.split()) > 10:
        title = f"Go through {_base(where)}"
    history = eid.startswith("H")
    return {
        "title": title, "cites": [eid], "why": f"{where}: {detail}.",
        "needs": ("Your earlier requests are here." if history
                  else "The file is here; nothing linked can send messages."),
        "limit": "It can draft. It cannot send anything from here.",
    }  # fmt: skip


def read(data: dict, fenced: str) -> dict:
    items = _evidence(fenced)
    words = next((d for i, _, d in items if i == "words"), "")
    found = [x for x in items if x[0] != "words"]
    pointed = [x for x in found if any(rx.match(x[2]) for rx, _ in _TITLES)] or found
    wants = [{"id": f"w{n}", **_want(*x)} for n, x in enumerate(pointed[:3], 1)]
    files = [x for x in found if not x[0].startswith("H")]
    code = any(profile_mod.kind_of(_base(w)) == "code" for _, w, _ in files)
    if words:
        who = {"claim": " ".join(words.split()[:12]), "cites": ["words"]}
    else:
        names = list(dict.fromkeys(_base(w) for _, w, _ in found))[:2]
        who = {"claim": f"Work kept in {' and '.join(names)}",
               "cites": [x[0] for x in found if _base(x[1]) in names][:2]}  # fmt: skip
    out: dict = {"level": data.get("level") or ("technical" if code else "plain"),
                 "who": who, "wants": wants}  # fmt: skip
    if words and "# earlier recommendations" in fenced and len(wants) > 1:
        gone = wants.pop()
        said = " ".join(words.split()[:8])
        wants.insert(0, {"id": "ws", "title": "Start from what you said", "cites": ["words"],
                         "why": f"You said “{said}”.", "needs": "Your words are here."})  # fmt: skip
        out["dropped"] = [{"id": gone["id"], "why": "It rested on the earlier reading"}]
    return out


_QUESTIONS = (
    ("now", "How do you do this now?",
     [{"label": "By hand"}, {"label": "In a spreadsheet"}, {"label": "It waits until later"}]),
    ("handover", "What should be handed to you when it is done?",
     [{"label": "A draft to check"}, {"label": "A short list"}, {"label": "Nothing until it is done"}]),
    ("decide", "What do you want to keep deciding yourself?",
     [{"label": "Everything", "hands_over": []},
      {"label": "Only the drafts", "hands_over": ["research", "chore"]}]),
)  # fmt: skip


def ask(data: dict, fenced: str) -> dict:
    n = int(data.get("asked") or 0)
    if n >= len(_QUESTIONS):
        return {"done": True}
    about, text, options = _QUESTIONS[n]
    picked = _PICKED.search(fenced)
    first = (picked.group(2).split(",")[0].strip() if picked else "") or next(
        (i for i, _, _ in _evidence(fenced)), "words"
    )
    return {"done": False, "question": {"about": about, "text": text, "options": options,
                                        "cite": first if n == 0 else "answer"}}  # fmt: skip


def handle(req: FakeRequest) -> dict:
    data, fenced = _material(req.last_user)
    if data.get("task") == "ask":
        return ask(data, fenced)
    return read(data, fenced)


register_fake(APP, handle)
