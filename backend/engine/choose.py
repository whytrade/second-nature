"""Which of a person's files a task rests on, when it names none: code first.

Pure functions over an index of files (``Entry``: name with its folder, when
it last changed, size, whether it is text, and its first line). Nothing here
reads a file or the database; ``engine.inputs`` builds the index and reads
what is chosen.

How a file is chosen, in order:

* **Words.** The task's words (title, description, instructions, the latest
  words a person sent back) against each file's name, folder and first line.
  Words shared with many files count for little; a short name joined to its
  word ("Client A" = ``ClientA/`` = ``client-a``) counts for a lot, and a file
  naming another of the same kind (``ClientB``) is left out. Words inside a
  file's opening count a little (week notes that name every client).
* **Time.** "this week", "last week", "latest", "newest", "today",
  "yesterday", a date or a week number resolve against dates and numbers in
  file names (a date said is also met by the date a numbered file's first
  line gives): of files that differ only by such a number
  (``week5-notes.md``, ``week6-notes.md``) one is taken — the one asked for,
  else the newest: the one changed last (the file's own modified time, as a
  person sorts a folder), then the higher number. "this week" is that newest
  one. Files without a date or number in their name are not filtered by time.
* **Reference files.** A small text file without a date or number in its
  name (a clients list, a style note) is taken when it shares a word with the
  task — many tasks need one.
* **No material asked.** A task whose words ask for no material (no notes,
  update, list, time words) takes only a file it calls by name ("send the
  budget" → ``budget.csv``), never one that merely mentions someone it names;
  with none, its result says nothing about files.

``Picked.confident`` is False when nothing discriminating matched (the
caller may then ask a model to pick from the index). ``about_files`` tells a
send-back about WHICH files were used ("wrong week") from one about the
writing.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

MAX_PICK = 6  # files taken for one run (the reading caps still apply)
REF_BYTES = 16_000  # a reference file is at most this big
SHARE = 0.75  # material scoring this share of the best match is taken too
BODY = 0.3  # a word inside a file weighs this much of one in its name
TEXT_CHARS = 4_000  # the opening of a file read for the words inside it
NOTHING_FIT = "No file fit this; none was used"

_MONTHS = (
    "january february march april may june july august september october november december"
).split()
_MONTH_RX = (
    r"(jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|aug|august|"
    r"sep|sept|september|oct|october|nov|november|dec|december)"
)
_YMD = re.compile(r"(?<!\d)(\d{4})[-_./]?(\d{2})[-_./]?(\d{2})(?!\d)")
_MD = re.compile(rf"(?<![a-z]){_MONTH_RX}[\s\-_.]*(\d{{1,2}})(?:st|nd|rd|th)?(?![\d:])", re.I)
_DM = re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?[\s\-_.]*{_MONTH_RX}(?![a-z])", re.I)
_WEEK = re.compile(r"(?<![a-z])(?:week|wk|w)[\s\-_#.]*(\d{1,2})(?!\d)", re.I)
_POSS = re.compile(r"['’]s\b", re.I)
_SPLIT = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_TOK = re.compile(r"[a-z]+|\d+")

_TIME_PHRASES = re.compile(
    r"\b(?:this|last|next|previous|current)\s+(?:week|month)\b|\btoday\b|\byesterday\b"
    r"|\b(?:latest|newest|most\s+recent|up\s+to\s+date)\b",
    re.I,
)
_ALL = re.compile(r"\b(?:all|every|each|history|so\s+far)\b", re.I)
_MATERIAL = re.compile(
    r"\b(?:notes?|updates?|reports?|summar\w*|recaps?|files?|lists?|sheets?|data|numbers|figures|"
    r"minutes|logs?|records?|exports?|docs?|documents?|briefs?|based\s+on|from\s+(?:the|my|our))\b",
    re.I,
)
# words that say nothing about which file: articles, verbs of doing, time words
_STOP = frozenset(
    "a an the and or but if then so to of in on for with at by from as is are was were be been it its "
    "this that these those i me my we our you your he she they them his her their can could would "
    "should will shall may might must do does did done have has had not no yes all any some more most "
    "other into out up down over under about after before again than too very just also there here "
    "what which who whom when where why how am pm re per via etc please thanks "
    "write wrote draft make made create prepare send get put give use using based new one ones "
    "task tasks work job first last next previous current latest newest recent today yesterday "
    "week weeks weekly day days daily month months monthly year years wk md txt csv tsv markdown "
    "wrong old right same different again instead short shorter long longer".split()
)


# words for any material: shared alone, they do not make a choice sure
_GENERIC = frozenset(
    "note update report file list summary summarise summarize data doc document minute log record "
    "sheet export brief recap draft text page plan".split()
)


def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _tokens(text: str) -> list[str]:
    return _TOK.findall(_SPLIT.sub(" ", _POSS.sub("", str(text or ""))).lower())


def keys_of(text: str) -> tuple[set[str], set[tuple[str, str]]]:
    """(keys, joined): content words (stemmed, 3+ letters, not stop words)
    plus a short name joined to the word before it ("client a" → ``clienta``),
    and those joins as ``(word, name)`` pairs."""
    toks = _tokens(text)
    keys: set[str] = set()
    joined: set[tuple[str, str]] = set()
    for i, t in enumerate(toks):
        if t.isalpha() and len(t) >= 3 and t not in _STOP:
            keys.add(_stem(t))
        if i + 1 < len(toks):
            a, b = t, toks[i + 1]
            if a.isalpha() and len(a) >= 3 and a not in _STOP and len(b) <= 2 and b != "s":
                pair = (_stem(a), b)
            elif a.isalpha() and len(a) <= 2 and a not in _STOP and b.isdigit() and len(b) <= 2:
                pair = (a, b)  # "q3", "v2"
            else:
                continue
            joined.add(pair)
            keys.add(pair[0] + pair[1])
    return keys, joined


def _year_for(month: int, day: int, today: date) -> date | None:
    for y in (today.year, today.year - 1):
        try:
            d = date(y, month, day)
        except ValueError:
            return None
        if d <= today + timedelta(days=31):
            return d
    return None


def date_in(text: str, today: date) -> date | None:
    """The first date in a name or a phrase: ``2026-11-24``, ``20261124``,
    "Nov 20", "20 November" (no year: the nearest one not far ahead)."""
    s = str(text or "")
    m = _YMD.search(s)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if 1990 <= d.year <= 2100:
                return d
        except ValueError:
            pass
    for rx, mi, di in ((_MD, 1, 2), (_DM, 2, 1)):
        m = rx.search(s)
        if m:
            month = _MONTHS.index(next(x for x in _MONTHS if x.startswith(m.group(mi).lower()[:3])))
            y = re.search(r"(?<!\d)(\d{4})(?!\d)", s[m.end() : m.end() + 6])
            if y:
                try:
                    return date(int(y.group(1)), month + 1, int(m.group(di)))
                except ValueError:
                    return None
            return _year_for(month + 1, int(m.group(di)), today)
    return None


def week_in(text: str) -> int | None:
    m = _WEEK.search(str(text or ""))
    return int(m.group(1)) if m else None


# --- the index ---------------------------------------------------------------------


@dataclass
class Entry:
    """One file a task could use, as the index shows it."""

    id: str
    name: str  # as the person knows it: relative path, else the title
    changed: datetime | None = None
    bytes: int = 0
    readable: bool = True
    head: str = ""  # the first line (untrusted text)
    # the opening of a text file (untrusted; never shown to a model): who and
    # what it is about when its name does not say ("Client A: …" inside week notes)
    text: str = ""

    @property
    def base(self) -> str:
        return PurePosixPath(self.name).name or self.name

    @property
    def folder(self) -> str:
        parent = str(PurePosixPath(self.name).parent)
        return "" if parent == "." else parent


@dataclass
class _F:
    e: Entry
    name_keys: set[str]
    head_keys: set[str]
    pairs: set[tuple[str, str]]
    week: int | None
    day: date | None
    num: int | None
    pattern: str
    body_keys: set[str] = field(default_factory=set)
    head_day: date | None = None  # a date its first line gives: only to answer a date said

    @property
    def dated(self) -> bool:
        return self.week is not None or self.day is not None or self.num is not None

    @property
    def reference(self) -> bool:
        return not self.dated and self.e.readable and 0 < self.e.bytes <= REF_BYTES

    def order(self) -> tuple:
        # newest = last changed, as a person sorts a folder by date modified; files
        # that changed together (one drop) are told apart by the number in their name
        return (
            self.e.changed.timestamp() if self.e.changed else 0.0,
            self.week if self.week is not None else -1,
            self.day or date.min,
            self.num if self.num is not None else -1,
        )


def _features(e: Entry, today: date) -> _F:
    stem = PurePosixPath(e.base).stem
    name_keys, pairs = keys_of(f"{e.folder} {stem}")
    head_keys, _ = keys_of(e.head)
    body_keys, _ = keys_of(e.text)
    day = date_in(stem, today)
    week = week_in(stem)
    nums = re.findall(r"\d+", _YMD.sub(" ", stem)) if day is None else []
    num = int(nums[-1]) if nums and week is None else None
    # "week-07-notes.txt" whose first line says "week of 16 Nov 2026": that date,
    # kept only to answer a person who names it
    head_day = date_in(e.head, today) if day is None and (week is not None or num is not None) else None
    pattern = re.sub(_MONTH_RX, "#", re.sub(r"\d+", "#", e.base.lower()))
    return _F(e, name_keys, head_keys, pairs, week, day, num, f"{e.folder.lower()}|{pattern}",
              body_keys - name_keys - head_keys, head_day)  # fmt: skip


def labels(entries: list[Entry]) -> dict[str, str]:
    """How each file is named on a result: its file name, or its folder and
    name when another file here has the same name."""
    count = Counter(e.base.lower() for e in entries)
    return {e.id: (e.name if count[e.base.lower()] > 1 else e.base) for e in entries}


# --- what the task asks for ------------------------------------------------------------


@dataclass
class Ask:
    text: str  # the words, as said (for a model)
    keys: set[str]
    pairs: set[tuple[str, str]]
    when: tuple | None = None  # ("day", d) | ("week", n) | ("this_week",) | ("last_week",) | ("latest",)
    every: bool = False
    material: bool = False  # the words point at material (notes, an update, this week…)


def when_of(text: str, today: date) -> tuple | None:
    s = str(text or "").lower()
    d = date_in(s, today)
    if d is not None:
        return ("day", d)
    n = week_in(re.sub(r"\b(?:this|last|next|previous|current)\s+week\b", " ", s))
    if n is not None:
        return ("week", n)
    if re.search(r"\btoday\b", s):
        return ("day", today)
    if re.search(r"\byesterday\b", s):
        return ("day", today - timedelta(days=1))
    if re.search(r"\b(?:this|current)\s+week\b", s):
        return ("this_week",)
    if re.search(r"\b(?:last|previous)\s+week\b", s):
        return ("last_week",)
    if re.search(r"\b(?:latest|newest|most\s+recent|up\s+to\s+date)\b", s):
        return ("latest",)
    return None


def ask_of(words: str, feedback: str = "", *, today: date) -> Ask:
    """What the task's words (and the latest words sent back, which win on
    time) ask of the files."""
    when = when_of(feedback, today) or when_of(words, today)
    text = " ".join(x for x in (words, feedback) if x)
    plain = _WEEK.sub(" ", _TIME_PHRASES.sub(" ", text))
    keys, pairs = keys_of(plain)
    return Ask(
        text=text,
        keys=keys,
        pairs=pairs,
        when=when,
        every=bool(_ALL.search(text)),
        material=bool(when or _MATERIAL.search(text)),
    )


# --- choosing ----------------------------------------------------------------------------


@dataclass
class Picked:
    ids: list[str] = field(default_factory=list)
    confident: bool = False
    missed: str = ""  # said plainly when time ruled out what matched


def _conflicts(f: _F, ask: Ask) -> bool:
    """The file names another of the same kind than the task (``ClientB`` for
    "Client A"), or another week or date than the one asked for."""
    for word, name in f.pairs:
        if (word, name) not in ask.pairs and any(w == word for w, _ in ask.pairs):
            return True
    if ask.when and ask.when[0] == "week" and f.week is not None and f.week != ask.when[1]:
        return True
    return bool(ask.when and ask.when[0] == "day" and f.day is not None and f.day != ask.when[1])


def _resolve(group: list[_F], ask: Ask, today: date) -> tuple[list[_F], str]:
    """Files that differ only by a date or number in their name: the one the
    task's time words ask for (``[]`` and why, when none is)."""
    group = sorted(group, key=lambda f: f.order(), reverse=True)
    newest = group[0]
    when = ask.when[0] if ask.when else None
    if when == "week":
        hit = [f for f in group if f.week == ask.when[1]] or [
            f for f in group if f.week is None and f.num == ask.when[1]
        ]
        return (hit[:1], "") if hit else ([], f"No file for week {ask.when[1]}")
    if when == "day":
        d = ask.when[1]
        hit = [f for f in group if f.day == d] or [
            f for f in group if f.day is None and f.head_day == d
        ] or [f for f in group if f.day is None and f.e.changed and f.e.changed.date() == d]
        return (hit[:1], "") if hit else ([], f"No file dated {d.strftime('%b')} {d.day}")
    dated = [f for f in group if f.day is not None]
    if when == "this_week":
        # "this week's update" means the newest notes there are: a person writes
        # it from what came in last, whatever day those notes carry
        hit = [f for f in group if f.day is None or f.day <= today + timedelta(days=1)]
        return (hit or group)[:1], ""
    if when == "last_week":
        if dated:
            hit = [f for f in dated if today - timedelta(days=13) <= f.day <= today - timedelta(days=7)]
            return (hit[:1], "") if hit else ([], "No file dated last week")
        return (group[1:2], "") if len(group) > 1 else ([], "No file from last week")
    if ask.every:
        return group, ""
    return [newest], ""


