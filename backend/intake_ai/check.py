"""What a model may say about a person, checked by code.

Every guess cites evidence (``evidence.py``) by id. Code then checks the
wording against what it cites, and anything that fails is DROPPED, never
repaired:

* every cite exists;
* every number in a claim or title appears in a cited detail (or in the
  person's own words); a "why" or a "limit" may also use the cited rows or
  lines; quoted text must appear in what is cited. A file's line count
  ("4 lines") grounds only that count, never another 4 ("Week 4 notes");
* a numbered file named in the text ("Week 4 notes", "week-04-notes.txt")
  is one it cites;
* a recommendation resting on a series (week-01 … week-06) cites what is
  newest in it: later material supersedes earlier material;
* a date before today is never said as still ahead ("is set for 20 Nov");
* a "needs" or "limit" names nothing the material never mentions (a "server"
  nobody has): what fails is left out;
* a "why" rests on something concrete from what it cites (a number, a
  quote, the file's name, or a word from its rows or lines);
* length caps (a claim ≤ 12 words, a title ≤ 10, a question ≤ 14, an option ≤ 6);
* no praise, no "I"/"me"/"my" (the machine has no intentions), no internal
  names (tool or field names, evidence ids);
* at most ``MAX_WANTS`` recommendations and ``MAX_QUESTIONS`` questions;
* nothing cited rests on a piece of work the person said is not relevant
  (``keep_relevant``).
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import PurePosixPath
from typing import Any

from . import evidence as evidence_mod

CLAIM_WORDS = 12
TITLE_WORDS = 10
WHY_WORDS = 22
NEEDS_WORDS = 24
LIMIT_WORDS = 14
QUESTION_WORDS = 14
OPTION_WORDS = 6
DROPPED_WORDS = 12
ANSWER_CHARS = 200
MAX_WANTS = 5
MIN_OPTIONS = 2
MAX_OPTIONS = 4
MAX_QUESTIONS = 5
LEVELS = ("plain", "technical")
ABOUTS = ("now", "handover", "decide")
KINDS = ("research", "build", "chore", "ops")

BANNED = re.compile(
    r"\b(handled|all good|great|perfect|awesome|seamless|seamlessly|amazing|effortless|"
    r"effortlessly|incredible|excellent|powerful|smart|magic|magical|delightful|"
    r"world-class|revolutionary|supercharge\w*|game-chang\w*|unlock\w*|boost\w*)\b",
    re.I,
)
SELF = re.compile(r"(\bI\b|\bI['’](m|ll|d|ve)\b|\b(me|my|mine|myself)\b)")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*[A-Za-z0-9]")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
QUOTED = re.compile(r"[“\"]([^”\"]{2,80})[”\"]")
WORD = re.compile(r"[A-Za-z][A-Za-z'’-]{4,}")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
LINE_COUNT = re.compile(r"^(\d[\d,]*) (lines?)(?=$|[,;])")  # a text file's shape: "4 lines, dated …"
NUMBERED = re.compile(r"([A-Za-z]{2,})[\s_-]*(\d{1,4})")
# said as still to come
AHEAD = re.compile(
    r"\b(?:upcoming|coming up|will|ahead|soon|next|due)\b"
    r"|(?<!was )(?<!were )(?<!been )\b(?:set|scheduled|planned|booked)\s+(?:for|on)\b",
    re.I,
)
# said as done or gone
GONE = re.compile(r"\b(?:passed|past|ago|already|was|were|missed|overdue|happened|held)\b", re.I)
# words a "needs" or "limit" may use without the material saying them: what
# can or cannot happen here, never a thing of the person's
PLAIN_WORDS = frozenset(
    "about after again already another anything around before being below between cannot "
    "could doesn't during every everything first given having into isn't later maybe might "
    "nothing other others outside should something still their there these thing things those "
    "through until using where which while without would yours yourself itself "
    "linked connected connect tools tool here's draft drafts drafted drafting write writes "
    "written writing check checks checked change changes changed update updates updated review "
    "reviews reviewed files folder folders lines items table tables sheet sheets column columns "
    "record records entries notes summary summaries report reports reply replies answer answers "
    "email emails e-mail message messages text texts phone calls calling send sends sending sent "
    "share shared sharing upload uploads publish posts posting print printing payment payments "
    "attach attaches attached attachment attachments format formats formatted "
    "invoice invoices order orders booking bookings calendar meeting meetings invite invites "
    "online website account accounts sign signed signing approve approval approvals person "
    "people someone anyone yourself today tomorrow weekly daily monthly yearly week's month's "
    "newest latest older earlier recent current list lists reminder reminders follow-up "
    "follow-ups decide decides decision decisions choose chooses".split()
)


def numbers(text: str) -> set[str]:
    out = set()
    for m in NUMBER.findall(text or ""):
        n = m.replace(",", "").rstrip(".")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        out.add(n.lstrip("0") or "0")
    return out


def clean(raw: Any, max_words: int, *, own_voice: bool = False) -> str:
    """One line of model text, or '' when it is not usable: empty, too long,
    praise, the machine talking about itself, or an internal name."""
    if not isinstance(raw, str):
        return ""
    text = " ".join(raw.split()).strip()
    if not text or len(text.split()) > max_words:
        return ""
    if BANNED.search(text) or (SELF.search(text) and not own_voice):
        return ""
    return text


def internal(text: str, ev: dict[str, dict[str, Any]]) -> bool:
    """Whether ``text`` names something internal: a tool or field name
    (``media.transcode``, ``work.how_now``) or an evidence id. A file name the
    material itself carries is not internal."""
    from .profile import EXT_KIND  # noqa: PLC0415

    names = " ".join(f"{x.get('file', '')} {x.get('detail', '')} {_peek_text(x)}" for x in ev.values())
    names = names.lower()
    for tok in TOKEN.findall(text):
        low = tok.lower()
        if re.fullmatch(r"[eh]\d{1,2}|[wq]\d{1,2}", low) and low not in names.split():
            return True
        if "_" in low or ("." in low and not re.fullmatch(r"[\d.,]+", low)):
            if low in names or low.rsplit(".", 1)[-1] in EXT_KIND:
                continue
            return True
    return False


def _peek_text(item: dict[str, Any]) -> str:
    peek = item.get("peek") or {}
    parts = list(peek.get("columns") or [])
    for row in peek.get("rows") or []:
        parts += [str(c) for c in row]
    parts += [str(x) for x in peek.get("lines") or []]
    return " ".join(parts)


def _quotes_ok(text: str, haystack: str) -> bool:
    low = haystack.lower()
    return all(q.strip().lower() in low for q in QUOTED.findall(text))


def grounded(text: str, sources: list[str]) -> bool:
    """Every number in ``text`` and every quoted phrase is found in ``sources``."""
    joined = " ".join(sources)
    return numbers(text) <= numbers(joined) and _quotes_ok(text, joined)


def _cites(raw: Any, ev: dict[str, dict[str, Any]], extra: tuple[str, ...] = ()) -> list[str] | None:
    """The cites, when every one exists (None otherwise)."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return None
    out = []
    for c in raw:
        if not isinstance(c, str) or (c not in ev and c not in extra):
            return None
        if c not in out:
            out.append(c)
    return out


