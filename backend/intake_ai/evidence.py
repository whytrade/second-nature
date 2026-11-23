"""Evidence: plain, checkable facts about a person's own material, made by code.

``build`` turns a drop (uploaded files or a linked server folder) into
``[{id, file, detail, peek}]``:

* ``detail`` is a fact anyone can check by opening the file ("Paid is empty on
  37 of 214 rows, Amount $18,420", "9 lines say “call back”", "46 PDFs,
  Q-1142 to Q-1187").
* ``peek`` is the few real rows or lines behind it, for display: ``{columns,
  rows}`` or ``{lines}``.

What is read: any file that is text, decided by its content (no NUL bytes,
UTF-8 or nearly no control characters), never by a short list of names;
formats that are never text (pictures, video, archives, office files, PDFs)
are counted by name only. csv/tsv are read as tables, prose (txt, md, rst…) as
lines, and source code and config for what a person who builds software
needs: what the project is (its readme and project files), its main parts
(top folders by language), what changed last (by each file's modified time),
open TODO/FIXME lines with their file and line, and whether tests and CI are
there. Everything is general — counts, empty cells and their sums, date
ranges, repeated phrases, open checklist items, numbered names, and items in
one file missing from another — and nothing is keyed to a kind of business.

Newer material wins, the way a person would see it: by each file's modified
time (``modified``, as the person's own computer has it — never the upload
time), else the date written at its top or in its name, else the number in
its name. No date is written into a fact for that:

* files that differ only by a number or date in their name are one series
  (week-01-notes.txt … week-06-notes.txt): the newest says "newest of 6",
  every older one names the newest and sinks below the rest (and is shown to
  the model without its lines);
* a line label repeated across a series ("Client B: …") gets one fact for its
  latest line: a newer word on the same thing supersedes the older.

Items carry what checks need, never shown: ``date`` (ISO: the date the file
was written for, else modified), ``series`` and ``newest``. Whether a date in
a model's words is already past is checked against today (``check.py``).

``from_history`` does the same for a summary of earlier assistant use
(``history.summarise``): how many requests, over what dates, and the topics
that came back. ``words_item`` is the person's own words, citable as
``words``.

Everything here is untrusted text from the person's material. It is data:
fenced in prompts, escaped on screen, never followed. No model is called here.
"""

from __future__ import annotations

import csv
import io
import json
import re
import tomllib
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from . import ignore, relevant
from . import profile as profile_mod

TABLE_EXTS = frozenset({"csv", "tsv"})
LINE_EXTS = frozenset({"txt", "md", "markdown", "log", "rst", "org", "adoc", "tex"})  # prose
MAX_READ_BYTES = 2 * 1024 * 1024  # per table file
MAX_TEXT_BYTES = 512 * 1024  # per file of any other text (more is generated, or more than needed)
MAX_READ_TOTAL = 24 * 1024 * 1024  # per drop
MAX_READ_FILES = 200
MAX_ROWS = 20_000
MAX_ITEMS = 40
MAX_FILES_SHOWN = 12
PEEK_ROWS = 3
PEEK_LINES = 3
CELL_CHARS = 40
LINE_CHARS = 160
DETAIL_CHARS = 160
WORDS_CHARS = 600

_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH_RX = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE_PATTERNS = (
    (re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"), "us"),
    (re.compile(r"\b(\d{1,2})[.-](\d{1,2})[.-](\d{4})\b"), "dmy"),
    (re.compile(rf"\b{_MONTH_RX}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I), "mdy_name"),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH_RX},?\s+(\d{{4}})\b", re.I), "dmy_name"),
)
_STOP = frozenset(
    "a an the and or but if then so to of in on for with at by from as is are was were be been "
    "it its this that these those i me my we our you your he she they them his her their can could "
    "would should will shall may might must do does did done have has had not no yes all any some "
    "more most other into out up down over under about after before again than too very just also "
    "there here what which who whom when where why how am pm re fw fwd per via etc".split()
)
_MONEY_WORDS = re.compile(
    r"\b(amount|total|price|cost|value|fee|fees|due|balance|owed|owing|sum|charge|invoice|"
    r"subtotal|net|gross|paid|payment|revenue|spend|budget|rate)\b",
    re.I,
)
_ID_WORDS = re.compile(r"(^|\b)(id|#|no|num|number|ref|zip|postcode|phone|tel|year|qty)(\b|$)", re.I)
_CURRENCY = "$€£¥"
_SERIES = re.compile(r"^(?P<pre>.*?)(?P<num>\d{2,})(?P<post>\D*)$")
_KEY = re.compile(r"\b([A-Za-z]{1,6}[-_ ]?)(\d{2,})\b")
_BOX_OPEN = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[ \]")
_BOX_DONE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[xX]\]")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")
# text that is made by a tool, not written: never worth a drop's reading budget
_MADE = frozenset(
    "package-lock.json npm-shrinkwrap.json yarn.lock pnpm-lock.yaml poetry.lock uv.lock pipfile.lock "
    "cargo.lock composer.lock gemfile.lock go.sum flake.lock".split()
)
_MADE_SUFFIXES = (".min.js", ".min.css", ".map", ".svg", ".lock")


# --- reading ---------------------------------------------------------------------


def readable(name: str) -> bool:
    """Might be text: not a format that never is. ``read_text`` decides by
    the content."""
    return ignore.likely_text(name)


def worth_reading(name: str) -> bool:
    """Might be text, and written by a person (not a lockfile, minified code,
    a source map or a drawing)."""
    low = PurePosixPath(name).name.lower()
    return readable(name) and low not in _MADE and not low.endswith(_MADE_SUFFIXES)


def cap_for(name: str) -> int:
    """Bytes read of one file: a table may be long; other text is read to a
    point."""
    return MAX_READ_BYTES if profile_mod.ext_of(name) in TABLE_EXTS else MAX_TEXT_BYTES


def looks_text(data: bytes) -> bool:
    """Text by its content: no NUL byte, and UTF-8 (a cut last character
    allowed) or nearly no control characters."""
    head = data[:8192]
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        if e.start >= len(head) - 3:
            return True  # a character cut at the edge of what was read
    ctrl = sum(1 for b in head if b < 32 and b not in (9, 10, 12, 13, 27))
    return ctrl <= len(head) // 100


def read_text(path: Path, max_bytes: int | None = None) -> str | None:
    """The text of a file, at most ``max_bytes`` of it (default: ``cap_for``);
    None for a format that is never text, content that is not text, or a
    file that cannot be opened."""
    if not readable(path.name):
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read(max_bytes if max_bytes is not None else cap_for(path.name))
    except OSError:
        return None
    if not looks_text(data):
        return None
    return data.decode("utf-8", errors="replace")


