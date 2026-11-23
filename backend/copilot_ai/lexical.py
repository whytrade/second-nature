"""The deterministic matcher: what was said → which queue item, which act.

Plain lexical rules, no model. It is both the code fallback (the model is
down or answers garbage) and what the fake provider runs, so it must behave
like a plausible small model rather than an oracle: it only knows the words
said and the item lines it is shown.

* Segments: the utterance splits at sentence ends (``. ! ? ; …``) and new
  lines. A segment that names an item but no act carries the item to the next
  segment ("The bumper." "Fine.").
* Item: content-word overlap with the item's title, project, task ref, kind
  word and option labels, each word weighted 1/(items that have it), so a word
  every card shares ("film") counts for little. A task ref ("SLF-11") is
  decisive. Below ``MATCH_MIN`` → no item. Two items within ``TIE`` of each
  other → both come back as low-confidence candidates; it never picks one.
* "that one" / "this one" / "it" with no named item → the focused item; "same
  for the next" → the item after the last one decided, with the same act.
* Act: option label for a question → answer; "later"/"park it" → later;
  "don't care" → reject for scope/insight/risk, later for the rest; no/skip/
  not doing → reject; fine/ok/approved/cleared/go ahead → accept (a negated
  accept → reject; "not … yet" → later). An accept said to a question answers
  with its leaning, unsure.
* Note: the person's own words minus the parts that only point at the item or
  only state the act ("The music track — that's fine, it's the client's own
  track" → "it's the client's own track").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MATCH_MIN = 0.9
TIE = 0.8
NOTE_MAX = 200

ACTIONS = ("accept", "reject", "answer", "later", "hand_over", "none")


@dataclass
class Item:
    """One queue item as the router sees it (``short`` is its id in the prompt)."""

    id: str
    short: str
    kind: str
    title: str
    project: str = ""
    ref: str = ""
    options: list[dict] = field(default_factory=list)  # [{key, label}]
    acts: list[str] = field(default_factory=list)
    leaning: str | None = None
    review: bool = False  # a review/approve gate ("the review")


# --- words --------------------------------------------------------------------------

_SYN = {
    "license": "licence", "licensed": "licence", "licensing": "licence", "licenced": "licence",
    "subtitle": "caption", "subtitles": "caption", "captioning": "caption",
    "burnin": "burn", "burned": "burn", "burnt": "burn",
    "colour": "color", "grey": "gray", "localized": "localised", "localization": "localised",
    "localisation": "localised", "pod": "podcast", "site": "website", "web": "website",
    "vid": "video", "teaser": "teaser", "thumb": "thumbnail", "transcoded": "transcode",
}  # fmt: skip

STOP = set(
    """a an the this that these those it its it's is are was were be been being am to of for and
    or but in on at with just let lets let's us we i im i'm me my mine you your yours one ones
    thats that's so do does did doing done can could will would should shall about from as by
    all any some what which who whom whose now then there here them they their think really
    actually also well oh um uh er like yeah maybe get got make made want go going gonna
    please thing things stuff bit kind sort way right okay ok he she his her our ours very
    much more most into onto over under up down out off again once only own same other
    such than too s t don isnt wasnt arent aren't isn't hes shes theyre we're were we'll ill
    i'll ive i've""".split()
)

# Words that state an act; never evidence for WHICH item is meant.
DECISION = set(
    """fine ok okay approve approved approval accept accepted good great clear cleared ship go
    ahead yes yep yeah yup sure sounds looks no nope dont don't skip skipped not doing drop
    kill scrap dismiss reject rejected bin cancel later park parked tomorrow snooze snoozed
    care whatever matter doesnt doesn't bothered hand handover over reviewer delegate option
    first second third leave hold pass forget sorted unblock unblocked lgtm need needed
    correct wrong agree agreed keep yet send back""".split()
)

_PHATIC = re.compile(r"\bno (?:problem|worries|issue|issues|rush)\b")

_DEICTIC = re.compile(r"\b(that one|this one|that|this|it)\b")
_SAME_NEXT = re.compile(r"\bsame (?:for|with|goes for) (?:the )?next(?: one)?\b|\bnext one too\b")
_NEXT = re.compile(r"\b(?:the )?next one\b")

_HAND = re.compile(
    r"\b(hand (?:it |that |this )?(?:over|off)|let the reviewer|reviewer (?:can |should )?"
    r"(?:take|handle|do)|delegate (?:it|that|this))\b"
)
_LATER = re.compile(
    r"\b(later|park(?:ed)?|not now|tomorrow|next week|snooze|come back to"
    r"|leave (?:it|that|this) for now|hold off|not today)\b"
)
_DONT_CARE = re.compile(r"\b(don'?t care|do not care|doesn'?t matter|whatever|not bothered)\b")
_REJECT = re.compile(
    r"\b(no|nope|skip|not doing|don'?t do|drop (?:it|that|this)|kill (?:it|that|this)|scrap"
    r"|dismiss|reject|bin (?:it|that|this)|forget (?:it|that|this)|not needed|pass on"
    r"|we'?re not doing|send (?:\w+ ){0,3}back)\b"
)
_ACCEPT = re.compile(
    r"\b(fine|ok|okay|approve|approved|accept|clear|cleared|go ahead|ship it|looks good"
    r"|sounds good|good to go|all good|yes|yep|yeah|do it|keep (?:it|that)|that'?s right"
    r"|sorted|unblock|green ?light|go for it|lgtm|agreed|correct)\b"
)
_NEGATION = re.compile(r"\b(not|isn'?t|aren'?t|wasn'?t|never|don'?t|no longer|hasn'?t)\s+(?:\w+\s+){0,2}$")
_OPTION_REF = re.compile(r"\boption ([a-z])\b|\b(first|second|third|fourth) (?:option|one)\b")
_ORD = {"first": 0, "second": 1, "third": 2, "fourth": 3}
_SEGMENTS = re.compile(r"(?<=[.!?;…])\s+|\n+|\s*(?:\.\.\.|…)\s*")


def _norm_text(text: str) -> str:
    t = text.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"(?<=[a-z])[-–](?=[a-z])", " ", t)  # burn-in → burn in
    return t


def stem(w: str) -> str:
    w = _SYN.get(w, w)
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) > 4 and w.endswith("ed"):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    w = _SYN.get(w, w)
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


_DECISION_STEMS = DECISION | {stem(d.replace("'", "")) for d in DECISION}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", _norm_text(text))


def content(text: str, *, drop_decision: bool = True) -> set[str]:
    out = set()
    for w in words(text):
        bare = w.replace("'", "")
        if w in STOP or bare in STOP or (drop_decision and (w in DECISION or bare in DECISION)):
            continue
        if len(bare) < 2 and not bare.isdigit():
            continue
        out.add(stem(bare))
    return out


def _item_words(it: Item) -> tuple[set[str], set[str]]:
    main = content(f"{it.title} {it.project}") | {it.kind}
    if it.review:
        main.add("review")
    opts = set()
    for o in it.options:
        opts |= content(str(o.get("label", "")))
    return main, opts - main


# --- matching ------------------------------------------------------------------------


@dataclass
class _Scored:
    item: Item
    score: float


def _score(seg: str, items: list[Item], vocab: dict[str, tuple[set[str], set[str]]],
           df: dict[str, int]) -> list[_Scored]:  # fmt: skip
    toks = content(seg)
    low = _norm_text(seg)
    out = []
    for it in items:
        main, opts = vocab[it.id]
        s = sum(1.0 / df[t] for t in toks & main) + sum(0.6 / df[t] for t in toks & opts)
        if it.ref and re.search(rf"\b{re.escape(it.ref.lower())}\b", low):
            s += 3.0
        if s > 0:
            out.append(_Scored(it, s))
    out.sort(key=lambda x: -x.score)
    return out


def _option_for(seg: str, it: Item) -> str | None:
    if not it.options:
        return None
    low = _norm_text(seg)
    m = _OPTION_REF.search(low)
    if m:
        if m.group(1):
            key = m.group(1).upper()
            if any(str(o.get("key")).upper() == key for o in it.options):
                return next(str(o["key"]) for o in it.options if str(o.get("key")).upper() == key)
        elif m.group(2) and _ORD[m.group(2)] < len(it.options):
            return str(it.options[_ORD[m.group(2)]]["key"])
    toks = content(seg, drop_decision=False)
    labels = {str(o["key"]): content(str(o.get("label", "")), drop_decision=False)
              for o in it.options}  # fmt: skip
    best, best_s = None, 0.0
    for o in it.options:
        full = labels[str(o["key"])]
        others = set().union(*(v for k, v in labels.items() if k != str(o["key"])))
        # the words that tell this option apart from the others
        ow = (full - others) or full
        if not ow:
            continue
        s = len(toks & ow) / len(ow)
        if s > best_s:
            best, best_s = str(o["key"]), s
    # "both" means the option called Both, not two options
    return best if best_s >= 0.5 else None


def _act(seg: str, it: Item) -> tuple[str | None, str | None, float]:
    """(action, option key, act confidence) for a segment about ``it``."""
    low = _PHATIC.sub(" ", _norm_text(seg))
    if it.kind == "question":
        opt = _option_for(seg, it)
        if opt is not None:
            return "answer", opt, 0.9
    if _HAND.search(low):
        return "hand_over", None, 0.85
    if _DONT_CARE.search(low):
        if it.kind in ("scope", "insight", "risk"):
            return "reject", None, 0.8
        return "later", None, 0.75
    if _LATER.search(low):
        return "later", None, 0.85
    if _REJECT.search(low):
        return "reject", None, 0.8
    m = _ACCEPT.search(low)
    if m:
        if _NEGATION.search(low[: m.start()]):
            return ("later", None, 0.6) if re.search(r"\byet\b", low) else ("reject", None, 0.7)
        if it.kind == "question":
            return ("answer", it.leaning, 0.5) if it.leaning else (None, None, 0.0)
        return "accept", None, 0.85
    return None, None, 0.0


def _note(seg: str, it: Item, vocab: dict[str, tuple[set[str], set[str]]]) -> str:
    """The person's reason in their words: clauses that neither only point at
    the item nor only state the act."""
    main, opts = vocab[it.id]
    keep = []
    for clause in re.split(r"\s*[,:;—–]\s*|\s+-\s+", seg):
        c = clause.strip(" .!?…\"'")
        if not c:
            continue
        toks = content(c, drop_decision=False)
        rest = {t for t in toks if t not in main and t not in opts and t not in _DECISION_STEMS}
        if rest:
            keep.append(c)
    note = ", ".join(keep)
    return note[:NOTE_MAX]


def segments(utterance: str) -> list[str]:
    return [s.strip() for s in _SEGMENTS.split(utterance or "") if s and s.strip(" .,;")]


def match(
    utterance: str,
    items: list[Item],
    *,
    focus: str | None = None,
    history: list[dict] | None = None,
) -> list[dict]:
    """Intents (``id`` = the item's full id) for an utterance; [] when nothing
    in it decides anything about these items."""
    if not items:
        return []
    vocab = {it.id: _item_words(it) for it in items}
    df: dict[str, int] = {}
    for main, opts in vocab.values():
        for t in main | opts:
            df[t] = df.get(t, 0) + 1
    by_id = {it.id: it for it in items}
    order = [it.id for it in items]
    used: set[str] = set()
    out: list[dict] = []
    last = next((h for h in reversed(history or []) if h.get("proposal_id")), None)
    carry: Item | None = None

    def emit(it: Item, action: str, option: str | None, conf: float, seg: str, *,
             ambiguous: bool = False, note: str | None = None) -> None:  # fmt: skip
        nonlocal last
        if action not in it.acts:
            return
        if action == "answer" and not option:
            return
        out.append({
            "id": it.id, "action": action, "option": option,
            "destination": "not_doing" if (action == "reject" and it.kind == "scope") else None,
            "note": _note(seg, it, vocab) if note is None else note,
            "confidence": round(min(conf, 0.45) if ambiguous else conf, 2),
            "heard": seg.strip()[:NOTE_MAX], "ambiguous": ambiguous,
        })  # fmt: skip
        used.add(it.id)
        last = {"proposal_id": it.id, "action": action, "option": option}

    for seg in segments(utterance):
        low = _norm_text(seg)
        scored = _score(seg, items, vocab, df)
        top = scored[0] if scored and scored[0].score >= MATCH_MIN else None
        second = top and len(scored) > 1 and scored[1].score >= MATCH_MIN
        halves = re.split(r"\band\b", seg, maxsplit=1)
        if second and len(halves) == 2:
            # Two items in one breath ("the bumper and the cutdowns are fine")?
            if True:
                a = _score(halves[0], items, vocab, df)
                b = _score(halves[1], items, vocab, df)
                if (a and b and a[0].score >= MATCH_MIN and b[0].score >= MATCH_MIN
                        and a[0].item.id != b[0].item.id):  # fmt: skip
                    for it_ in (a[0].item, b[0].item):
                        act, opt, c = _act(seg, it_)
                        if act:
                            emit(it_, act, opt, min(0.85, c), seg)
                    carry = None
                    continue
        if second and scored[1].score >= TIE * top.score:
            # Two items fit about equally: candidates, never a pick.
            for cand in scored[:2]:
                act, opt, c = _act(seg, cand.item)
                if act:
                    emit(cand.item, act, opt, c, seg, ambiguous=True)
            carry = None
            continue
        if top is not None:
            act, opt, c = _act(seg, top.item)
            if act:
                conf = min(0.95, 0.45 + 0.25 * top.score) * (0.5 + c / 2)
                emit(top.item, act, opt, max(conf, 0.3), seg)
                carry = None
            else:
                carry = top.item  # named, decided in the next breath
            continue
        # No item named: the carried one, "same for the next", or "that one".
        target, conf = None, 0.0
        if carry is not None:
            target, conf = carry, 0.75
        elif _SAME_NEXT.search(low) and last and last.get("proposal_id") in by_id:
            i = order.index(last["proposal_id"])
            nxt = next((order[j] for j in range(i + 1, len(order)) if order[j] not in used), None)
            if nxt:
                it = by_id[nxt]
                act = last.get("action")
                if act == "answer":
                    act = None
                if act and act in it.acts:
                    emit(it, act, None, 0.6, seg, note="")
            carry = None
            continue
        elif _NEXT.search(low) and last and last.get("proposal_id") in by_id:
            i = order.index(last["proposal_id"])
            nxt = next((order[j] for j in range(i + 1, len(order)) if order[j] not in used), None)
            target, conf = (by_id[nxt], 0.6) if nxt else (None, 0.0)
        elif _DEICTIC.search(low) and focus in by_id:
            if focus not in used:
                target, conf = by_id[focus], 0.7
            else:  # "that one" again, the focused one already decided: unsure which
                i = order.index(focus)
                nxt = next((order[j] for j in range(i + 1, len(order)) if order[j] not in used), None)
                target, conf = (by_id[nxt], 0.45) if nxt else (None, 0.0)
        elif focus in by_id and focus not in used and len(words(seg)) <= 6:
            # a short act said with nothing named ("later", "send it back") is about the
            # item the person has in hand
            target, conf = by_id[focus], 0.7
        if target is not None:
            act, opt, c = _act(seg, target)
            if act:
                emit(target, act, opt, conf * (0.6 + c / 2.5), seg)
                carry = None
    return out
