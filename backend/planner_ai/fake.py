"""Deterministic fake planner (tests, demos, no key). No network.

Reads the goal from the user message (between the GOAL markers) and the tool
list from the system prompt, and builds 2–3 milestones. Media goals get real
media tool tasks when those tools are available; ambiguous goals ("?" or the
word "or") also get one question with options A/B.

A goal that mentions captions gets the captions question, which declares what
it settles (``settles: "delivery.captions"``, a ``value`` per option) — unless
the system prompt lists that field under SETTLED, in which case the fake
plans with the settled value and asks nothing.

A goal that names an action no listed tool can do (send email, publish,
calendar, invoices) lists it under ``missing`` instead of pretending.

With the person's own material as context (onboarding), every task rests on
the first evidence id given, and one question is put on the drafting step it
blocks.
"""

from __future__ import annotations

import re

from ..llm import FakeRequest, register_fake

_GOAL = re.compile(r"<<<GOAL>>>\n(.*?)\n<<<END GOAL>>>", re.DOTALL)
_CAPTION_WORDS = re.compile(r"\b(caption\w*|subtitle\w*)\b", re.I)
_SETTLED_LINE = re.compile(r"^- ([a-z_]+\.[a-z_.]+) = (.+)$", re.MULTILINE)
_MEDIA_WORDS = re.compile(r"\b(video|clip|clips|transcode|media|footage|film)\b", re.I)
_MATERIAL = re.compile(r"<<<MATERIAL>>>\n(.*?)\n<<<END MATERIAL>>>", re.DOTALL)
STEP_QUESTION = {
    "title": "Start with the oldest or the newest?",
    "options": [{"key": "A", "label": "Oldest first"}, {"key": "B", "label": "Newest first"}],
}


def _goal(req: FakeRequest) -> str:
    m = _GOAL.search(req.last_user)
    return (m.group(1) if m else req.last_user).strip()


def _short(text: str, n: int = 60) -> str:
    text = re.sub(r"\s+", " ", text).strip().rstrip(".?!")
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _tools(req: FakeRequest) -> set[str]:
    # The rules text also says "AVAILABLE TOOLS": take the block under the heading itself.
    block = req.system.rsplit("AVAILABLE TOOLS\n", 1)[-1].split("\n\n", 1)[0]
    return set(re.findall(r"^- ([a-z_]+\.[a-z_]+)", block, re.MULTILINE))


def _settled(req: FakeRequest) -> dict[str, str]:
    if "\nSETTLED (" not in req.system:
        return {}
    block = req.system.split("\nSETTLED (", 1)[1].split("\n\n", 1)[0]
    return dict(_SETTLED_LINE.findall(block))


CAPTIONS_QUESTION = {
    "title": "Burn captions in, or ship a sidecar file?",
    "settles": "delivery.captions",
    "options": [
        {"key": "A", "label": "Burn in", "value": "burn-in",
         "detail": "Always on screen; reads with the sound off."},
        {"key": "B", "label": "Sidecar file", "value": "sidecar",
         "detail": "Viewers switch them on; the picture stays clean."},
    ],
}  # fmt: skip  (no leaning: the fake does not guess; code sets one from priors)


def _question(goal: str) -> dict | None:
    if "?" not in goal and not re.search(r"\bor\b", goal, re.I):
        return None
    m = re.search(r"([\w\s-]{1,60}?)\s+\bor\b\s+([\w\s-]{1,60})", goal, re.I)
    if m:
        left = " ".join(m.group(1).split()[-3:]) or "First option"
        right = " ".join(m.group(2).split()[:3]) or "Second option"
    else:
        left, right = "Narrow first pass", "Broad first pass"
    return {
        "title": f"Which direction first: {left} or {right}?",
        "options": [
            {
                "key": "A",
                "label": left[:1].upper() + left[1:],
                "detail": "Start here; smaller scope.",
            },
            {"key": "B", "label": right[:1].upper() + right[1:], "detail": "Start here instead."},
        ],
        "leaning": "A",
    }


# An action in the goal → the kind of tool it needs, and a word a linked tool's
# name would carry if this workspace had one.
_NEEDS = (
    (re.compile(r"\b(e-?mails?|mail|inbox|newsletter)\b", re.I), "mail", "a tool that can send email"),
    (re.compile(r"\b(post|publish|upload)\w*\b", re.I), "publish", "a tool that can publish to that site"),
    (re.compile(r"\b(calendar|meetings?|appointments?)\b", re.I), "calendar", "a tool that can read and write a calendar"),
    (re.compile(r"\b(invoices?|payments?|charge)\b", re.I), "invoice", "a tool that can create invoices or take payments"),
)  # fmt: skip