def read_first(paths: list[str], modified: dict[str, Any] | None = None) -> list[int]:
    """The order a drop's files are read in, as indexes into ``paths``, so
    the reading caps keep what tells most: a readme, project files and CI at
    the top first, then the other files at the top, then the newest, then by
    path."""
    _, rels = _strip_root(list(paths)) if paths else ("", [])

    def key(i: int) -> tuple:
        rel = rels[i]
        name = PurePosixPath(rel).name
        first = rel.count("/") <= 1 and (ignore.is_manifest(name) or bool(re.match(r"(?i)readme\b", name)))
        t = _when_modified((modified or {}).get(paths[i]))
        tier = 0 if first or _CI.search(rel) else 1 if "/" not in rel else 2
        return (tier, -t.timestamp() if t else 0.0, rel.count("/"), rel)

    return sorted(range(len(paths)), key=key)


# --- small parsers -----------------------------------------------------------------


def _clip(text: Any, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def parse_date(text: str) -> date | None:
    """The first date in ``text`` (ISO, US m/d/y, d.m.y, "Aug 14, 2025",
    "14 Aug 2025"), or None."""
    for rx, kind in _DATE_PATTERNS:
        m = rx.search(text or "")
        if not m:
            continue
        try:
            if kind == "ymd":
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            elif kind == "us":
                mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if mo > 12:  # 14/08/2025: day first
                    mo, d = d, mo
            elif kind == "dmy":
                d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            elif kind == "mdy_name":
                mo = _MONTHS.index(m.group(1).lower()[:3]) + 1
                d, y = int(m.group(2)), int(m.group(3))
            else:
                d = int(m.group(1))
                mo = _MONTHS.index(m.group(2).lower()[:3]) + 1
                y = int(m.group(3))
            if 1900 <= y <= 2100:
                return date(y, mo, d)
        except ValueError:
            continue
    return None


_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")  # fmt: skip
# "20 Nov", "20th of November 2026"; "Nov 20", "November 20, 2026": the year may be missing
_DAY_MON = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}(?![a-z])(?:,?\s+(\d{{4}})\b)?", re.I)
_MON_DAY = re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}})\b)?", re.I)
def _month(word: str) -> int:
    return _MONTHS.index(word.lower()[:3]) + 1


def _resolve(mo: int, d: int, year: int | None, hint: date) -> date | None:
    """A day and month, with the year written or (missing) the one that puts it
    nearest after ``hint``'s own season: notes dated Dec 2026 saying "5 Jan"
    mean Jan 2027."""
    try:
        if year:
            return date(year, mo, d) if 1900 <= year <= 2100 else None
        found = date(hint.year, mo, d)
        if found < hint - timedelta(days=120):
            found = date(hint.year + 1, mo, d)
        elif found > hint + timedelta(days=240):
            found = date(hint.year - 1, mo, d)
        return found
    except ValueError:
        return None


def mentions(text: str, hint: date) -> list[tuple[date, int, int]]:
    """Every date written in ``text`` as ``(date, start, end)``, in order:
    the forms ``parse_date`` reads, and a day and month without a year
    (resolved against ``hint``, the date of what it was written in)."""
    found: list[tuple[date, int, int]] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    for rx, kind in _DATE_PATTERNS:
        for m in rx.finditer(text or ""):
            got = parse_date(m.group(0)) if kind in ("ymd", "us", "dmy") else None
            if got and free(*m.span()):
                found.append((got, *m.span()))
                taken.append(m.span())
    for rx, day_first in ((_DAY_MON, True), (_MON_DAY, False)):
        for m in rx.finditer(text or ""):
            if not free(*m.span()):
                continue
            d, mo = (m.group(1), m.group(2)) if day_first else (m.group(2), m.group(1))
            got = _resolve(_month(mo), int(d), int(m.group(3)) if m.group(3) else None, hint)
            if got:
                found.append((got, *m.span()))
                taken.append(m.span())
    return sorted(found, key=lambda t: t[1])