def _details(cites: list[str], ev: dict[str, dict[str, Any]], text: str = "") -> list[str]:
    """The cited facts as grounding for ``text``. A file's line count grounds
    only itself: "4 lines" stays when ``text`` says "4 lines", else the
    number is left out (so it cannot ground "Week 4")."""
    out = []
    for c in cites:
        if c not in ev:
            continue
        detail = str(ev[c].get("detail") or "")
        m = LINE_COUNT.match(detail)
        if m and not re.search(rf"\b{re.escape(m.group(1))}\s+{m.group(2)[:4]}", text, re.I):
            detail = detail[m.end(1):]
        out.append(f"{ev[c]['file']} {detail}")
    return out


def _base(name: str) -> str:
    return str(name or "").rstrip("/").rsplit("/", 1)[-1]


def _cited_files(cites: list[str], ev: dict[str, dict[str, Any]]) -> list[str]:
    return [str(ev[c].get("file") or "") for c in cites if c in ev]


def names_uncited(text: str, cites: list[str], ev: dict[str, dict[str, Any]]) -> bool:
    """``text`` names a file of the material that it does not cite: by its
    name ("week-04-notes.txt") or, for a numbered one, as a person says it
    ("Week 4 notes"). A cited folder covers the files in it."""
    cited = _cited_files(cites, ev)
    cited_numbers = {n for n in map(_numbered, cited) if n}
    low = text.lower()
    for name in {str(x.get("file") or "") for k, x in ev.items() if k.startswith("E")}:
        if not name or name.endswith("/"):
            continue
        if any(name == f or (f.endswith("/") and name.startswith(f)) for f in cited):
            continue
        if _base(name).lower() in low:
            return True
        n = _numbered(name)
        if n and n not in cited_numbers and re.search(
            rf"\b{re.escape(n[0])}s?[\s_-]*0*{n[1]}\b", text, re.I
        ):
            return True
    return False


