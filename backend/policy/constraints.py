"""Measurable constraints in plain sentences, read deterministically.

"Research needs at least two sources" → ``sources >= 2``; "Never accept a cut
longer than 60 seconds" → ``duration_s <= 60``; "Transcode to 720p" →
``height == 720``; "crf at most 26" → ``crf <= 26``.

Used by CODE to check a written ``require`` rule against the reviewer's
evidence (``backend/engine/delegate.py``): a rule whose subject matter is
present but whose constraint cannot be read, or whose value the evidence does
not carry, cannot be shown to hold — the reviewer then escalates. This is a
small lexical grammar, not understanding: anything it cannot read is treated
as "cannot show compliance", which only ever makes the system ask more.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "twenty": 20,
}  # fmt: skip

# evidence key → words that name it
KEYS: dict[str, tuple[str, ...]] = {
    "height": ("height", "tall", "high", "lines", "resolution"),
    "width": ("width", "wide"),
    "duration_s": ("duration", "seconds", "second", "secs", "sec", "minutes", "minute",
                   "long", "longer", "shorter", "length", "runtime"),
    "bytes": ("size", "mb", "kb", "gb", "bytes", "megabytes"),
    "crf": ("crf", "quality"),
    "sources": ("sources", "source", "references", "reference", "citations", "citation", "links"),
    "format": ("format", "container"),
}  # fmt: skip
FORMATS = ("mp4", "webm")
_UNIT = {"minutes": 60, "minute": 60, "mb": 1_000_000, "megabytes": 1_000_000, "kb": 1_000,
         "gb": 1_000_000_000}  # fmt: skip
NEGATIONS = ("never", "no", "not", "don't", "dont", "do not", "nothing", "without")


@dataclass(frozen=True)
class Constraint:
    key: str
    op: str  # == | <= | >= | < | >
    value: Any

    def holds(self, got: Any) -> bool:
        if self.op == "==":
            if isinstance(self.value, str) or isinstance(got, str):
                return str(got).lower() == str(self.value).lower()
            return float(got) == float(self.value)
        g, v = float(got), float(self.value)
        return {"<=": g <= v, ">=": g >= v, "<": g < v, ">": g > v}[self.op]

    def text(self) -> str:
        words = {"==": "=", "<=": "at most", ">=": "at least", "<": "under", ">": "over"}
        return f"{self.key} {words[self.op]} {self.value}"


def _norm(text: str) -> str:
    t = " " + re.sub(r"[^a-z0-9'.]+", " ", text.lower()) + " "
    for w, n in NUMBER_WORDS.items():
        t = re.sub(rf"\b{w}\b", str(n), t)
    return re.sub(r"\s+", " ", t)


def _key_of(word: str) -> str | None:
    for key, words in KEYS.items():
        if word in words:
            return key
    return None


def _scaled(value: float, unit: str | None) -> float:
    return value * _UNIT.get(unit or "", 1)


def _num(s: str) -> float | int:
    f = float(s)
    return int(f) if f.is_integer() else f


_W = r"([a-z']+)"
_N = r"(\d+(?:\.\d+)?)"


def parse(text: str) -> list[Constraint]:
    """Every constraint the sentence states, deduplicated by key (first wins)."""
    t = _norm(text)
    negated = any(f" {n} " in t for n in NEGATIONS)
    found: list[Constraint] = []

    def add(key: str | None, op: str, value: Any) -> None:
        if key and all(c.key != key for c in found):
            found.append(Constraint(key, op, value))

    # "at least 2 sources", "at most 26 crf", "no more than 60 seconds"
    for m in re.finditer(rf"\b(at least|no fewer than|minimum of|at most|no more than|up to"
                         rf"|maximum of) {_N} {_W}", t):  # fmt: skip
        op = ">=" if m.group(1) in ("at least", "no fewer than", "minimum of") else "<="
        add(_key_of(m.group(3)), op, _num(_scaled(float(m.group(2)), m.group(3))))
    # "crf at most 26", "height must be 720", "height of 720", "sources: at least 2"
    for m in re.finditer(rf"\b{_W} (?:must be |should be |needs to be |has to be |is |of |at |= )?"
                         rf"(at least |at most |no more than |under |over |below |above )?{_N}"
                         rf"(?: {_W})?", t):  # fmt: skip
        key = _key_of(m.group(1))
        if key is None:
            continue
        mod = (m.group(2) or "").strip()
        op = {"at least": ">=", "at most": "<=", "no more than": "<=", "under": "<",
              "below": "<", "over": ">", "above": ">"}.get(mod, "==")  # fmt: skip
        add(key, op, _num(_scaled(float(m.group(3)), m.group(4))))
    # "longer than 60 seconds" (never → at most), "shorter than 10 seconds"
    for m in re.finditer(rf"\b(longer|more|bigger|larger|shorter|less|fewer|smaller) than {_N}"
                         rf"(?: {_W})?", t):  # fmt: skip
        unit = m.group(3)
        key = _key_of(unit or "") or ("duration_s" if m.group(1) in ("longer", "shorter")
                                       else None)  # fmt: skip
        bigger = m.group(1) in ("longer", "more", "bigger", "larger")
        value = _num(_scaled(float(m.group(2)), unit))
        if negated:
            add(key, "<=" if bigger else ">=", value)
        else:
            add(key, ">" if bigger else "<", value)
    # "under 5 MB", "over 30 seconds"
    for m in re.finditer(rf"\b(under|below|over|above) {_N} {_W}", t):
        op = "<" if m.group(1) in ("under", "below") else ">"
        add(_key_of(m.group(3)), op, _num(_scaled(float(m.group(2)), m.group(3))))
    # "720p" → height
    for m in re.finditer(r"\b(\d{3,4})p\b", t):
        add("height", "==", int(m.group(1)))
    # "in webm", "as mp4"
    for m in re.finditer(r"\b(?:in|as|to|format) (mp4|webm)\b", t):
        add("format", "==", m.group(1))
    return found


def check(constraints: list[Constraint], values: dict[str, Any]) -> list[tuple[Constraint, bool | None]]:
    """(constraint, holds) per constraint; None when ``values`` lacks the key."""
    out: list[tuple[Constraint, bool | None]] = []
    for c in constraints:
        got = values.get(c.key)
        if got is None:
            out.append((c, None))
            continue
        try:
            out.append((c, c.holds(got)))
        except (TypeError, ValueError):
            out.append((c, None))
    return out


_STOP = frozenset(
    "a an the is it this that to of and or for in on be with must should never always any "
    "every each all no not at least most than more less only need needs keep do does accept "
    "reject review reviews result results task tasks one two three".split()
)


def content_words(text: str) -> set[str]:
    words = set(re.findall(r"[a-z]+", text.lower()))
    out = set()
    for w in words - _STOP:
        out.add(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return out


def subject_present(rule_text: str, item_text: str) -> bool:
    """Does the item talk about what the rule talks about? Shared content
    words (singular-folded), ignoring the words every rule uses."""
    return bool(content_words(rule_text) & content_words(item_text))