def fmt_date(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def fmt_range(lo: date, hi: date) -> str:
    if lo == hi:
        return fmt_date(lo)
    if lo.year == hi.year:
        return f"{lo.strftime('%b')} {lo.day} to {fmt_date(hi)}"
    return f"{fmt_date(lo)} to {fmt_date(hi)}"


def parse_number(text: str) -> tuple[float, str] | None:
    """A cell as a number: ``(value, currency symbol or '')``; None otherwise."""
    s = (text or "").strip()
    if not s:
        return None
    sym = next((c for c in _CURRENCY if c in s), "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(",", "").replace(" ", "")
    for c in _CURRENCY:
        s = s.replace(c, "")
    if s.endswith("%"):
        return None
    if not re.fullmatch(r"-?\d+(\.\d+)?", s):
        return None
    v = float(s)
    return (-v if neg else v), sym


def fmt_number(v: float, sym: str = "") -> str:
    body = f"{v:,.0f}" if abs(v - round(v)) < 0.005 else f"{v:,.2f}"
    return f"{sym}{body}" if not body.startswith("-") else f"-{sym}{body[1:]}"


def _noun(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


# --- tables ------------------------------------------------------------------------


def _rows(text: str, ext: str) -> tuple[list[str], list[list[str]]] | None:
    first = text.split("\n", 1)[0]
    delim = "\t" if ext == "tsv" or ("\t" in first and "," not in first) else ","
    if delim == "," and ";" in first and "," not in first:
        delim = ";"
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows: list[list[str]] = []
    try:
        for r in reader:
            if any(c.strip() for c in r):
                rows.append([c.strip() for c in r])
            if len(rows) > MAX_ROWS:
                break
    except csv.Error:
        return None
    if len(rows) < 3:
        return None
    header = rows[0]
    if len(header) < 2 or not all(h for h in header[:2]):
        return None
    width = len(header)
    body = [(r + [""] * width)[:width] for r in rows[1:]]
    return header, body


def _col_kind(values: list[str]) -> str:
    filled = [v for v in values if v]
    if len(filled) < 2:
        return "text"
    if sum(1 for v in filled if parse_date(v)) >= 0.8 * len(filled):
        return "date"
    if sum(1 for v in filled if parse_number(v)) >= 0.8 * len(filled):
        return "number"
    return "text"


def _money_col(header: list[str], kinds: list[str], cols: list[list[str]]) -> int | None:
    best = None
    for i, (h, k) in enumerate(zip(header, kinds, strict=False)):
        if k != "number" or _ID_WORDS.search(h):
            continue
        has_sym = any(parse_number(v) and parse_number(v)[1] for v in cols[i][:200])
        score = (2 if _MONEY_WORDS.search(h) else 0) + (1 if has_sym else 0)
        if score and (best is None or score > best[0]):
            best = (score, i)
    return best[1] if best else None


def _peek_rows(header: list[str], body: list[list[str]], idx: list[int], show: list[int]) -> dict:
    return {
        "columns": [_clip(header[c], CELL_CHARS) for c in show],
        "rows": [[_clip(body[i][c], CELL_CHARS) for c in show] for i in idx[:PEEK_ROWS]],
    }


def table_facts(name: str, text: str, ext: str) -> list[dict[str, Any]]:
    parsed = _rows(text, ext)
    if parsed is None:
        return []
    header, body = parsed
    n = len(body)
    cols = [[r[i] for r in body] for i in range(len(header))]
    kinds = [_col_kind(c) for c in cols]
    money = _money_col(header, kinds, cols)
    date_col = next((i for i, k in enumerate(kinds) if k == "date"), None)
    label = next((i for i, k in enumerate(kinds) if k == "text" and i != money), None)
    out: list[dict[str, Any]] = []

    # empty cells, and what the rows they sit on add up to
    empties = []
    for i, c in enumerate(cols):
        e = sum(1 for v in c if not v)
        if e < 2 or e > 0.9 * n or not header[i]:
            continue
        filled = [v for v in c if v]
        structured = kinds[i] in ("date", "number") or len(set(filled)) <= 12
        empties.append((2 if structured else 1, e, i))
    for _, e, i in sorted(empties, key=lambda t: (-t[0], -t[1]))[:2]:
        rows = [r for r in range(n) if not body[r][i]]
        detail = f"{header[i]} is empty on {e} of {n} rows"
        if money is not None and money != i:
            nums = [parse_number(body[r][money]) for r in rows]
            vals = [x for x in nums if x]
            if vals:
                sym = next((s for _, s in vals if s), "")
                detail += f", {header[money]} {fmt_number(sum(v for v, _ in vals), sym)}"
        show = [c for c in (date_col, label, money, i) if c is not None]
        show = list(dict.fromkeys(show))[:4]
        out.append({"file": name, "detail": detail, "peek": _peek_rows(header, body, rows, show),
                    "rank": 1})  # fmt: skip

    # the shape of the table: how many rows, over what dates
    detail = _noun(n, "row")
    if date_col is not None:
        ds = sorted(d for d in (parse_date(v) for v in cols[date_col]) if d)
        if ds:
            detail += f", {fmt_range(ds[0], ds[-1])}"
    detail += ": " + ", ".join(h for h in header[:6] if h)
    out.append({"file": name, "detail": _clip(detail, DETAIL_CHARS),
                "peek": _peek_rows(header, body, list(range(n)), list(range(min(len(header), 5)))),
                "rank": 5})  # fmt: skip

    # a column with a few values that repeat: say how the rows split
    for i, c in enumerate(cols):
        if kinds[i] != "text" or n < 4 or not header[i]:
            continue
        counts = Counter(v for v in c if v)
        if not 2 <= len(counts) <= 12:
            continue
        top, k = counts.most_common(1)[0]
        if k == n:
            continue
        if len(counts) <= 5:
            # the whole split, as written: "status: “visited” 3, “quoted” 2, “won” 1"
            split = ", ".join(f"“{v}” {m}" for v, m in counts.most_common())
            detail, rank = f"{header[i]}: {split} of {n} rows", 2
        elif n >= 8 and k >= 3:
            detail, rank = f"{len(counts)} different {header[i]} values; “{top}” on {k} of {n} rows", 3
        else:
            continue
        rows = [r for r in range(n) if body[r][i] == top]
        show = list(dict.fromkeys(x for x in (date_col, label, i) if x is not None))[:4]
        out.append({"file": name, "detail": _clip(detail, DETAIL_CHARS),
                    "peek": _peek_rows(header, body, rows, show), "rank": rank})  # fmt: skip
        if sum(1 for x in out if x["rank"] in (2, 3)) >= 3:
            break
    return out


# --- lines ---------------------------------------------------------------------------


def _phrases(lines: list[str]) -> list[tuple[str, int]]:
    """2–3 word phrases found on at least three lines (but not nearly all)."""
    per: Counter[tuple[str, ...]] = Counter()
    for line in lines:
        words = [w.lower().strip("'’-") for w in _WORD.findall(line)]
        seen: set[tuple[str, ...]] = set()
        for size in (3, 2):
            for j in range(len(words) - size + 1):
                g = tuple(words[j : j + size])
                if g[0] in _STOP or g[-1] in _STOP or not any(len(w) >= 4 for w in g):
                    continue
                if len(g[0]) < 2 or len(g[-1]) < 2:
                    continue
                seen.add(g)
        per.update(seen)
    n = len(lines)
    found = [(g, c) for g, c in per.items() if c >= 3 and c <= max(3, 0.9 * n)]
    found.sort(key=lambda t: (-t[1], -len(t[0]), t[0]))
    out: list[tuple[str, int]] = []
    for g, c in found:
        text = " ".join(g)
        if any(text in o and c == oc for o, oc in out) or any(o in text for o, _ in out):
            continue
        out.append((text, c))
        if len(out) == 2:
            break
    return out


def _as_written(phrase: str, lines: list[str]) -> str:
    rx = re.compile(r"[\s,.;:!?-]+".join(re.escape(w) for w in phrase.split()), re.I)
    for line in lines:
        m = rx.search(line)
        if m:
            return m.group(0)
    return phrase


HEAD_LINES = 2  # a file's own date is written in its first lines


def _starts_dated(line: str, today: date) -> bool:
    found = mentions(line[:24], today)
    return bool(found) and found[0][1] <= 2


def _log(lines: list[str], today: date) -> bool:
    """Lines that start with their own dates: a log, each line an entry."""
    return sum(1 for ln in lines if _starts_dated(ln, today)) >= 2


def file_date(name: str, lines: list[str], today: date) -> date | None:
    """The date a text file was written for: the first date in its first lines,
    else a full date in its name. A date without a year is taken as the
    latest one not far past today. A log (lines that start with their own
    dates) has no one date."""
    if _log(lines, today):
        return None
    for line in lines[:HEAD_LINES]:
        found = mentions(line, today)
        if found:
            d = found[0][0]
            if d > today + timedelta(days=31) and not re.search(r"\d{4}", line[found[0][1]:found[0][2]]):
                d = _resolve(d.month, d.day, d.year - 1, today) or d
            return d
    return parse_date(PurePosixPath(name).stem.replace("_", "-"))


_LABEL = re.compile(r"^\s*(?:[-*+]\s+)?([A-Z][A-Za-z0-9&'’ .-]{0,28}[A-Za-z0-9]):\s+\S")


def label_of(line: str) -> str | None:
    """A line's subject when it starts with one ("Client B: …"): at most four words."""
    m = _LABEL.match(line)
    return m.group(1) if m and len(m.group(1).split()) <= 4 else None


def line_facts(name: str, text: str, dated: date | None = None) -> list[dict[str, Any]]:
    """Checklist, repeated phrases, and the file's shape: its lines (and, for a
    log, the span of its dates). ``dated`` (the date it was written for, see
    ``file_date``) is kept on the shape for order and checks, never worded."""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    out: list[dict[str, Any]] = []
    open_ = [ln for ln in lines if _BOX_OPEN.match(ln)]
    done = sum(1 for ln in lines if _BOX_DONE.match(ln))
    if open_:
        out.append({"file": name,
                    "detail": f"{len(open_)} of {len(open_) + done} checklist items open",
                    "peek": {"lines": [_clip(x, LINE_CHARS) for x in open_[:PEEK_LINES]]},
                    "rank": 2})  # fmt: skip
    for phrase, c in _phrases(lines):
        said = _as_written(phrase, lines)
        hits = [ln for ln in lines if re.search(re.escape(said), ln, re.I)]
        out.append({"file": name, "detail": f"{c} lines say “{said}”",
                    "peek": {"lines": [_clip(x, LINE_CHARS) for x in hits[:PEEK_LINES]]},
                    "rank": 2, "kind": "phrase"})  # fmt: skip
    ds = sorted(d for d in (parse_date(ln) for ln in lines) if d)
    detail = _noun(len(lines), "line")
    if len(ds) >= 2 and dated is None:
        detail += f", dated {fmt_range(ds[0], ds[-1])}"  # a log's span
        dated = ds[-1]
    out.append({"file": name, "detail": detail,
                "peek": {"lines": [_clip(x, LINE_CHARS) for x in lines[:PEEK_LINES]]},
                "rank": 6, "kind": "shape", **({"date": dated} if dated else {})})  # fmt: skip
    return out


# --- names and folders ------------------------------------------------------------------


def _count_noun(names: list[str]) -> str:
    exts = Counter(profile_mod.ext_of(n) for n in names)
    ext, k = exts.most_common(1)[0] if exts else ("", 0)
    n = len(names)
    if ext in LANG and profile_mod.kind_of(f"x.{ext}") == "code" and k == n:
        return f"{n} {LANG[ext]} {'file' if n == 1 else 'files'}"
    if ext and k >= 0.8 * n and len(ext) <= 5:
        return f"{n} {ext.upper()}{'' if n == 1 else 's'}"
    kinds = Counter(profile_mod.kind_of(x) for x in names)
    kind, k = kinds.most_common(1)[0]
    if k >= 0.8 * n:
        return profile_mod.noun(kind, n)
    return _noun(n, "file")


def series(names: list[str]) -> dict[str, Any] | None:
    """Numbered names (Q-1142.pdf … Q-1187.pdf): the largest run sharing a
    prefix, ``{pre, nums, width}``, when at least three share it."""
    groups: dict[str, list[int]] = defaultdict(list)
    width: dict[str, int] = {}
    for name in names:
        m = _SERIES.match(PurePosixPath(name).stem)
        if not m:
            continue
        pre = m.group("pre")
        groups[pre].append(int(m.group("num")))
        width[pre] = len(m.group("num"))
    if not groups:
        return None
    pre, nums = max(groups.items(), key=lambda kv: (len(kv[1]), kv[0]))
    if len(nums) < 3:
        return None
    return {"pre": pre, "nums": sorted(set(nums)), "width": width[pre]}


def _series_name(s: dict[str, Any], n: int) -> str:
    return f"{s['pre']}{str(n).zfill(s['width'])}"


def folder_fact(folder: str, names: list[str]) -> dict[str, Any]:
    detail = _count_noun(names)
    s = series(names)
    if s:
        lo, hi = s["nums"][0], s["nums"][-1]
        detail += f", {_series_name(s, lo)} to {_series_name(s, hi)}"
    else:
        ds = sorted(d for d in (parse_date(PurePosixPath(x).stem.replace("_", "-")) for x in names) if d)
        if len(ds) >= 3:
            detail += f", named {fmt_range(ds[0], ds[-1])}"
    shown = sorted(names)
    lines = shown[:PEEK_LINES] + (shown[-1:] if len(shown) > PEEK_LINES else [])
    return {"file": f"{folder}/", "detail": detail,
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in lines]}, "rank": 4}  # fmt: skip


# --- across files -----------------------------------------------------------------------


def _norm_key(pre: str, num: str) -> str:
    return re.sub(r"[-_ ]", "", pre).lower() + str(int(num))


def cross_facts(folders: dict[str, list[str]], tables: dict[str, tuple]) -> list[dict[str, Any]]:
    """Items in one place with no match in another: numbered file names with no
    row that names them, and values of a shared column found in one table only."""
    out: list[dict[str, Any]] = []
    for folder, names in folders.items():
        s = series(names)
        if not s:
            continue
        mine = {_norm_key(s["pre"], str(n)): n for n in s["nums"]}
        for tname, (header, body) in tables.items():
            for i, h in enumerate(header):
                keys = {_norm_key(p, d) for r in body for p, d in _KEY.findall(r[i])}
                if not keys & set(mine):
                    continue
                missing = sorted(n for k, n in mine.items() if k not in keys)
                if missing and len(missing) < len(mine):
                    out.append({
                        "file": f"{folder}/",
                        "detail": _clip(f"{len(missing)} of {len(mine)} in {folder}/ have no "
                                        f"{h} row in {tname}", DETAIL_CHARS),
                        "peek": {"lines": [_series_name(s, n) for n in missing[:PEEK_LINES]]},
                        "rank": 1,
                    })  # fmt: skip
                break
    names = list(tables)
    for a_i, a in enumerate(names):
        for b in names[a_i + 1 :]:
            ha, ba = tables[a]
            hb, bb = tables[b]
            for i, h in enumerate(ha):
                j = next((j for j, x in enumerate(hb) if x and x.lower() == h.lower()), None)
                if j is None or not h:
                    continue
                va = {r[i] for r in ba if r[i]}
                vb = {r[j] for r in bb if r[j]}
                if not va or not vb or _col_kind(list(va)) != "text":
                    continue
                for src, dst, vs, vd in ((a, b, va, vb), (b, a, vb, va)):
                    gone = sorted(vs - vd)
                    if gone and len(gone) < len(vs) and vs & vd:
                        out.append({
                            "file": src,
                            "detail": _clip(f"{len(gone)} of {len(vs)} {h} values in {src} are "
                                            f"not in {dst}", DETAIL_CHARS),
                            "peek": {"lines": [_clip(x, LINE_CHARS) for x in gone[:PEEK_LINES]]},
                            "rank": 1,
                        })  # fmt: skip
                if len(out) >= 6:
                    return out
    return out


# --- code and its project ---------------------------------------------------------------

LANG: dict[str, str] = {}
for _lang, _exts in {
    "Python": "py", "TypeScript": "ts tsx", "JavaScript": "js jsx mjs cjs", "Go": "go",
    "Rust": "rs", "Java": "java", "Kotlin": "kt kts", "Swift": "swift", "Ruby": "rb", "PHP": "php",
    "C": "c h", "C++": "cc cpp hpp", "C#": "cs", "Solidity": "sol", "shell": "sh bash zsh",
    "SQL": "sql", "CSS": "css scss sass less", "HTML": "html", "Vue": "vue", "Svelte": "svelte",
    "Scala": "scala", "Lua": "lua", "Dart": "dart", "Elixir": "ex exs", "Haskell": "hs", "R": "r",
    "Julia": "jl", "Terraform": "tf", "GraphQL": "graphql", "Markdown": "md markdown",
    "JSON": "json", "YAML": "yaml yml", "TOML": "toml",
}.items():
    for _e in _exts.split():
        LANG[_e] = _lang
TEST_EXTS = frozenset(
    "py ts tsx js jsx mjs cjs go rs java kt swift rb php c cc cpp cs sol ex exs scala dart".split()
)
_TEST = re.compile(
    r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$"
    r"|\.t\.sol$|Tests?\.(java|kt|swift|cs)$",
    re.I,
)
_CI = re.compile(
    r"(^|/)\.github/workflows/[^/]+\.ya?ml$|(^|/)\.gitlab-ci\.yml$|(^|/)\.circleci/config\.ya?ml$"
    r"|(^|/)\.travis\.yml$|(^|/)Jenkinsfile$|(^|/)(azure|bitbucket)-pipelines\.ya?ml$",
)
_CI_LINE = re.compile(r"^\s*(?:-\s*)?(name|run|script)\s*:\s*\S")
_README = re.compile(r"^readme(\.[a-z0-9]+)?$", re.I)
# a to-do as people leave one: the word after a comment mark, or followed by a colon or bracket
_TODO = re.compile(r"(?:#|//|/\*|<!--|--|;|^\s*\*)\s*(?:TODO|FIXME)\b|\b(?:TODO|FIXME)\s*[:(]")
_MARKUP = re.compile(r"<[^>]+>|\*\*|__|`")
TODO_FILES = 5  # files whose open TODO/FIXME lines are a fact each
RECENT_WINDOWS = (timedelta(days=7), timedelta(days=1), timedelta(hours=6), timedelta(hours=2),
                  timedelta(minutes=30))  # fmt: skip
RECENT_MOST = 12  # files a "changed last" fact may cover (or a tenth of them, when more)


def lang_of(name: str) -> str:
    return LANG.get(profile_mod.ext_of(name), "")


def todo_fact(name: str, text: str) -> dict[str, Any] | None:
    """Lines marked TODO or FIXME, with their line numbers."""
    hits = [(i, ln.strip()) for i, ln in enumerate(text.splitlines(), 1) if _TODO.search(ln)]
    if not hits:
        return None
    n = len(hits)
    return {"file": name, "detail": f"{n} {'line' if n == 1 else 'lines'} marked TODO or FIXME",
            "peek": {"lines": [_clip(f"line {i}: {ln}", LINE_CHARS) for i, ln in hits[:PEEK_LINES]]},
            "rank": 2, "kind": "todo", "count": n}  # fmt: skip


def code_shape(name: str, text: str, dated: date | None) -> dict[str, Any]:
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    lang = lang_of(name)
    detail = _noun(len(lines), "line") + (f" of {lang}" if lang else "")
    return {"file": name, "detail": detail,
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in lines[:PEEK_LINES]]},
            "rank": 8, "kind": "shape", **({"date": dated} if dated else {})}  # fmt: skip