def _numbered(name: str) -> tuple[str, int] | None:
    """A numbered file as a person says it: week-04-notes.txt → ("week", 4)."""
    m = NUMBERED.search(PurePosixPath(_base(name)).stem)
    return (m.group(1).lower(), int(m.group(2))) if m else None


def stale(cites: list[str], ev: dict[str, dict[str, Any]]) -> bool:
    """Resting on a series (week-01 … week-06) without anything newest in it:
    built on what later material superseded."""
    touched: dict[str, bool] = {}
    for c in cites:
        x = ev.get(c) or {}
        if x.get("series"):
            touched[x["series"]] = touched.get(x["series"], False) or bool(x.get("newest"))
    return not all(touched.values())


def _hint(cites: list[str], ev: dict[str, dict[str, Any]], today: date) -> date:
    """The year a date without one belongs to: the newest cited material's."""
    found = []
    for c in cites:
        try:
            found.append(date.fromisoformat(str((ev.get(c) or {}).get("date") or "")))
        except ValueError:
            continue
    return max(found) if found else today


def past_as_ahead(text: str, cites: list[str], ev: dict[str, dict[str, Any]],
                  today: date) -> bool:  # fmt: skip
    """``text`` says a date before today as still to come ("contract signing is
    set for 20 Nov" on Nov 25)."""
    if GONE.search(text) or not AHEAD.search(text):
        return False
    return any(d < today for d, _, _ in evidence_mod.mentions(text, _hint(cites, ev, today)))


def _material_text(ev: dict[str, dict[str, Any]]) -> str:
    return " ".join(f"{x.get('file', '')} {x.get('detail', '')} {_peek_text(x)}" for x in ev.values()).lower()


def invented(text: str, ev: dict[str, dict[str, Any]]) -> bool:
    """``text`` names something nothing in the material (nor the person's own
    words) mentions: a word that is neither plain (``PLAIN_WORDS``) nor found
    there (compared by its first five letters, so "drafts" finds "drafted")."""
    material = _material_text(ev)
    for w in WORD.findall(text):
        low = re.sub(r"['’]s$", "", w.lower())
        if low in PLAIN_WORDS or low[:5] in material:
            continue
        return True
    return False


def _concrete(text: str, cites: list[str], ev: dict[str, dict[str, Any]]) -> bool:
    """``text`` names something from what it cites."""
    low = text.lower()
    for c in cites:
        item = ev.get(c) or {}
        source = f"{item.get('detail', '')} {_peek_text(item)}"
        if numbers(text) & numbers(source) or QUOTED.search(text):
            return True
        name = str(item.get("file") or "").rstrip("/").rsplit("/", 1)[-1].lower()
        if name and name in low:
            return True
        if any(w.lower() in low for w in WORD.findall(source)):
            return True
    return False