def _missing(goal: str, tools: set[str]) -> list[dict]:
    out = []
    for pattern, word, need in _NEEDS:
        m = pattern.search(goal)
        if m and not any(word in t for t in tools):
            out.append({"need": need, "why": f'The goal mentions "{m.group(0)}".'})
    return out


def handle(req: FakeRequest) -> dict:
    goal = _goal(req)
    short = _short(goal)
    tools = _tools(req)
    media = {"media.probe", "media.transcode", "media.thumbnail"} <= tools
    if media and _MEDIA_WORDS.search(goal):
        milestones = [
            {
                "name": "Source check",
                "tasks": [
                    {
                        "title": "Probe the source clip",
                        "kind": "ops",
                        "description": "Read duration, resolution and codecs of the source.",
                        "spec": {"tool": "media.probe", "args": {"input": "sample"}},
                    },
                    {
                        "title": "Collect delivery specs",
                        "kind": "research",
                        "description": "List the formats and sizes each destination expects.",
                        "spec": {"instructions": f"Find the delivery specs that apply to: {short}"},
                    },
                ],
            },
            {
                "name": "Deliverables",
                "tasks": [
                    {
                        "title": "Transcode the clip to 1080p mp4",
                        "kind": "ops",
                        "description": "One H.264 mp4 at 1080 lines.",
                        "spec": {
                            "tool": "media.transcode",
                            "args": {"input": "sample", "height": 1080, "format": "mp4"},
                        },
                    },
                    {
                        "title": "Grab a poster thumbnail",
                        "kind": "ops",
                        "description": "A still frame for the listing.",
                        "spec": {"tool": "media.thumbnail", "args": {"input": "sample"}},
                    },
                ],
            },
            {
                "name": "Handoff",
                "tasks": [
                    {
                        "title": "Write delivery notes",
                        "kind": "chore",
                        "description": "File names, sizes and where each one goes.",
                        "spec": {"instructions": f"Write short delivery notes for: {short}"},
                    }
                ],
            },
        ]
    else:
        milestones = [
            {
                "name": "Understand",
                "tasks": [
                    {
                        "title": f"Research: {_short(goal, 50)}",
                        "kind": "research",
                        "description": "What is known, what is missing, who decides.",
                        "spec": {"instructions": f"Summarise what matters for: {short}"},
                    }
                ],
            },
            {
                "name": "Build",
                "tasks": [
                    {
                        "title": "Draft the first version",
                        "kind": "build",
                        "description": "A reviewable first draft.",
                        "spec": {"instructions": f"Draft a first version for: {short}"},
                    },
                    {
                        "title": "List open decisions",
                        "kind": "build",
                        "description": "Each decision with options and a leaning.",
                        "spec": {"instructions": f"List the open decisions for: {short}"},
                    },
                ],
            },
            {
                "name": "Wrap up",
                "tasks": [
                    {
                        "title": "Checklist and handoff",
                        "kind": "chore",
                        "description": "What shipped, where it lives, what is next.",
                        "spec": {"instructions": f"Write the handoff checklist for: {short}"},
                    }
                ],
            },
        ]
    answered = re.search(r"ANSWERS the owner already gave.*?:\n(.*)", req.last_user, re.DOTALL)
    if answered:
        note = answered.group(1).strip().splitlines()[-1].lstrip("- ")
        first = milestones[0]["tasks"][0]
        first["description"] = f"With your answer ({note}). {first.get('description', '')}".strip()
    material = _MATERIAL.search(req.last_user)
    first_id = material.group(1).split(" ", 1)[0] if material else ""
    first_id = first_id if re.fullmatch(r"[EH]\d+", first_id) else ""
    if first_id:
        for m in milestones:
            for t in m["tasks"]:
                t["rests_on"] = first_id
    out: dict = {"milestones": milestones}
    missing = _missing(goal, tools)
    if missing:
        out["missing"] = missing
    q = None if answered else _question(goal)
    if not answered and _CAPTION_WORDS.search(goal):
        captions = _settled(req).get("delivery.captions")
        q = None if captions else {**CAPTIONS_QUESTION}
        if captions:
            first = milestones[0]["tasks"][0]
            first["description"] = f"Captions: {captions}. {first.get('description', '')}".strip()
    if q is None and not answered and first_id:
        q = {**STEP_QUESTION, "blocks": milestones[1]["tasks"][0]["title"]}
    if q:
        out["question"] = q
    return out


register_fake("planner_ai", handle)
