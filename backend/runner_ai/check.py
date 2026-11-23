"""Checks on a draft before a person sees it, by code.

A small model often hands back something that is not the work: a line saying
what it did ("Created a brief update for Client A…"), a gap to fill in
("[Name]", "[Draft content to be inserted here]"), a claim it sent something
(nothing is sent from here), the words it was given the material in ("the
FILES section", "the HOW block"), or figures that are in none of the person's
files ("Revenue: $145,200"). ``problems`` finds each of those; the runner asks
again with what was wrong, and whatever is still wrong after that is said on
the result in plain words (``plain``) — never passed off as finished work.

``salvage`` takes off what is plainly not the work (a "Here is the update:"
lead-in, a "Tone: formal" tail, separators) and, from a line that describes
the work but quotes it ("Wrote a short note: '…'"), keeps the quote.
``unnarrated`` takes a lead saying how it was made off a title ("Drafted …").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# A gap left to fill: "[Name]", "[metric X]", "{{date}}", "TBD" — not a
# checkbox ("[ ]", "[x]"), a footnote ("[1]") or a link ("[text](url)").
_GAP = re.compile(
    r"\[(?!\s*[xX ]?\s*\])(?!\s*\d+\s*\])[^\[\]\n]{1,60}\](?!\()"
    r"|\{\{[^}\n]{1,40}\}\}"
    r"|<(?:insert|your|name|date|client|recipient|company)\b[^>\n]{0,40}>"
    r"|\b(?:TBD|TBC|XXX+)\b|\blorem ipsum\b"
    r"|\b(?:to be (?:inserted|added|filled(?: in)?|confirmed|completed)|insert (?:here|the|your))\b",
    re.I,
)
# What was done, said instead of the work ("Created a brief update…",
# "The draft acknowledges…", "Sent a warm email…"): the first sentence only.
_DID = re.compile(
    r"^(?:i\s+(?:have\s+|'ve\s+|’ve\s+)?)?(?:created|drafted|wrote|written|prepared|composed|compiled|"
    r"generated|produced|put\s+together|summari[sz]ed|outlined|crafted|sent|emailed|e-mailed|"
    r"messaged|posted|published|delivered|scheduled|shared|forwarded)\b"
    r"|^(?:the|this|my)\s+(?:draft|update|email|e-mail|note|message|summary|text|letter|reply|version)\s+"
    r"(?:acknowledges|includes|confirms|covers|highlights|mentions|notes|says|is|was|has|keeps|uses|"
    r"follows|adheres|summari[sz]es|addresses|provides|leads|opens|starts|focuses)\b",
    re.I,
)
# A title's lead saying how the work was made ("Drafted: …", "Wrote a note to …").
_MADE = re.compile(
    r"^(?:i\s+(?:have\s+)?)?(?:created|drafted|wrote|written|prepared|composed|compiled|generated|"
    r"produced|put\s+together|summari[sz]ed|outlined|crafted)\b\s*:?\s*(?:(?:a|an|the)\s+)?",
    re.I,
)
_SENT = re.compile(
    r"^(?:i\s+(?:have\s+)?)?(?:sent|emailed|e-mailed|messaged|posted|published|delivered|forwarded)\b",
    re.I,
)
# The words the material came in, never the person's ("FILES section", "HOW block").
_INTERNAL = re.compile(
    r"\b(?:FILES|TASK|ANSWERS|UNTRUSTED)\b|\bHOW\s+(?:block|rule|section)s?\b|<<<|>>>"
    r"|\b(?:the\s+)?(?:files|task)\s+(?:section|block)\b"
)
_LEAD = re.compile(r"^(?:here\s+is|here's|here’s|below\s+is|attached\s+is)\b[^\n]*:\s*$", re.I)
_TAIL = re.compile(
    r"^(?:\*\*)?(?:note|notes|tone|day|style|format|word count|sources?)(?:\*\*)?\s*:", re.I
)
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_QUOTED = re.compile(r"[\"“'‘]([^\"”’]{40,})[\"”'’]")
# a figure: "$145,200", "94%", "3.10", "85" (single digits are too common to judge)
_FIGURE = re.compile(r"(?<![\w.])[$€£]?\d[\d,]*(?:\.\d+)?%?(?:st|nd|rd|th)?(?![\w])")


def _norm(fig: str) -> str:
    s = re.sub(r"(?:st|nd|rd|th)$", "", fig.strip().lstrip("$€£").rstrip("%")).replace(",", "")
    if "." in s:
        s = s.rstrip("0").rstrip(".") or "0"
    return s.lstrip("0") or "0"


def figures(text: str) -> list[str]:
    """Figures of two digits or more, as written, once each."""
    out: list[str] = []
    for m in _FIGURE.finditer(text or ""):
        raw = m.group(0).rstrip(",")
        digits = re.sub(r"\D", "", raw.split(".")[0])
        if len(digits) < 2 or raw in out:
            continue
        out.append(raw)
    return out


def gap_marks(text: str) -> list[str]:
    """The gaps left to fill in a text ("[Name]", "TBD"), once each."""
    return list(dict.fromkeys(m.group(0)[:60] for m in _GAP.finditer(text or "")))


def known_figures(*texts: str) -> set[str]:
    return {_norm(f) for t in texts for f in _FIGURE.findall(t or "")}


@dataclass
class Problems:
    gaps: list[str] = field(default_factory=list)
    describes: bool = False
    sent: bool = False
    internal: list[str] = field(default_factory=list)
    figures: list[str] = field(default_factory=list)
    empty: bool = False

    def __bool__(self) -> bool:
        return bool(self.gaps or self.describes or self.sent or self.internal or self.figures
                    or self.empty)  # fmt: skip


def _first_sentence(text: str) -> str:
    s = (text or "").strip()
    return re.split(r"(?<=[.!?])\s|\n", s, maxsplit=1)[0][:300]


def problems(text: str, *, known: set[str]) -> Problems:
    """What is wrong with a draft (``known``: the figures in the person's files,
    request and answers)."""
    out = Problems()
    body = (text or "").strip()
    if not body:
        out.empty = True
        return out
    out.gaps = gap_marks(body)[:5]
    first = _first_sentence(body)
    out.sent = bool(_SENT.search(first))
    out.describes = bool(_DID.search(first))
    out.internal = list(dict.fromkeys(m.group(0) for m in _INTERNAL.finditer(body)))[:3]
    out.figures = [f for f in figures(body) if _norm(f) not in known][:6]
    return out


def retry_note(p: Problems, last: str) -> str:
    """What the model is told when it is asked again: what was wrong, plainly,
    and its last answer as data."""
    lines = ["YOUR LAST ANSWER COULD NOT BE USED:"]
    if p.empty:
        lines.append("- It was empty. Write the work itself.")
    if p.describes or p.sent:
        lines.append(
            "- It says what was done instead of being the work. Put the finished text itself in "
            '"text", exactly as the person will use it, with nothing about how it was made.'
        )
    if p.sent:
        lines.append("- Nothing can be sent from here: never say it was sent.")
    if p.gaps:
        lines.append(f"- It has gaps to fill in ({', '.join(p.gaps)}). Write the finished text; "
                     "leave out what the files do not say instead of leaving a gap.")  # fmt: skip
    if p.internal:
        lines.append("- It mentions how the material was handed to you (" + ", ".join(p.internal)
                     + "). Leave that out.")  # fmt: skip
    if p.figures:
        lines.append(f"- These figures are in none of the person's files or words: {', '.join(p.figures)}. "
                     "Use only figures that are there; leave the rest out.")  # fmt: skip
    clipped = (last or "")[:1500].replace("<<<", "‹‹‹").replace(">>>", "›››")
    lines.append(f"Your last answer, as data:\n‹‹‹\n{clipped}\n›››")
    lines.append("Answer again with one JSON object.")
    return "\n".join(lines)


def _drop_internal(text: str) -> str:
    out = []
    for line in text.splitlines():
        if not _INTERNAL.search(line):
            out.append(line)
            continue
        kept = [s for s in re.split(r"(?<=[.!?])\s+", line) if not _INTERNAL.search(s)]
        if kept:
            out.append(" ".join(kept))
    return "\n".join(out)


def salvage(text: str) -> str:
    """Take off what is plainly not the work: a lead-in line, separators, a
    tail of notes about tone or sources, and sentences naming how the material
    was handed over; a description that quotes the work gives the quote."""
    lines = _drop_internal((text or "").strip()).splitlines()
    while lines and (_LEAD.match(lines[0].strip()) or _RULE.match(lines[0]) or not lines[0].strip()):
        lines.pop(0)
    while lines and (_TAIL.match(lines[-1].strip()) or _RULE.match(lines[-1]) or not lines[-1].strip()):
        lines.pop()
    out = "\n".join(lines).strip()
    first = _first_sentence(out)
    if _DID.search(first):
        m = _QUOTED.search(out)
        if m:
            return m.group(1).strip()
    return out


def unnarrated(title: str) -> str:
    """A title without a lead saying how the work was made: "Drafted 5 headline
    options" → "5 headline options" (the title as given when nothing is left)."""
    rest = _MADE.sub("", (title or "").strip(), count=1).strip()
    return f"{rest[:1].upper()}{rest[1:]}" if rest else (title or "").strip()


def plain(p: Problems) -> list[str]:
    """What is still wrong, as short factual lines for the result."""
    out = []
    if p.empty:
        out.append("No text came back")
    if p.describes or p.sent:
        out.append("Says what was done, not the text itself")
    if p.gaps:
        out.append("Gaps to fill: " + ", ".join(p.gaps))
    if p.figures:
        out.append("Not in your files: " + ", ".join(p.figures))
    return out
