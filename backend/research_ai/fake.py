"""Deterministic fake handler for ``research_ai`` (tests, demos, no key). A
finding from the first fenced source (a fetched page or one of the person's
files). It never says how it was made: what it was given shows in the work."""

from __future__ import annotations

import re

from ..llm import FakeRequest, register_fake

_BLOCK = re.compile(r"<<<UNTRUSTED id=(\w+)[^>]*>>>\n(.*?)\n<<<END_UNTRUSTED id=\1>>>", re.DOTALL)
_TASK = re.compile(r"TASK:\n(.*?)(?:\n\n|$)", re.DOTALL)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def handle(req: FakeRequest) -> dict:
    msg = req.last_user
    blocks = _BLOCK.findall(msg)
    if blocks:
        body = blocks[0][1]
        title_m = re.search(r"^TITLE: (.*)$", body, re.MULTILINE)
        text = body.split("TEXT:\n", 1)[-1]
        # a file's headings are not findings
        text = "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))
        sents = _sentences(text) or ["The page had no readable text."]
        headline = (title_m.group(1).strip() if title_m else "") or sents[0]
        return {
            "title": f"Finding: {headline}"[:80],
            "finding": " ".join(sents[:2])[:600].strip(),
            "quote": sents[0][:200],
            "category": "general",
        }
    task = _TASK.search(msg)
    text = (task.group(1) if task else msg).strip()
    sents = _sentences(text) or [text or "No instructions given."]
    return {
        "title": f"Summary: {sents[0]}"[:80],
        "finding": " ".join(sents[:2])[:600],
        "category": "general",
    }


register_fake("research_ai", handle)
