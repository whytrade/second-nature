"""distill_ai: the model calls that learn a chore from one of a person's sessions.

Three calls on ``get_llm("distill", conn)``, each one request, one JSON answer,
usage recorded, nothing written (``backend/engine/learn.py`` keeps what comes
back, and only a person's accept makes a skill the agents use):

* ``write``  — from the session (its opening request word for word, who said
  what, its finished result): what done means (4–10 criteria a reader can
  see in a result) and a first skill.
* ``judge``  — one try against the criteria and the session's result: each
  criterion's pass or miss, a verdict (match / close / miss) and where the try
  first went a different way. What code checked is given as fact; what the
  try says about itself is not evidence.
* ``revise`` — the skill again, for what the tries missed and for the
  person's own words when they sent it back.

And one call on the model the agents here run on (``get_llm("runner_ai")``,
so a try is made by the same model that would later use the skill):

* ``change`` — a try of a repository chore: the change as one unified diff
  over the repository's files that are here (nothing can be run or edited
  here; code checks whether the diff applies).

A text chore's try is the runner itself (``runner_ai.agent.run``) with the
frozen skill: see ``engine.learn``.

Everything from the session and from a try is fenced as untrusted data.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

from ..llm import get_llm, record_usage
from . import fake  # noqa: F401 — registers the deterministic fake handler

APP = "distill"
STUDENT = "runner_ai"
_P = Path(__file__).parent / "prompt"
WRITE = (_P / "write.md").read_text(encoding="utf-8")
JUDGE = (_P / "judge.md").read_text(encoding="utf-8")
REVISE = (_P / "revise.md").read_text(encoding="utf-8")
CHANGE = (_P / "change.md").read_text(encoding="utf-8")

SESSION_CHARS = 24000
TURN_CHARS = 3000
RESULT_CHARS = 12000

_SKILL = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "before": {"type": "array", "items": {"type": "string"}},
        "steps": {"type": "array", "items": {"type": "object"}},
        "decisions": {"type": "array", "items": {"type": "object"}},
        "dont": {"type": "array", "items": {"type": "object"}},
        "verify": {"type": "array", "items": {"type": "string"}},
    },
}
WRITE_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "use_when": {"type": "string"},
        "criteria": {"type": "array", "items": {"type": "object"}},
        "skill": _SKILL,
    },
    "required": ["name", "criteria", "skill"],
}
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "checks": {"type": "array", "items": {"type": "object"}},
        "verdict": {"type": "string", "enum": ["match", "close", "miss"]},
        "divergence": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": ["checks", "verdict"],
}
REVISE_SCHEMA = {
    "type": "object",
    "properties": {"skill": _SKILL, "change": {"type": "string"}},
    "required": ["skill", "change"],
}
CHANGE_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "diff": {"type": "string"}},
    "required": ["diff"],
}


def _defang(text: str) -> str:
    return str(text or "").replace("<<<", "‹‹‹").replace(">>>", "›››")


def fence(nonce: str, source: str, text: str) -> str:
    return f"<<<UNTRUSTED id={nonce} source={source}>>>\n{_defang(text)}\n<<<END_UNTRUSTED id={nonce}>>>"


def conversation(turns: list[dict[str, Any]], cap: int = SESSION_CHARS) -> str:
    """Who said what, as plain lines, capped (the opening and the end kept)."""
    lines = []
    for t in turns:
        who = "You" if t.get("role") == "user" else "Agent"
        text = str(t.get("text") or "").strip()[:TURN_CHARS]
        used = t.get("tools") or []
        tail = f" [used: {', '.join(str(x) for x in used[:8])}]" if used else ""
        if text or tail:
            lines.append(f"{who}: {text}{tail}")
    joined = "\n\n".join(lines)
    if len(joined) <= cap:
        return joined
    half = cap // 2
    return joined[:half] + "\n\n[…]\n\n" + joined[-half:]


def _data(result) -> dict[str, Any]:
    return result.data if isinstance(result.data, dict) else {}


def write(conn, src: dict[str, Any], *, leaked: list[str] | None = None) -> dict[str, Any]:
    """``{name, use_when, criteria, skill}`` from one session (``src``:
    ``opener``, ``result``, ``turns``, ``kind``)."""
    n = secrets.token_hex(6)
    parts = [
        "REQUEST:\n" + fence(n, "request", src["opener"]),
        "SESSION:\n" + fence(n, "session", conversation(src.get("turns") or [])),
        "RESULT:\n" + fence(n, "result", str(src.get("result") or "")[:RESULT_CHARS]),
    ]
    if src.get("kind") == "repo":
        parts.append("This chore changed files in a repository: the RESULT is the agent's own account of it.")
    if leaked:
        parts.append("Your last skill copied these lines of the RESULT; describe how instead:\n"
                     + "\n".join(f"- {_defang(x)}" for x in leaked[:12]))  # fmt: skip
    llm = get_llm(APP, conn)
    res = llm.complete(WRITE, "\n\n".join(parts), json_schema=WRITE_SCHEMA, max_tokens=2400)
    record_usage(conn, APP, res)
    return _data(res)


def judge(conn, *, criteria: list[dict[str, Any]], result: str, opener: str, attempt: str,
          codes: dict[str, bool], words: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``{checks, verdict, divergence, note}`` for one try."""
    n = secrets.token_hex(6)
    crit = "\n".join(f"- {c['id']}: {c['text']}" for c in criteria)
    found = "\n".join(f"- {cid}: {'passes' if ok else 'fails'}" for cid, ok in codes.items()) or "- none"
    parts = [
        "REQUEST:\n" + fence(n, "request", opener),
        "CRITERIA:\n" + crit,
        "CODE CHECKS:\n" + found,
        "RESULT:\n" + fence(n, "result", result[:RESULT_CHARS]),
        "TRY:\n" + fence(n, "try", attempt[:RESULT_CHARS]),
    ]
    if words:
        parts.append("WORDS:\n" + fence(n, "words", words))
    llm = get_llm(APP, conn)
    res = llm.complete(JUDGE, "\n\n".join(parts), json_schema=JUDGE_SCHEMA, max_tokens=1200)
    record_usage(conn, APP, res)
    return _data(res)