def words_of(ev: dict[str, dict[str, Any]]) -> str:
    return str((ev.get("words") or {}).get("detail") or "")


def check_who(raw: Any, ev: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """``{claim, cites}`` or None."""
    if not isinstance(raw, dict):
        return None
    claim = clean(raw.get("claim"), CLAIM_WORDS)
    cites = _cites(raw.get("cites"), ev)
    if not claim or cites is None or internal(claim, ev):
        return None
    if not grounded(claim, _details(cites, ev, claim) + [words_of(ev)]):
        return None
    return {"claim": claim.rstrip("."), "cites": cites}


def _says_true(text: str, cites: list[str], ev: dict[str, dict[str, Any]], today: date,
               *, rows: bool) -> bool:  # fmt: skip
    """``text`` is grounded in what it cites (with the rows or lines behind it
    when ``rows``), names no file it does not cite, and says no past date as
    still to come."""
    sources = _details(cites, ev, text) + [words_of(ev)]
    if rows:
        sources += [_peek_text(ev[c]) for c in cites if c in ev]
    return (grounded(text, sources) and not names_uncited(text, cites, ev)
            and not past_as_ahead(text, cites, ev, today))  # fmt: skip


def check_want(raw: Any, ev: dict[str, dict[str, Any]],
               today: date | None = None) -> dict[str, Any] | None:  # fmt: skip
    """``{id, title, cites, why, needs?, limit?}`` or None. Title, cites and why
    are required; a ``needs`` or ``limit`` that fails is left out. ``today``
    (default: the server's) is what a date is past or ahead of."""
    if not isinstance(raw, dict):
        return None
    today = today or date.today()
    title = clean(raw.get("title"), TITLE_WORDS)
    cites = _cites(raw.get("cites"), ev)
    why = clean(raw.get("why"), WHY_WORDS)
    if not title or cites is None or not why or internal(title, ev) or internal(why, ev):
        return None
    if stale(cites, ev):
        return None
    if not _says_true(title, cites, ev, today, rows=False) or not _concrete(why, cites, ev):
        return None
    if not _says_true(why, cites, ev, today, rows=True):
        return None
    out: dict[str, Any] = {"id": raw.get("id"), "title": title.rstrip("."), "cites": cites,
                           "why": why}  # fmt: skip
    for key, cap in (("needs", NEEDS_WORDS), ("limit", LIMIT_WORDS)):
        text = clean(raw.get(key), cap)
        if text and not internal(text, ev) and _says_true(text, cites, ev, today, rows=True) \
                and not invented(text, ev):  # fmt: skip
            out[key] = text
    return out


def check_wants(raw: Any, ev: dict[str, dict[str, Any]],
                today: date | None = None) -> list[dict[str, Any]]:  # fmt: skip
    out: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        w = check_want(item, ev, today)
        if w is None or w["title"].lower() in seen_titles:
            continue
        seen_titles.add(w["title"].lower())
        out.append(w)
        if len(out) == MAX_WANTS:
            break
    used: set[str] = set()
    for n, w in enumerate(out, 1):
        wid = w.get("id")
        if not isinstance(wid, str) or not _ID.match(wid) or wid in used:
            wid = f"w{n}"
            while wid in used:
                wid += "x"
        used.add(wid)
        w["id"] = wid
    return out


def check_level(raw: Any) -> str | None:
    return raw if raw in LEVELS else None


def check_dropped(raw: Any, before: list[dict[str, Any]], after: list[dict[str, Any]],
                  ev: dict[str, dict[str, Any]]) -> list[dict[str, str]]:  # fmt: skip
    """Earlier recommendations that are gone: ``[{title, why}]``. The why is
    the model's when it passes the checks, else a plain fallback."""
    reasons: dict[str, str] = {}
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            why = clean(item.get("why"), DROPPED_WORDS)
            if why and not internal(why, ev) and grounded(why, [words_of(ev)] + _details(list(ev), ev, why)):
                reasons[item["id"]] = why.rstrip(".")
    kept_ids = {w["id"] for w in after}
    kept_titles = {w["title"].lower() for w in after}
    out = []
    for w in before:
        if w.get("id") in kept_ids or str(w.get("title", "")).lower() in kept_titles:
            continue
        out.append({"title": w["title"], "why": reasons.get(w["id"], "Not in the new reading")})
    return out


def check_question(raw: Any, ev: dict[str, dict[str, Any]], *, answers: list[str],
                   asked: list[str], pick: str,
                   pick_cites: list[str] | None = None) -> dict[str, Any] | None:  # fmt: skip
    """The next question, ``{about, text, cite, options: [{label, hands_over?}]}``,
    or None. ``answers``: earlier answers (the newest last); ``asked``: earlier
    question texts; ``pick``: the title of what they picked."""
    if not isinstance(raw, dict):
        return None
    about = raw.get("about") if raw.get("about") in ABOUTS else None
    text = clean(raw.get("text"), QUESTION_WORDS)
    if not about or not text or not text.endswith("?") or internal(text, ev):
        return None
    if text.lower() in {a.lower() for a in asked}:
        return None
    cite = raw.get("cite")
    extra = ("answer",) if answers else ()
    if not isinstance(cite, str) or _cites([cite], ev, extra) is None:
        # a question about what they picked rests on what the pick rests on;
        # a wrong id from the model is replaced, not a reason to ask nothing
        cite = next((c for c in pick_cites or [] if c in ev), "answer" if answers else None)
        if cite is None:
            return None
    sources = _details([cite], ev, text) + [_peek_text(ev[cite])] if cite in ev else []
    sources += answers + [pick, words_of(ev)]
    if not grounded(text, sources):
        return None
    options: list[dict[str, Any]] = []
    for o in raw.get("options") if isinstance(raw.get("options"), list) else []:
        # an option is the person's own answer: "I text them" is their voice
        label = clean(o.get("label") if isinstance(o, dict) else o, OPTION_WORDS,
                      own_voice=True).rstrip(".")
        if not label or label.lower() in {x["label"].lower() for x in options}:
            continue
        if internal(label, ev) or not grounded(label, sources):
            continue
        opt: dict[str, Any] = {"label": label[:1].upper() + label[1:]}
        if about == "decide" and isinstance(o, dict) and isinstance(o.get("hands_over"), list):
            kinds = [k for k in o["hands_over"] if k in KINDS]
            if len(kinds) != len(o["hands_over"]):
                continue  # a kind code does not know: the option is dropped
            opt["hands_over"] = sorted(set(kinds))
        options.append(opt)
    if len(options) < MIN_OPTIONS:
        return None
    return {"about": about, "text": text, "cite": cite, "options": options[:MAX_OPTIONS]}


def rests_on_left_out(cites: list[str], ev: dict[str, dict[str, Any]],
                      said: list[dict[str, Any]]) -> bool:  # fmt: skip
    """Whether anything cited rests on a piece of work the person said is not
    relevant. Code leaves those pieces out before a prompt is built; this
    holds whatever a model returns to the same rule (an id it should not
    know, a read begun before the person said so)."""
    from . import relevant  # noqa: PLC0415

    return bool(said) and any(relevant.any_left_out((ev.get(c) or {}).get("pieces"), said) for c in cites)


def keep_relevant(out: dict[str, Any], ev: dict[str, dict[str, Any]],
                  said: list[dict[str, Any]]) -> dict[str, Any]:  # fmt: skip
    """``out`` (``{who, wants}``) without a guess that cites anything resting
    on what the person left out (``rests_on_left_out``): dropped, not repaired."""
    if not said:
        return out
    who = out.get("who")
    if who and rests_on_left_out(list(who.get("cites") or []), ev, said):
        who = None
    wants = [w for w in out.get("wants") or [] if not rests_on_left_out(list(w.get("cites") or []), ev, said)]
    return {**out, "who": who, "wants": wants}


def clip_answer(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())[:ANSWER_CHARS]
