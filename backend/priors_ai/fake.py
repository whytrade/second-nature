"""Deterministic stand-in for the compiler model (registered with the fake
provider under ``priors_ai``). Labels each candidate with its default label and
evidence; reads a few plain words from the onboarding text as soft style
preferences.

For the skill pass (a message with ``shapes``): names each shape after what
its first accepted run asked for, writes two fixed steps, takes the revision
words as ``avoid``, and calls a shape the same job as its first target."""

from __future__ import annotations

import json
import re

from ..llm import FakeRequest, register_fake

APP = "priors_ai"

_TONE = (
    (("friendly", "casual", "relaxed", "warm"), "friendly"),
    (("formal", "professional", "corporate"), "formal"),
)
_LENGTH = (("concise", "brief", "short", "to the point"), "concise")


def _onboarding_text(message: str) -> str:
    m = re.search(r"<<<ONBOARDING\n?(.*?)\n?ONBOARDING>>>", message, re.S)
    return m.group(1) if m else ""


STEPS = ["Start from the request as written", "Keep to the shape of the accepted results"]


def skills(data: dict) -> dict:
    out = []
    for s in data.get("shapes") or []:
        smooth = s.get("smooth") or [{}]
        asked = " ".join(str(smooth[0].get("asked") or "").split()).split(" — ")[0]
        current = s.get("current") or {}
        targets = s.get("targets") or []
        out.append(
            {
                "shape": s.get("id"),
                "when": current.get("when") or asked[:80] or f"{s.get('kind', 'This')} work",
                "steps": STEPS,
                "avoid": [str(w) for w in s.get("revised") or []][:4],
                "same_as": targets[0] if targets else None,
            }
        )
    return {"skills": out}


def handle(req: FakeRequest) -> dict:
    message = req.last_user
    try:
        data = json.loads(message.split("\n<<<ONBOARDING", 1)[0])
    except (json.JSONDecodeError, ValueError):
        data = {}
    if isinstance(data, dict) and "shapes" in data:
        return skills(data)
    labels = [
        {"id": c["id"], "label": c["default_label"], "reason": c["evidence"]}
        for c in data.get("candidates", [])
    ]
    text = _onboarding_text(message).lower()
    soft = []
    for words, tone in _TONE:
        if any(re.search(rf"\b{re.escape(w)}\b", text) for w in words):
            soft.append(
                {
                    "facet": "style",
                    "field": "tone",
                    "label": "Writing tone",
                    "value": tone,
                    "reason": f"You described your work as {tone}.",
                }
            )
            break
    words, length = _LENGTH
    if any(re.search(rf"\b{re.escape(w)}\b", text) for w in words):
        soft.append(
            {
                "facet": "style",
                "field": "length",
                "label": "Writing length",
                "value": length,
                "reason": "You asked for things to be kept short.",
            }
        )
    return {"labels": labels, "soft": soft}


register_fake(APP, handle)