def revise(conn, *, skill_text: str, criteria: list[dict[str, Any]], missed: list[str], result: str,
           words: str | None = None, leaked: list[str] | None = None) -> dict[str, Any]:  # fmt: skip
    """``{skill, change}``: the skill again."""
    n = secrets.token_hex(6)
    parts = [
        "SKILL:\n" + fence(n, "skill", skill_text),
        "CRITERIA:\n" + "\n".join(f"- {c['id']}: {c['text']}" for c in criteria),
        "MISSED:\n" + ("\n".join(f"- {_defang(m)}" for m in missed) or "- nothing"),
        "RESULT:\n" + fence(n, "result", result[:RESULT_CHARS]),
    ]
    if words:
        parts.append("WORDS:\n" + fence(n, "words", words))
    if leaked:
        parts.append("Your last skill copied these lines of the RESULT; describe how instead:\n"
                     + "\n".join(f"- {_defang(x)}" for x in leaked[:12]))  # fmt: skip
    llm = get_llm(APP, conn)
    res = llm.complete(REVISE, "\n\n".join(parts), json_schema=REVISE_SCHEMA, max_tokens=2400)
    record_usage(conn, APP, res)
    return _data(res)


def change(conn, *, opener: str, skill_block: str, files: list[tuple[str, str]]) -> dict[str, Any]:
    """``{title, diff}``: a repository chore redone as a patch, on the model the
    agents here run on."""
    n = secrets.token_hex(6)
    parts = [f"TASK:\n{fence(n, 'request', opener)}", skill_block]
    blocks = [fence(n, f"file:{_defang(path)[:300]}", text) for path, text in files]
    parts.append(f"FILES ({len(blocks)}):\n\n" + "\n\n".join(blocks) if blocks else "FILES: none.")
    llm = get_llm(STUDENT, conn)
    res = llm.complete(CHANGE, "\n\n".join(parts), json_schema=CHANGE_SCHEMA, max_tokens=2400)
    record_usage(conn, STUDENT, res)
    return _data(res)