def readme_fact(name: str, text: str) -> dict[str, Any] | None:
    """What a project says it is: its readme's title and first lines."""
    title, title_line, first = "", "", []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("[![", "![", "---", "===", "|", "```", "[!")):
            continue
        if line.startswith("<") and not _MARKUP.sub("", line).strip():
            continue  # a picture or other markup alone
        if not title:
            title_line, title = line, " ".join(_MARKUP.sub("", line).lstrip("#").split())
            if not title:
                continue
            continue
        if line.startswith("#"):
            if first:
                break
            continue
        first.append(line)
        if len(first) == 2:
            break
    if not title:
        return None
    said = " ".join(_MARKUP.sub("", first[0]).split()) if first else ""
    detail = f"Titled “{_clip(title, 60)}”" + (f": “{_clip(said, 80)}”" if said else "")
    return {"file": name, "detail": _clip(detail, DETAIL_CHARS),
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in [title_line, *first]]},
            "rank": 1, "kind": "about"}  # fmt: skip


def _source_lines(text: str, patterns: list[str], limit: int = PEEK_LINES) -> list[str]:
    out: list[str] = []
    lines = text.splitlines()
    for pat in patterns:
        rx = re.compile(pat)
        hit = next((ln.strip() for ln in lines if rx.search(ln)), None)
        if hit and hit not in out:
            out.append(_clip(hit, LINE_CHARS))
        if len(out) == limit:
            break
    return out