def pick(entries: list[Entry], ask: Ask, *, today: date, exclude: set[str] = frozenset()) -> Picked:
    """Code's choice from the index (see the module docstring)."""
    feats = [_features(e, today) for e in entries if e.id not in exclude]
    if not feats or not (ask.keys or ask.when):
        return Picked()
    n = len(feats)
    df = Counter(k for f in feats for k in f.name_keys | f.head_keys | f.body_keys)

    def weight(k: str) -> float:
        return math.log((n + 1) / df[k]) + 0.1

    scored: list[tuple[float, _F]] = []
    for f in feats:
        if _conflicts(f, ask):
            continue
        s = sum(weight(k) for k in ask.keys & f.name_keys)
        s += 0.5 * sum(weight(k) for k in (ask.keys & f.head_keys) - f.name_keys)
        # words inside the file (week notes naming each client) count for little
        s += BODY * sum(weight(k) for k in ask.keys & f.body_keys)
        if ask.when and ask.when[0] == "week" and f.week == ask.when[1]:
            s += 1.0
        if ask.when and ask.when[0] == "day" and ask.when[1] in (f.day, f.head_day):
            s += 1.0
        if s > 0:
            scored.append((s, f))
    if not ask.material:
        # a task that asks for no material (no notes, update, list or time) rests only on
        # a file it calls by name ("send the budget" → budget.csv); a note that merely
        # mentions someone it names is not something the person gave it
        scored = [(s, f) for s, f in scored if (ask.keys & f.name_keys) - _GENERIC]
    material = [(s, f) for s, f in scored if not f.reference]
    refs = [f for s, f in sorted(scored, key=lambda x: -x[0]) if f.reference]
    taken: list[_F] = []
    missed = ""
    strong = False
    if material:
        best = max(s for s, _ in material)
        top = [(s, f) for s, f in material if s >= SHARE * best]
        if any(f.e.readable for _, f in top):
            top = [(s, f) for s, f in top if f.e.readable]
        # sure: a file's name shares a word with the task that is not a word for any
        # material ("notes", "update"), or the task's time words chose among dated files
        strong = any(k not in _GENERIC for _, f in top for k in ask.keys & f.name_keys) or (
            ask.when is not None and any(f.dated for _, f in top)
        ) or (
            # a dated series whose files speak of what the task names: its newest
            any(f.dated for _, f in top)
            and any(k not in _GENERIC for _, f in top for k in ask.keys & (f.head_keys | f.body_keys))
        )
        groups: dict[str, list[_F]] = {}
        loose: list[_F] = []
        for _, f in sorted(top, key=lambda x: (-x[0], x[1].e.name)):
            (groups.setdefault(f.pattern, []) if f.dated else loose).append(f)
        for g in groups.values():
            got, why = _resolve(g, ask, today)
            taken += got
            missed = missed or why
        if ask.when and ask.when[0] in ("this_week", "latest"):
            # two series of the same notes ("2026-11-24-notes", "notes-nov-17"):
            # the newest week of them, not one of each
            days = [f.day for f in taken if f.day is not None]
            if days:
                top_day = max(days)
                taken = [f for f in taken if f.day is None or f.day > top_day - timedelta(days=7)]
        taken += loose
    taken += [f for f in refs if f not in taken]
    ids = list(dict.fromkeys(f.e.id for f in taken))[:MAX_PICK]
    has_material = any(not f.reference for f in taken)
    return Picked(ids=ids, confident=bool(ids) and strong and has_material,
                  missed="" if has_material else missed)  # fmt: skip


