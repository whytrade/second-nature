"""Deterministic fake for ``sources_ai``: picks the index lines that share a
word of five letters or more (its first five letters) with the task, at most
three; none when nothing shares one."""

from __future__ import annotations

import re

from ..llm import FakeRequest, register_fake

_TASK = re.compile(r"<<<TASK>>>\n(.*?)\n<<<END TASK>>>", re.DOTALL)
_LINE = re.compile(r"^(F\d+) \| (.*)$", re.MULTILINE)
_WORD = re.compile(r"[a-z]{5,}")


def _roots(text: str) -> set[str]:
    return {w[:5] for w in _WORD.findall(text.lower())}


def handle(req: FakeRequest) -> dict:
    msg = req.last_user
    m = _TASK.search(msg)
    want = _roots(m.group(1) if m else "") - {"today", "write", "draft", "please", "notes"}
    index = msg.split("source=index>>>", 1)[-1]
    out = [fid for fid, rest in _LINE.findall(index) if want & _roots(rest.rsplit("| changed", 1)[0] + rest.rsplit("|", 1)[-1])]
    return {"ids": out[:3]}


register_fake("sources_ai", handle)
