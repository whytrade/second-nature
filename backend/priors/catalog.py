"""Facet catalog + deterministic labels.

Facet rows are created lazily (``store.ensure_facet``) with a label and
description from ``FACETS``; unknown keys get a titled label. Field labels
here are the deterministic fallback — the compiler's model may replace them
with a better name, but a field never lacks a checkable label.
"""

from __future__ import annotations

import json
from typing import Any

FACETS: dict[str, tuple[str, str]] = {
    "gates": (
        "Gates",
        "Which stages may pass without asking you. Only a value you confirmed can skip a gate.",
    ),
    "capabilities": (
        "Capabilities",
        "What your organisation does, and which packs that calls for.",
    ),
    "media": ("Media", "How you have media processed: sizes, formats, quality."),
    "style": ("Style", "How you like writing to read: tone, length, wording."),
    "research": ("Research", "How you have research run: sources, depth, format."),
    "delivery": (
        "Delivery",
        "Where your work is published and in what form: platform, format, captions.",
    ),
    "edits": (
        "Edits",
        "Edits you made to proposals that do not map to a setting yet. Kept as history.",
    ),
    "how": (
        "How things get done here",
        "How a kind of job was done, from work that went through as first handed in. "
        "Shapes drafts only.",
    ),
}


# "<facet>.<field>" → label + allowed values ({value: aliases}; None = free text).
SETTLEABLE: dict[str, dict[str, Any]] = {
    "delivery.platform": {"label": "Published on", "values": None},
    "delivery.format": {
        "label": "Format",
        "values": {
            "short-form": ("short", "shortform", "short-form-vertical", "vertical", "shorts"),
            "long-form": ("long", "longform", "long-form-documentary", "documentary"),
        },
    },
    "delivery.captions": {
        "label": "Captions",
        "values": {
            "burn-in": ("burned-in", "burnt-in", "burn-in-captions", "open-captions"),
            "sidecar": ("sidecar-file", "srt", "vtt", "closed-captions"),
            "both": ("burn-in-and-sidecar", "sidecar-and-burn-in"),
        },
    },
}

# settled key → [(source key, words, suggested value, why)]: the suggestion
# holds when the source field's value contains one of the words ("A vertical
# cut for phones", "Social feeds"). A suggestion, whatever the trust of its
# source: it may set a leaning, never answer a question.
INFERENCES: dict[str, list[tuple[str, frozenset[str], str, str]]] = {
    "delivery.captions": [
        ("delivery.format", frozenset({"short", "shortform", "shorts", "vertical", "reel", "reels"}),
         "burn-in", "The format is short-form; short-form work usually has captions burned in."),
        ("delivery.format", frozenset({"long", "longform", "documentary", "feature"}),
         "sidecar", "The format is long-form; long-form work usually ships captions as a sidecar file."),
        ("delivery.platform", frozenset({"social"}),
         "burn-in", "It is published on social feeds; work there usually has captions burned in."),
    ],
}  # fmt: skip


def suggestion(key: str, known: dict[str, Any]) -> tuple[str, Any, str] | None:
    """(source key, suggested value, why) for ``key`` from the values of
    other fields (``known``: source key → value), first match wins."""
    for src, words, value, why in INFERENCES.get(key, []):
        raw = known.get(src)
        if isinstance(raw, str) and words & set(_slug(raw).split("-")):
            return src, value, why
    return None


def _slug(text: str) -> str:
    return "-".join("".join(c if c.isalnum() else " " for c in text.lower()).split())


def choice(key: str, raw: Any) -> Any:
    """``raw`` as a value of the settleable field ``key``, or None when it is
    not one. Listed fields take a listed value (or an alias, or a longer
    phrase that starts with one: "short-form vertical"); free fields take
    any short text."""
    spec = SETTLEABLE.get(key)
    if spec is None or not isinstance(raw, str) or not raw.strip():
        return None
    values = spec["values"]
    if values is None:
        return raw.strip()[:80]
    slug = _slug(raw)
    for value, aliases in values.items():
        if slug == value or slug in aliases:
            return value
    for value in values:
        if slug.startswith(value + "-"):
            return value
    return None


def settles_block() -> str:
    """Prompt lines: the fields a question may settle and their values."""
    lines = []
    for key, spec in SETTLEABLE.items():
        values = " | ".join(spec["values"]) if spec["values"] else "<short text>"
        lines.append(f"- {key}: {values}")
    return "\n".join(lines)


