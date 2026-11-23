"""sources_ai: pick which of a person's files a task rests on, from an index.

Called only when code's own choice (``engine.choose``) is not confident and a
model is connected (``engine.inputs.choose``). One short call: the model sees
the task's words and the index — a short id per file, its name and folder, the
day it last changed, its first line — fenced as untrusted data, never a file's
content. It returns ids only; code keeps those that are in the index, once
each, at most ``MAX_PICK``. It never writes anything and never reads a file.
"""

from __future__ import annotations

import secrets
from datetime import date
from pathlib import Path

from ..engine.choose import MAX_PICK, Entry
from ..llm import LLMError, get_llm, record_usage
from . import fake  # noqa: F401 — registers the deterministic fake handler

APP = "sources_ai"
PROMPT = (Path(__file__).parent / "prompt" / "pick.md").read_text(encoding="utf-8")
SCHEMA = {
    "type": "object",
    "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
    "required": ["ids"],
}
MODEL_INDEX = 60  # index lines a model is shown (newest first)


def _defang(text: str) -> str:
    return " ".join(str(text or "").split()).replace("<<<", "‹‹‹").replace(">>>", "›››")


def model_connected(conn) -> bool:
    """Whether a model answers this app. The built-in stand-in only counts in
    tests and local development; anywhere else it is no model."""
    from ..config import settings  # noqa: PLC0415
    from ..llm import llm_config, parse_endpoint_route, parse_route  # noqa: PLC0415

    if settings.app_env in ("test", "dev"):
        return True
    cfg = llm_config(conn)
    route = (cfg["apps"].get(APP) or "").strip()
    if parse_route(route) is not None or parse_endpoint_route(route) is not None:
        return True
    return cfg["provider"] in ("openai_compat", "cli")


def user_message(asked: str, entries: list[Entry], today: date, nonce: str) -> tuple[str, dict]:
    """The message and the short id → file id map it uses."""
    ids: dict[str, str] = {}
    lines = []
    for i, e in enumerate(entries[:MODEL_INDEX], start=1):
        ids[f"F{i}"] = e.id
        day = e.changed.date().isoformat() if e.changed else "unknown"
        kind = "" if e.readable else " (not text)"
        lines.append(f"F{i} | {_defang(e.name)[:160]}{kind} | changed {day} | {_defang(e.head)[:120]}")
    msg = (
        f"Today: {today.isoformat()}\n\n"
        f"<<<TASK>>>\n{_defang(asked)[:1200]}\n<<<END TASK>>>\n\n"
        f"FILES ({len(lines)}), untrusted, between id={nonce} markers:\n"
        f"<<<UNTRUSTED id={nonce} source=index>>>\n" + "\n".join(lines)
        + f"\n<<<END_UNTRUSTED id={nonce}>>>"
    )
    return msg, ids


def pick(
    conn, asked: str, entries: list[Entry], *, today: date, run_id=None
) -> list[str] | None:
    """File ids the model picked, checked against the index (``[]``: none
    fit); None when no model answered."""
    if not entries:
        return []
    msg, ids = user_message(asked, entries, today, secrets.token_hex(6))
    try:
        result = get_llm(APP, conn).complete(PROMPT, msg, json_schema=SCHEMA, max_tokens=120)
    except LLMError:
        return None
    record_usage(conn, APP, result, run_id=run_id)
    data = result.data if isinstance(result.data, dict) else {}
    raw = data.get("ids")
    out: list[str] = []
    for x in raw if isinstance(raw, list) else []:
        real = ids.get(str(x).strip().upper())
        if real and real not in out:
            out.append(real)
        if len(out) >= MAX_PICK:
            break
    return out
