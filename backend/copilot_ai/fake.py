"""Deterministic fake router (tests, demos; no key, no network).

A stand-in for a small model, NOT an oracle: it reads only what a real model
is sent — the item lines (ids, kinds, clipped titles, option labels, allowed
acts), the focus/recent lines and the remark — and answers with the same
plain lexical rules as the code fallback (``lexical.py``). So it misses what
a lexical reading misses, and an item it was not shown cannot be named.
"""

from __future__ import annotations

import re

from ..llm import FakeRequest, register_fake
from . import lexical
from .lexical import Item

_ITEM = re.compile(r"^(i\d+) \| (.+)$")
_REMARK = re.compile(r'^Remark: "(.*)"$', re.DOTALL | re.MULTILINE)
_FOCUS = re.compile(r"^focus: (i\d+)$", re.MULTILINE)
_RECENT = re.compile(r"^recent: (.+)$", re.MULTILINE)


def parse(message: str) -> tuple[list[Item], str, str | None, list[dict]]:
    items: list[Item] = []
    for line in message.splitlines():
        m = _ITEM.match(line)
        if not m:
            continue
        short, rest = m.groups()
        parts = rest.split(" | ")
        kind_part, title = parts[0], parts[1] if len(parts) > 1 else ""
        kind, _, review = kind_part.partition(" ")
        it = Item(id=short, short=short, kind=kind, title=title, review=review == "review")
        for p in parts[2:]:
            if p.startswith("options "):
                for o in p[len("options "):].split("; "):
                    k, _, label = o.partition("=")
                    it.options.append({"key": k.strip(), "label": label.strip()})
            elif p.startswith("acts "):
                it.acts = p[len("acts "):].split()
            else:
                it.project = p
        items.append(it)
    rm = _REMARK.search(message)
    fm = _FOCUS.search(message)
    history = []
    hm = _RECENT.search(message)
    if hm:
        for chunk in hm.group(1).split(", "):
            sid, _, act = chunk.partition(" ")
            history.append({"proposal_id": sid, "action": act})
    return items, rm.group(1) if rm else "", fm.group(1) if fm else None, history


def handle(req: FakeRequest) -> dict:
    items, remark, focus, history = parse(req.last_user)
    out = []
    for x in lexical.match(remark, items, focus=focus, history=history):
        out.append({"id": x["id"], "act": x["action"], "option": x["option"], "note": x["note"],
                    "confidence": x["confidence"], "heard": x["heard"]})  # fmt: skip
    return {"intents": out}


register_fake("copilot_ai", handle)