def manifest_fact(name: str, text: str) -> dict[str, Any] | None:
    """A project file's own words: its name, description, how many
    dependencies and which scripts. None when it cannot be read."""
    base = PurePosixPath(name).name.lower()
    title = desc = ""
    deps = 0
    scripts: list[str] = []
    pats: list[str] = []
    try:
        if base in ("package.json", "composer.json"):
            doc = json.loads(text)
            if not isinstance(doc, dict):
                return None
            title, desc = str(doc.get("name") or ""), str(doc.get("description") or "")
            deps = sum(len(v) for k in ("dependencies", "devDependencies", "require", "require-dev")
                       if isinstance(v := doc.get(k), dict))  # fmt: skip
            raw = doc.get("scripts")
            scripts = [str(k) for k in raw] if isinstance(raw, dict) else []
            pats = [r'^\s*"name"\s*:', r'^\s*"description"\s*:'] + [
                rf'"{re.escape(k)}"\s*:' for k in scripts[:2]]  # fmt: skip
        elif base in ("pyproject.toml", "cargo.toml"):
            doc = tomllib.loads(text)
            proj = doc.get("project") or doc.get("package") or (doc.get("tool") or {}).get("poetry") or {}
            if not isinstance(proj, dict):
                return None
            title, desc = str(proj.get("name") or ""), str(proj.get("description") or "")
            raw = proj.get("dependencies") if base == "pyproject.toml" else doc.get("dependencies")
            deps = len(raw) if isinstance(raw, (list, dict)) else 0
            raw = proj.get("scripts")
            scripts = [str(k) for k in raw] if isinstance(raw, dict) else []
            pats = [r"^\s*name\s*=", r"^\s*description\s*=", r"^\s*requires-python\s*=",
                    r"^\s*edition\s*="]  # fmt: skip
        elif base == "go.mod":
            m = re.search(r"^module\s+(\S+)", text, re.M)
            title = m.group(1) if m else ""
            deps = len(re.findall(r"^\s*(?:require\s+)?[\w.-]+\.[\w.-]+/\S+\s+v\d", text, re.M))
            pats = [r"^module\s", r"^go\s+\d"]
        else:
            return None
    except (ValueError, tomllib.TOMLDecodeError, RecursionError):
        return None
    said = [f"“{_clip(title, 40)}”"] if title else []
    if desc:
        said.append(f"“{_clip(desc, 70)}”")
    if deps:
        said.append(_noun(deps, "dependency", "dependencies"))
    if scripts:
        said.append("scripts: " + ", ".join(scripts[:5]))
    if not said:
        return None
    return {"file": name, "detail": _clip(", ".join(said), DETAIL_CHARS),
            "peek": {"lines": _source_lines(text, pats)}, "rank": 1, "kind": "about"}  # fmt: skip


def _common_folder(paths: list[str]) -> str:
    """The deepest folder all ``paths`` sit in, with a trailing ``/`` ('' for none)."""
    dirs = [p.split("/")[:-1] for p in paths]
    common: list[str] = []
    for parts in zip(*dirs, strict=False):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    return "/".join(common) + "/" if common else ""