def titled(key: str) -> str:
    return key.replace("_", " ").replace(".", " ").strip().capitalize() or key


def facet_label(key: str) -> tuple[str, str]:
    return FACETS.get(key, (titled(key), ""))


STAGES = {"plan": "plan", "run": "run", "review": "review", "approve": "approval"}


def field_label(facet: str, field: str, *, pack_name: str | None = None) -> str:
    """Deterministic, checkable label for a field."""
    if f"{facet}.{field}" in SETTLEABLE:
        return SETTLEABLE[f"{facet}.{field}"]["label"]
    if facet == "gates" and field.startswith("delegate.review."):
        return f"Let the reviewer handle {field.split('.', 2)[2]} reviews"
    if facet == "gates" and field.startswith("auto_pass.tool."):
        return f"Let {field.removeprefix('auto_pass.tool.')} run without asking"
    if facet == "gates" and field.startswith("auto_pass."):
        parts = field.split(".")
        if len(parts) == 3:
            stage = STAGES.get(parts[1], parts[1])
            return f"Skip the {stage} gate for {parts[2]} tasks"
    if facet == "capabilities" and field.startswith("pack."):
        key = field.split(".", 1)[1]
        return f"{pack_name or titled(key)} pack"
    if "." in field:
        head, tail = field.split(".", 1)
        return f"{titled(head)} {titled(tail).lower()}"
    return titled(field)


_PROPOSAL_WORDS = {
    "plan": "plans", "change": "results", "insight": "findings", "scope": "suggested tasks",
    "question": "questions", "risk": "risks", "blocker": "blockers", "fact": "learned facts",
}  # fmt: skip
_GATE_SENTENCE = {
    "plan": "Plans for {k} tasks accepted as proposed",
    "run": "{K} tasks let run as proposed",
    "review": "Results of {k} tasks accepted as handed in",
    "approve": "{K} tasks approved as handed in",
}


def _words(name: str) -> str:
    return " ".join(name.replace("_", " ").replace("-", " ").split())


def _tool_words(tool: str) -> str:
    """``media.transcode`` → ``transcode``: the step, not the code name."""
    return _words(tool.split(".", 1)[-1]) or "a tool"


def _singular(word: str) -> str:
    return word[:-1] if word.endswith("s") and not word.endswith("ss") and len(word) > 3 else word


def correction_sentence(row: dict[str, Any]) -> str:
    """One plain sentence for a feed row (a ``corrections`` row): what a
    person's decisions showed, never its signature."""
    sig = str(row.get("signature") or "")
    family, _, rest = sig.partition(":")
    if family == "gate":
        parts = rest.split(":")
        if len(parts) >= 2 and parts[0] == "tool":
            return f"{_tool_words(':'.join(parts[1:-1]) or parts[1]).capitalize()} let run as proposed"
        if len(parts) >= 2 and parts[0] in _GATE_SENTENCE:
            k = _words(parts[1])
            return _GATE_SENTENCE[parts[0]].format(k=k, K=k.capitalize())
    if family == "arg":
        tool_arg = rest.split("=", 1)[0]
        tool, _, arg = tool_arg.rpartition(".")
        value = display_value(row.get("to_value"), 40)
        verb = "changed to" if row.get("kind") == "edit" and row.get("from_value") is not None else "set to"
        return f"{_words(arg).capitalize()} {verb} {value} for {_tool_words(tool)}"
    if family == "answer":
        key = rest.split("=", 1)[0]
        label = SETTLEABLE.get(key, {}).get("label") or titled(key.split(".", 1)[-1])
        return f"{label}: answered {display_value(row.get('to_value'), 40)}"
    if family == "edit":
        kind, _, path = rest.partition(":")
        path, _, op = path.partition(":")
        segs = [_singular(_words(s)) for s in path.replace("[]", "").split(".") if s]
        what = " ".join(segs[-2:]) or "a detail"
        verb = {"added": "Added", "removed": "Removed"}.get(op, "Changed")
        return f"{verb} {what} in {_PROPOSAL_WORDS.get(kind, _words(kind) + 's')}"
    return "A correction you made"


def scope_text(scope_kind: str, scope_ref: str) -> str:
    if scope_kind == "org":
        return "whole organisation"
    return f"{scope_kind} {scope_ref}"


def display_value(value: Any, limit: int = 80) -> str:
    """Short human text for a value (titles, prompt lines)."""
    if isinstance(value, dict) and value.get("suggested") is True:
        return "suggested"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"
