"""Questions a task carries (``spec.ask``): asked one at a time before the
work starts, and only when nothing on record already answers them.

``spec.ask`` is written by code, never directly by a model: a planner question
that only matters for one step is checked (``planner_ai.normalize_question``)
and placed on that step. ``[{title, label?, options: [{label, value}],
settles?}]``, at most ``MAX_ASKS``.
``next_question`` returns the next one to ask as the worker's question shape,
or None when all are answered, dismissed, or known:

* answered or dismissed — ``spec.answers`` holds an entry for that title;
* ``settles`` names a field a person CONFIRMED (``settle.known``) — not asked;
* ``settles`` names a field with only a guess or a suggestion — asked, with
  that option pre-selected (``leaning``); a person still answers.

The answer lands in ``spec.answers`` through ``tasks.requeue`` like any task
question, and an answered ``settles`` question teaches the priors feed.
"""

from __future__ import annotations

from typing import Any

MAX_ASKS = 3
KEYS = "ABCDEFGH"


def _answered(spec: dict[str, Any]) -> set[str]:
    return {
        str(a.get("question"))
        for a in spec.get("answers") or []
        if isinstance(a, dict) and a.get("question")
    }


def next_question(conn, task: dict) -> dict | None:
    from ..priors import settle  # noqa: PLC0415

    spec = task.get("spec") or {}
    asks = [a for a in spec.get("ask") or [] if isinstance(a, dict) and a.get("title")]
    done = _answered(spec)
    for ask in asks[:MAX_ASKS]:
        title = str(ask["title"])[:300]
        if title in done:
            continue
        options = [
            {"key": KEYS[i], "label": str(o["label"])[:200], "value": o.get("value")}
            for i, o in enumerate((ask.get("options") or [])[: len(KEYS)])
            if isinstance(o, dict) and o.get("label")
        ]
        if len(options) < 2:
            continue
        q: dict[str, Any] = {"title": title, "options": options, "body": "", "payload": {}}
        key = ask.get("settles")
        if isinstance(key, str):
            verdict = settle.known(conn, key)
            if verdict.state == settle.CONFIRMED:
                continue  # a person already settled it
            q["payload"]["settles"] = key
            if verdict.state in (settle.DERIVED, settle.INFERRED):
                want = str(verdict.value).strip().lower()
                hit = next((o for o in options if str(o["value"]).strip().lower() == want), None)
                if hit is not None:
                    q["leaning"] = hit["key"]
                    q["body"] = f"Leaning {hit['label']}: {verdict.reason}"[:500]
        return q
    return None