def _newest(paths: list[str], modified: dict[str, datetime | None]) -> list[str]:
    return sorted(paths, key=lambda p: (-(modified.get(p) or datetime.min).timestamp()
                                        if modified.get(p) else 0, p))  # fmt: skip


def tests_fact(rels: list[str], modified: dict[str, datetime | None]) -> dict[str, Any] | None:
    found = [r for r in rels if profile_mod.ext_of(r) in TEST_EXTS and _TEST.search(r)]
    if not found:
        return None
    n = len(found)
    tops = Counter(r.split("/", 1)[0] for r in found if "/" in r)
    top, k = tops.most_common(1)[0] if tops else ("", 0)
    where = f"{top}/" if k * 2 > n else ""
    detail = _noun(n, "test file") + (f", {k} under {where}" if where and k < n else "")
    return {"file": where or _newest(found, modified)[0], "detail": detail,
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in _newest(found, modified)[:PEEK_LINES]]},
            "rank": 3, "kind": "tests"}  # fmt: skip


def ci_fact(rels: list[str], texts: dict[str, str]) -> dict[str, Any] | None:
    found = sorted(r for r in rels if _CI.search(r))
    if not found:
        return None
    n = len(found)
    names = ", ".join(PurePosixPath(r).name for r in found[:4])
    lines: list[str] = []
    for r in found:
        lines += [ln.strip() for ln in (texts.get(r) or "").splitlines() if _CI_LINE.match(ln)]
    return {"file": _common_folder(found) if n > 1 else found[0],
            "detail": _clip(f"{n} CI {'workflow' if n == 1 else 'workflows'}: {names}", DETAIL_CHARS),
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in lines[:PEEK_LINES]] or found[:PEEK_LINES]},
            "rank": 3, "kind": "ci"}  # fmt: skip


def recent_fact(rels: list[str], modified: dict[str, datetime | None]) -> dict[str, Any] | None:
    """What changed last, by each file's own modified time: the files changed
    in the week before the newest change (a shorter while when that is more
    than a few of them). Nothing when the times say nothing (one copy made
    at one moment) or everything changed together."""
    times = {r: t for r in rels if (t := modified.get(r))}
    if len(times) < 3:
        return None
    hi, lo = max(times.values()), min(times.values())
    if (hi - lo).total_seconds() < 3_600:
        return None
    # the week before the newest change; a shorter while when more than that changed in it
    recent: list[str] = []
    for window in RECENT_WINDOWS:
        recent = [r for r, t in times.items() if t >= hi - window]
        if len(recent) <= max(RECENT_MOST, len(times) // 10) and len(recent) < len(times):
            break
    else:
        return None
    recent = _newest(recent, modified)
    days = sorted(times[r].date() for r in recent)
    k = len(recent)
    return {"file": _common_folder(recent) or recent[0],
            "detail": f"{k} {'file' if k == 1 else 'files'} changed last, {fmt_range(days[0], days[-1])}",
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in recent[:PEEK_LINES]]},
            "rank": 2, "kind": "recent", "date": days[-1]}  # fmt: skip


def parts_fact(folder: str, paths: list[str]) -> dict[str, Any]:
    """A top folder of a code project: its files by language, and what is in it."""
    n = len(paths)
    langs = Counter(lang_of(p) or profile_mod.kind_of(p) for p in paths)
    top = langs.most_common(3)
    lead = top[0][0] if top else ""
    if lead in LANG.values() and top[0][1] == n:
        detail = f"{n} {lead} {'file' if n == 1 else 'files'}"
    elif top:
        detail = f"{n} files: " + ", ".join(
            f"{k} {label}" if label in LANG.values() else profile_mod.noun(label, k) for label, k in top)
    else:
        detail = _noun(n, "file")
    subs = Counter(p.split("/", 1)[0] for p in paths if "/" in p)
    if len(subs) >= 2:
        lines = [f"{s}/ · {k}" for s, k in subs.most_common(PEEK_LINES)]
    else:
        lines = sorted(PurePosixPath(p).name for p in paths)[:PEEK_LINES]
    return {"file": f"{folder}/", "detail": _clip(detail, DETAIL_CHARS),
            "peek": {"lines": [_clip(x, LINE_CHARS) for x in lines]}, "rank": 4}  # fmt: skip


def code_project(rels: list[str]) -> bool:
    """A drop that is a code project: a project file at its top (or one
    folder down), or at least three code files."""
    if any(ignore.is_manifest(r.rsplit("/", 1)[-1]) and r.count("/") <= 1 for r in rels):
        return True
    return sum(1 for r in rels if profile_mod.kind_of(r) == "code") >= 3


# --- the drop ---------------------------------------------------------------------------


def _strip_root(paths: list[str]) -> tuple[str, list[str]]:
    parts = [p.split("/") for p in paths]
    firsts = {p[0] for p in parts}
    if len(firsts) == 1 and all(len(p) > 1 for p in parts):
        return parts[0][0], ["/".join(p[1:]) for p in parts]
    return "", paths


# The paths an evidence item names (its ``file``): a drop's one shared top folder
# taken off. Public so a fact can be matched back to the files it came from.
strip_root = _strip_root


MAX_SUBJECTS = 6
SERIES_RANK, OLDER_RANK, PHRASE_IN_CODE_RANK = 3, 7, 7


def series_of(names: list[str]) -> dict[str, str]:
    """Files that are one series: the same folder and name but for the numbers
    in it (week-01-notes.txt … week-06-notes.txt). ``{name: series key}``,
    only for series of two or more."""
    groups: dict[str, list[str]] = defaultdict(list)
    for name in names:
        folder, _, base = name.rpartition("/")
        p = PurePosixPath(base)
        if re.search(r"\d", p.stem):
            groups[f"{folder}/{re.sub(r'[0-9]+', '#', p.stem)}{p.suffix.lower()}"].append(name)
    return {n: key for key, members in groups.items() if len(members) >= 2 for n in members}


def _last_number(name: str) -> int:
    nums = re.findall(r"\d+", PurePosixPath(name).stem)
    return int(nums[-1]) if nums else -1


def _subject_facts(members: list[str], texts: dict[str, list[str]],
                   dates: dict[str, date | None]) -> list[dict[str, Any]]:  # fmt: skip
    """For a series, oldest first: each line label written in two or more of
    its files ("Client B: …"), with its latest line."""
    latest: dict[str, tuple[str, str]] = {}
    count: Counter[str] = Counter()
    for name in members:
        seen = set()
        for line in texts.get(name) or []:
            label = label_of(line)
            if label and label.lower() not in seen:
                seen.add(label.lower())
                latest[label.lower()] = (name, line)
                count[label.lower()] += 1
    out = []
    for key, n in count.most_common():
        if n < 2 or len(out) == MAX_SUBJECTS:
            continue
        name, line = latest[key]
        d = dates.get(name)
        out.append({"file": name, "detail": f"Latest on “{label_of(line) or key}”",
                    "peek": {"lines": [_clip(line, LINE_CHARS)]}, "rank": 2,
                    **({"date": d} if d else {})})  # fmt: skip
    return out