# --- what a send-back is about ----------------------------------------------------------

_NOUN = r"(?:weeks?|months?|notes?|files?|docs?|documents?|sheets?|spreadsheets?|data|versions?|sources?|csv|exports?|lists?)"
_WRONG = re.compile(
    rf"\b(?:wrong|old|older|outdated|stale|not\s+the\s+right|not\s+the\s+latest)\b(?:\W+\w+){{0,2}}?\W+{_NOUN}\b"
    r"|\bwrong\s+one\b|\b(?:the\s+)?other\s+(?:week|notes?|files?|one)\b"
    r"|\b(?:that|this|it|these|those)(?:'s|’s|\s+is|\s+was|\s+are|\s+were)\s+(?:from\s+)?"
    r"(?:last|next|the\s+previous|an?\s+old|the\s+old|the\s+wrong)\s+(?:week|month|version|notes?|files?)\b",
    re.I,
)
_STEER = re.compile(
    r"\b(?:use|from|read|take|with)\s+(?:the\s+|my\s+|our\s+)?"
    r"(?:(?:this|last|next|previous)\s+week|week\s*\d+|latest|newest|today|yesterday"
    r"|[\w.-]+\.(?:md|txt|csv|tsv|markdown|log))",
    re.I,
)


def _had_choice(payload: Any) -> bool:
    return isinstance(payload, dict) and ("files" in payload or "used" in payload)


