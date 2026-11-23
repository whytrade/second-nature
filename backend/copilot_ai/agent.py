"""The intent router: a spoken (or typed) remark about the queue → intents.

``route(conn, session, utterance, visible=…, focus=…, history=…)`` returns
``{"intents": [...], "tokens", "ms", "source"}`` and writes NOTHING but the
model's usage row. Committing an intent is the client's act, through the same
resolve door as a click (``decided_via='voice'``), after an undo window.

The model only directs: a tiny prompt (the items on screen, capped), a small
JSON answer. Code owns the rest:

* every intent is validated — the item must be in the context and pending,
  the act allowed for its kind, a question's option one of its keys; anything
  else is dropped;
* what voice may NOT commit on its own is decided here, never by the model:
  learned facts, anything whose task tool sends/spends/deletes/publishes, a
  plan with edits → ``needs_confirm`` regardless of confidence;
* the model unreachable or answering garbage → the deterministic matcher
  (``lexical.py``) answers instead (``source: "fallback"``).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from .. import db
from ..config import settings
from ..llm import get_llm, record_usage
from . import lexical
from .lexical import Item

log = logging.getLogger(__name__)

APP = "copilot_ai"
VISIBLE_MAX = 40  # ids the client may send (cards, scope rows, folded rows)
PROMPT_CAP = 8  # items the model sees: what is on screen, plus any folded one named
HISTORY_MAX = 5
TITLE_MAX = 72
INTENTS_MAX = 8
SYSTEM = (Path(__file__).parent / "prompt" / "route.md").read_text()

SCHEMA = {
    "type": "object",
    "properties": {
        "intents": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "act": {"type": "string", "enum": list(lexical.ACTIONS)},
                    "option": {"type": ["string", "null"]},
                    "note": {"type": "string"},
                    "confidence": {"type": "number"},
                    "heard": {"type": "string"},
                },
                "required": ["id", "act"],
            },
        }
    },
    "required": ["intents"],
}

_ACTS = {
    "question": ["answer", "reject", "later"],
}
_DEFAULT_ACTS = ["accept", "reject", "later"]
GATED = ("send", "spend", "delete", "publish")


# --- context ---------------------------------------------------------------------------


def load_items(conn, visible: list) -> tuple[list[Item], dict[str, dict]]:
    """The pending proposals named in ``visible``, in that order, as router
    items (+ their rows). Ids that are gone, decided or another tenant's
    (RLS) simply are not there."""
    from ..engine import delegate  # noqa: PLC0415

    ids: list[UUID] = []
    for v in visible[:VISIBLE_MAX]:
        try:
            u = UUID(str(v))
        except ValueError:
            continue
        if u not in ids:
            ids.append(u)
    if not ids:
        return [], {}
    rows = db.query(
        conn,
        """
        SELECT pr.*, p.name AS project_name, tp.key || '-' || t.seq AS task_ref,
               t.spec AS task_spec
        FROM proposals pr
        LEFT JOIN projects p ON p.id = pr.project_id
        LEFT JOIN tasks t ON t.id = pr.task_id
        LEFT JOIN projects tp ON tp.id = t.project_id
        WHERE pr.id = ANY(%s) AND pr.status = 'pending'
        """,
        (ids,),
    )
    by_id = {r["id"]: r for r in rows}
    items, out_rows = [], {}
    for n, u in enumerate([i for i in ids if i in by_id], start=1):
        r = by_id[u]
        acts = list(_ACTS.get(r["kind"], _DEFAULT_ACTS))
        stage = delegate.gate_stage(r)
        if r["kind"] in ("change", "insight") and stage in delegate.GATE_STAGES:
            if delegate.eligibility(conn, r) is None:
                acts.append("hand_over")
        items.append(
            Item(
                id=str(u),
                short=f"i{n}",
                kind=r["kind"],
                title=r["title"],
                project=r["project_name"] or "",
                ref=r["task_ref"] or "",
                options=[{"key": str(o.get("key")), "label": str(o.get("label", ""))}
                         for o in (r["options"] or []) if isinstance(o, dict)],  # fmt: skip
                acts=acts,
                leaning=r["leaning"],
                review=stage in ("review", "approve"),
            )
        )
        out_rows[str(u)] = r
    return items, out_rows


def prompt_items(items: list[Item], named: set[str]) -> list[Item]:
    """What the model sees: the first ``PROMPT_CAP`` on screen, with any
    folded item the person named swapped in for the unnamed tail."""
    head = items[:PROMPT_CAP]
    extra = [it for it in items[PROMPT_CAP:] if it.id in named]
    if not extra:
        return head
    keep = [it for it in head if it.id in named]
    rest = [it for it in head if it.id not in named]
    room = PROMPT_CAP - len(keep) - len(extra)
    chosen = {it.id for it in keep + extra + rest[: max(room, 0)]}
    return [it for it in items if it.id in chosen][:PROMPT_CAP]


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def item_line(it: Item) -> str:
    parts = [it.short, it.kind + (" review" if it.review else ""), _clip(it.title, TITLE_MAX)]
    if it.project:
        parts.append(_clip(it.project, 28))
    if it.options:
        parts.append("options " + "; ".join(f"{o['key']}={_clip(o['label'], 24)}"
                                            for o in it.options))  # fmt: skip
    parts.append("acts " + " ".join(it.acts))
    return " | ".join(parts)


def build_message(items: list[Item], utterance: str, *, focus: str | None,
                  history: list[dict]) -> str:  # fmt: skip
    short = {it.id: it.short for it in items}
    lines = ["Items:", *(item_line(it) for it in items)]
    if focus in short:
        lines.append(f"focus: {short[focus]}")
    recent = [f"{short[h['proposal_id']]} {h.get('action')}" for h in history
              if h.get("proposal_id") in short]  # fmt: skip
    if recent:
        lines.append("recent: " + ", ".join(recent))
    lines.append(f'Remark: "{_clip(utterance, 600)}"')
    return "\n".join(lines)


# --- validation + rules ---------------------------------------------------------------


def _tool_effect(row: dict, conn=None) -> tuple[str | None, str | None]:
    from .. import tools  # noqa: PLC0415

    spec = row.get("task_spec") or {}
    name = spec.get("tool") if isinstance(spec, dict) else None
    if not name:
        return None, None
    try:
        return name, tools.get(name, conn).effect
    except tools.ToolNotFound:
        return name, None


def needs_confirm(row: dict, action: str, conn=None) -> str | None:
    """Why this intent must not commit without a yes — code, not the model."""
    if action == "later":
        return None  # hides it until tomorrow; nothing is decided
    if row["kind"] == "fact":
        return "a learned fact: only you confirm those"
    tool, eff = _tool_effect(row, conn)
    if eff in GATED:
        return f"{tool} has effect {eff}"
    if row["kind"] == "plan" and action == "accept" and row.get("final_payload") is not None:
        return "the plan has edits"
    return None


def validate(raw: Any, items: list[Item], utterance: str, *, by_short: bool) -> list[dict]:
    """Keep only intents that name an item in context, an act its kind allows
    and (for answers) one of its option keys. Two items heard from the same
    words → both capped as candidates."""
    if not isinstance(raw, list):
        return []
    index = {(it.short if by_short else it.id): it for it in items}
    low_utt = " ".join(utterance.lower().split())
    out: list[dict] = []
    seen: set[str] = set()
    for x in raw[: INTENTS_MAX * 2]:
        if not isinstance(x, dict):
            continue
        it = index.get(str(x.get("id", "")).strip())
        act = x.get("act", x.get("action"))
        if it is None or act not in lexical.ACTIONS or act == "none" or act not in it.acts:
            continue
        if it.id in seen:
            continue
        option = x.get("option")
        if act == "answer":
            keys = {o["key"] for o in it.options}
            option = str(option).strip() if option is not None else None
            if option not in keys:
                upper = {k.upper(): k for k in keys}
                option = upper.get((option or "").upper())
            if option is None:
                continue
        else:
            option = None
        try:
            conf = float(x.get("confidence", 0.5))
        except (TypeError, ValueError):
            conf = 0.5
        conf = max(0.0, min(1.0, conf))
        heard = _clip(str(x.get("heard") or ""), lexical.NOTE_MAX)
        if heard and " ".join(heard.lower().split()).strip(" .…") not in low_utt:
            conf = min(conf, 0.5)  # words the person did not say: unsure at best
        note = _clip(str(x.get("note") or ""), lexical.NOTE_MAX)
        out.append({
            "item": it, "action": act, "option": option,
            "destination": "not_doing" if (act == "reject" and it.kind == "scope") else None,
            "note": note, "confidence": round(conf, 2), "heard": heard or _clip(utterance, 200),
            "ambiguous": bool(x.get("ambiguous")),
        })  # fmt: skip
        seen.add(it.id)
    by_heard: dict[str, list[dict]] = {}
    for o in out:
        by_heard.setdefault(o["heard"].lower(), []).append(o)
    for group in by_heard.values():
        acts = {g["action"] for g in group}
        if len(group) > 1 and len(acts) == 1 and all(g["confidence"] <= 0.5 for g in group):
            for g in group:
                g["ambiguous"] = True
    return out[:INTENTS_MAX]


def _shape(o: dict, row: dict, conn=None) -> dict:
    it: Item = o["item"]
    label = next((op["label"] for op in it.options if op["key"] == o["option"]), None)
    why = needs_confirm(row, o["action"], conn)
    return {
        "proposal_id": it.id,
        "kind": it.kind,
        "title": it.title,
        "action": o["action"],
        "option": o["option"],
        "option_label": label,
        "destination": o["destination"],
        "note": o["note"],
        "confidence": o["confidence"],
        "heard": o["heard"],
        "ambiguous": o["ambiguous"],
        "needs_confirm": why is not None,
        "why": why,
    }


# --- the door ---------------------------------------------------------------------------


def route(
    conn,
    session,
    utterance: str,
    *,
    visible: list,
    focus: str | None = None,
    history: list[dict] | None = None,
) -> dict:
    t0 = time.monotonic()
    utterance = (utterance or "").strip()
    history = [h for h in (history or [])[-HISTORY_MAX:] if isinstance(h, dict)]
    items, rows = load_items(conn, visible)
    focus = str(focus) if focus else None
    if not items or not utterance:
        return {"intents": [], "tokens": 0, "ms": int((time.monotonic() - t0) * 1000),
                "source": "none"}  # fmt: skip

    lex = lexical.match(utterance, items, focus=focus, history=history)
    shown = prompt_items(items, {x["id"] for x in lex})
    tokens, source = 0, "model"
    intents: list[dict] | None = None
    try:
        llm = get_llm(APP, conn)
        if hasattr(llm, "timeout"):
            llm.timeout = settings.copilot_timeout_s
        message = build_message(shown, utterance, focus=focus, history=history)
        res = llm.complete(SYSTEM, message, json_schema=SCHEMA, max_tokens=320)
        record_usage(conn, APP, res)
        tokens = res.tokens_in + res.tokens_out
        data = res.data if isinstance(res.data, dict) else _parse_json(res.text)
        if isinstance(data, dict) and isinstance(data.get("intents"), list):
            intents = validate(data["intents"], shown, utterance, by_short=True)
    except Exception as e:  # noqa: BLE001 — the router must never take the queue down
        log.warning("copilot_ai: model unavailable, using the lexical matcher: %s", e)
    if intents is None:
        source = "fallback"
        intents = validate(lex, items, utterance, by_short=False)
    return {
        "intents": [_shape(o, rows[o["item"].id], conn) for o in intents],
        "tokens": tokens,
        "ms": int((time.monotonic() - t0) * 1000),
        "source": source,
    }


def _parse_json(text: str) -> Any:
    from ..llm import extract_json  # noqa: PLC0415

    return extract_json(text or "")