def _date_key(x: dict[str, Any]) -> int:
    d = x.get("date")
    return -d.toordinal() if isinstance(d, date) else 0


def _when_modified(raw: Any) -> datetime | None:
    """A file's modified time as given: ISO text, a datetime, or epoch ms —
    as a local time without a zone, so any two compare."""
    got: datetime | None
    if isinstance(raw, datetime):
        got = raw
    elif isinstance(raw, (int, float)) and raw > 0:
        try:
            got = datetime.fromtimestamp(raw / 1000)
        except (OverflowError, OSError, ValueError):
            got = None
    else:
        try:
            got = datetime.fromisoformat(str(raw)) if raw else None
        except ValueError:
            got = None
    if got is not None and got.tzinfo is not None:
        got = got.astimezone().replace(tzinfo=None)
    return got


def newest_first(names: list[str], modified: dict[str, datetime | None],
                 dates: dict[str, date | None]) -> list[str]:  # fmt: skip
    """``names`` oldest first, as a person would order them: by modified time
    when it tells them apart, else the date written at the top or in the
    name, else the number in the name."""
    times = [modified.get(n) for n in names]
    if all(times) and len(set(times)) == len(times):
        return sorted(names, key=lambda n: (modified[n], n))
    return sorted(names, key=lambda n: (dates.get(n) or date.min, _last_number(n),
                                        modified.get(n) or datetime.min, n))  # fmt: skip


MAX_PIECES = 3