def about_files(note: Any, payload: Any) -> bool:
    """A send-back about WHICH of the person's files were used ("wrong week",
    "use week5-notes.md"), not about the writing. Only for a result whose run
    recorded which files it used (``payload.files`` / ``payload.used``)."""
    if not isinstance(note, str) or not note.strip() or not _had_choice(payload):
        return False
    if _WRONG.search(note) or _STEER.search(note):
        return True
    low = note.lower()
    names = [str(f.get("name") or "") for f in payload.get("files") or [] if isinstance(f, dict)]
    return any(
        len(b) >= 3 and re.search(rf"(?<![\w-]){re.escape(b)}(?![\w-])", low)
        for b in (PurePosixPath(x).name.lower() for x in names if x)
    )


# words that say nothing beyond which files ("still", "the most recent notes")
_ONLY_FILES = _STOP | _GENERIC | frozenset(
    "still notes files sheets docs documents data versions sources these those that's thats "
    "what which isn't wasn't one ones week's weeks' file's".split()
) | frozenset(m[:3] for m in _MONTHS) | frozenset(_MONTHS)


def about_files_only(note: Any, payload: Any) -> bool:
    """A send-back about the files and about nothing else ("Wrong week. Use the
    latest notes."). One that also asks for other writing ("I can't see the
    update itself. Write it out, from this week's notes.") is about the work
    too: it teaches how the job is done."""
    if not about_files(note, payload):
        return False
    rest = _STEER.sub(" ", _WRONG.sub(" ", note))
    names = [str(f.get("name") or "") for f in payload.get("files") or [] if isinstance(f, dict)]
    for b in (PurePosixPath(x).name.lower() for x in names if x):
        rest = re.sub(rf"(?<![\w-]){re.escape(b)}(?![\w-])", " ", rest, flags=re.I)
    words = [w for w in re.findall(r"[a-z]+", rest.lower()) if len(w) >= 3 and w not in _ONLY_FILES]
    return len(words) < 2


def wrong_files(note: Any, payload: Any) -> list[str]:
    """The files a send-back says were the wrong ones, for the next choice to
    leave out ([] when the words do not say so): of the files the run read,
    those with a date or a number in their name ("wrong week" is about the
    week's notes, not the clients list), else all of them."""
    if not isinstance(note, str) or not _had_choice(payload) or not _WRONG.search(note):
        return []
    read = [f for f in payload.get("files") or []
            if isinstance(f, dict) and f.get("read") and f.get("artifact_id")]  # fmt: skip
    dated = [f for f in read if re.search(r"\d", PurePosixPath(str(f.get("name") or "")).stem)]
    return [str(f["artifact_id"]) for f in dated or read]