def _pieces_at(name: str, piece_of: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The pieces of work a fact about ``name`` (a file, or a folder ending in
    ``/``) rests on: the folder or repository each of its files came in with."""
    if name.endswith("/"):
        found = [p for r, p in piece_of.items() if r.startswith(name)]
    else:
        found = [piece_of[name]] if name in piece_of else []
    return list({p["id"]: p for p in found}.values())[:MAX_PIECES]


def build(files: list[dict[str, Any]], today: date | None = None, *,
          said: list[dict[str, Any]] | None = None) -> dict[str, Any]:  # fmt: skip
    """``files``: ``[{relative_path, bytes, text?, modified?, piece?}]``
    (``text`` only for files read as text; ``modified``: the file's own
    modified time, ISO or epoch ms; ``piece``: the folder or repository it
    came in with, ``relevant.work``). Returns ``{"evidence": [{id, file,
    detail, peek, date?, series?, newest?, pieces?}], "files": [{file, fact}]}``
    — evidence ids are ``E1``…, best first (within a rank, the newest first);
    ``files`` is one line per top-level folder or loose file, with the first
    thing found there. ``today`` (default: the server's) resolves a date
    written without a year. ``said``: what the person said is not relevant;
    its files are left out here, before anything is read from them (paths
    are named as they would be with them: the shared top folder is the one
    of everything brought)."""
    today = today or date.today()
    kept = [f for f in files
            if f.get("relative_path") and not profile_mod.left_out(str(f["relative_path"]))]  # fmt: skip
    _, rels = _strip_root([str(f["relative_path"]) for f in kept])
    if said:
        pairs = [(f, r) for f, r in zip(kept, rels, strict=True) if not relevant.left_out(f.get("piece"), said)]
        kept, rels = [f for f, _ in pairs], [r for _, r in pairs]
    piece_of = {r: f["piece"] for f, r in zip(kept, rels, strict=True) if isinstance(f.get("piece"), dict)}
    folders: dict[str, list[str]] = defaultdict(list)
    folder_paths: dict[str, list[str]] = defaultdict(list)
    tables: dict[str, tuple] = {}
    items: list[dict[str, Any]] = []
    top_of: dict[str, str] = {}
    texts: dict[str, list[str]] = {}  # prose, by line: series and subjects
    code: dict[str, str] = {}  # any other text: source code, config, project files
    dates: dict[str, date | None] = {}
    modified: dict[str, datetime | None] = {}
    for f, rel in zip(kept, rels, strict=True):
        parts = rel.split("/")
        top = f"{parts[0]}/" if len(parts) > 1 else parts[0]
        top_of[rel] = top
        if len(parts) > 1:
            folders[parts[0]].append(parts[-1])
            folder_paths[parts[0]].append("/".join(parts[1:]))
        modified[rel] = _when_modified(f.get("modified"))
        text = f.get("text")
        if not isinstance(text, str):
            continue
        ext = profile_mod.ext_of(parts[-1])
        if ext in TABLE_EXTS:
            found = table_facts(rel, text, ext)
            parsed = _rows(text, ext)
            if parsed:
                tables[rel] = parsed
        elif ext in LINE_EXTS:
            texts[rel] = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
            dates[rel] = file_date(parts[-1], texts[rel], today) or (
                modified[rel].date() if modified[rel] else None)
            found = line_facts(rel, text, dates[rel])
            code[rel] = text  # a readme or a note may carry TODO lines too
        else:
            code[rel] = text
            found = [code_shape(rel, text, modified[rel].date() if modified[rel] else None)]
        items += found

    # a series: the newest file says so; each older one names it and sinks
    series = series_of(list(texts))
    members: dict[str, list[str]] = defaultdict(list)
    for name, key in series.items():
        members[key].append(name)
    newest: dict[str, str] = {}
    for key, names in members.items():
        members[key] = newest_first(names, modified, dates)
        newest[key] = members[key][-1]
    for x in items:
        key = series.get(x["file"])
        if key is None:
            continue
        x.update(series=key, newest=x["file"] == newest[key])
        if x.get("kind") == "shape":
            if x["newest"]:
                x["detail"] += f", newest of {len(members[key])}"
                x["rank"] = SERIES_RANK
            else:
                x["detail"] += f"; newest is {newest[key].rsplit('/', 1)[-1]}"
        if not x["newest"]:
            x["rank"] = OLDER_RANK
    for key, names in members.items():
        for x in _subject_facts(names, texts, dates):
            items.append({**x, "series": key, "newest": True})

    # a code project: what it is, what changed last, open TODO lines, tests and CI
    project = code_project(rels)
    if project:
        for x in items:
            if x.get("kind") == "phrase":
                x["rank"] = PHRASE_IN_CODE_RANK  # words repeated in docs: rarely the work there
        items += _project_facts(rels, code, modified, series)
    for x in items:
        x["top"] = top_of.get(x["file"], x["file"])
    for folder, names in folders.items():
        if len(names) >= 2:
            fact = parts_fact(folder, folder_paths[folder]) if project else folder_fact(folder, names)
            items.append({**fact, "top": f"{folder}/"})
    for x in cross_facts(folders, tables):
        items.append({**x, "top": x["file"] if x["file"].endswith("/") else top_of.get(x["file"], x["file"])})
    for x in items:
        if x["top"].endswith("/") and "/" in x["top"][:-1]:
            x["top"] = x["top"].split("/", 1)[0] + "/"  # a folder inside a top one

    items.sort(key=lambda x: (x["rank"], _date_key(x)))  # stable: drop order within a rank
    items = items[:MAX_ITEMS]
    evidence = []
    first_for: dict[str, str] = {}
    rank_of: dict[str, int] = {}
    for n, x in enumerate(items, 1):
        evidence.append({"id": f"E{n}", "file": x["file"], "detail": _clip(x["detail"], DETAIL_CHARS),
                         "peek": x.get("peek") or {},
                         **({"date": x["date"].isoformat()} if isinstance(x.get("date"), date) else {}),
                         **({"series": x["series"], "newest": bool(x["newest"])}
                            if x.get("series") else {}),
                         **({"pieces": ps} if (ps := _pieces_at(x["file"], piece_of)) else {})})  # fmt: skip
        first_for.setdefault(x["top"], x["detail"])
        rank_of.setdefault(x["top"], n)
    shown: list[dict[str, str]] = []
    # what something was found in first (best first), then the rest by name
    tops = sorted(set(top_of.values()), key=lambda t: (rank_of.get(t, len(items) + 1), t.lower()))
    for top in tops[:MAX_FILES_SHOWN]:
        fact = first_for.get(top)
        if not fact:
            if top.endswith("/"):
                fact = _count_noun(folders[top[:-1]])
            else:
                fact = profile_mod.noun(profile_mod.kind_of(top), 1)
        shown.append({"file": top, "fact": _clip(fact, DETAIL_CHARS)})
    if len(tops) > MAX_FILES_SHOWN:
        rest = len(tops) - MAX_FILES_SHOWN
        shown.append({"file": "", "fact": f"{_noun(rest, 'more item')}"})
    return {"evidence": evidence, "files": shown}


def _project_facts(rels: list[str], code: dict[str, str], modified: dict[str, datetime | None],
                   series: dict[str, str]) -> list[dict[str, Any]]:  # fmt: skip
    """The facts a person who builds software looks for first: what the
    project is (its readme and project files, at its top or one folder
    down), what changed last, open TODO/FIXME lines (the files with the
    most), and whether tests and CI are there."""
    out: list[dict[str, Any]] = []
    shallow = sorted((r for r in code if r.count("/") <= 1), key=lambda r: (r.count("/"), r))
    readme = next((r for r in shallow if _README.match(PurePosixPath(r).name)), None)
    if readme and (x := readme_fact(readme, code[readme])):
        out.append(x)
    for r in shallow:
        if ignore.is_manifest(PurePosixPath(r).name) and (x := manifest_fact(r, code[r])):
            out.append(x)
        if sum(1 for y in out if y.get("kind") == "about") >= 4:
            break
    if x := recent_fact(rels, modified):
        out.append(x)
    todos = [t for r, text in code.items() if r not in series and (t := todo_fact(r, text))]
    todos.sort(key=lambda t: (-t["count"], t["file"]))
    out += todos[:TODO_FILES]
    if x := tests_fact(rels, modified):
        out.append(x)
    if x := ci_fact(rels, code):
        out.append(x)
    return out


# --- earlier assistant use ----------------------------------------------------------------

SOURCE_NAMES = {"chat_export": "Chat export", "agent_sessions": "Agent sessions"}


def source_name(key: str, prof: dict[str, Any]) -> str:
    """A source of earlier requests as it is named on screen: "Chat export", or
    "Agent sessions from <computer>" (each computer its own)."""
    source = str(prof.get("source") or key.split(":", 1)[0])
    if source == "agent_sessions" and prof.get("machine"):
        return f"Agent sessions from {_clip(prof['machine'], 80)}"
    return SOURCE_NAMES.get(source, "Earlier requests")


def _iso_day(text: str) -> date | None:
    try:
        return datetime.fromisoformat(str(text)[:10]).date()
    except ValueError:
        return None


PROJECT_ITEMS = 6  # projects of one computer's sessions that are a fact each


def _range(lo: Any, hi: Any) -> str:
    a, b = _iso_day(lo or ""), _iso_day(hi or "")
    return fmt_range(a, b) if a and b else ""


def from_history(history: dict[str, Any] | None,
                 said: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """Facts from earlier assistant use the person chose to read: ``H1``…
    What the person said is not relevant (``said``) is left out first, by
    code (``history.counted``). Each fact carries the pieces of work it rests
    on (``pieces``: a project of agent sessions, a topic of a chat export),
    never shown to the model."""
    from . import history as history_mod  # noqa: PLC0415

    out: list[dict[str, Any]] = []
    for key, raw in (history or {}).items():
        if not isinstance(raw, dict):
            continue
        prof = history_mod.counted(raw, said or [])
        where = source_name(key, prof)
        export = (prof.get("source") or key.split(":", 1)[0]) == "chat_export"
        projects = [p for p in prof.get("projects") or [] if isinstance(p, dict)]
        examples = prof.get("examples") or {}
        for t in (prof.get("topics") or [])[:3]:
            phrase, count = str(t.get("phrase") or ""), int(t.get("count") or 0)
            if not phrase or count < 2:
                continue
            lines = [_clip(x, LINE_CHARS) for x in (examples.get(phrase) or [])[:PEEK_LINES]]
            pieces = [relevant.topic(phrase)] if export else [
                x for p in projects if (p.get("topics") or {}).get(phrase) and (x := history_mod.piece_of(p))]
            out.append({"file": where, "detail": f"{count} requests about “{phrase}”",
                        "peek": {"lines": lines}, "pieces": pieces[:MAX_PIECES]})  # fmt: skip
        work = [(p, x) for p in projects if (x := history_mod.piece_of(p))]
        for p, x in work[:PROJECT_ITEMS] if len(projects) > 1 else []:
            span = _range(p.get("from"), p.get("to"))
            detail = f"{_noun(int(p.get('sessions') or 0), 'session')} in {x['name']}" + (f", {span}" if span else "")
            lines = [_clip(o, LINE_CHARS) for o in (p.get("openers") or [])[-PEEK_LINES:]]
            out.append({"file": where, "detail": _clip(detail, DETAIL_CHARS), "peek": {"lines": lines},
                        "pieces": [x]})  # fmt: skip
        n = int(prof.get("conversations") or 0)
        if n:
            span = _range(prof.get("from"), prof.get("to"))
            detail = _noun(n, "conversation") + (f", {span}" if span else "")
            openers = [_clip(x, LINE_CHARS) for x in (prof.get("openers") or [])[-PEEK_LINES:]]
            out.append({"file": where, "detail": detail, "peek": {"lines": openers}})
    return [{"id": f"H{n}", **x} for n, x in enumerate(out, 1)]


def history_files(history: dict[str, Any] | None,
                  said: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:  # fmt: skip
    out = []
    for key, prof in (history or {}).items():
        if isinstance(prof, dict) and prof.get("conversations"):
            first = next((x for x in from_history({key: prof}, said)), None)
            out.append({"file": source_name(key, prof),
                        "fact": first["detail"] if first else ""})  # fmt: skip
    return out


def words_item(words: str) -> dict[str, Any] | None:
    """The person's own words, citable as ``words``."""
    text = _clip(words, WORDS_CHARS)
    if not text:
        return None
    return {"id": "words", "file": "Your words", "detail": text, "peek": {}}
