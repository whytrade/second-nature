"""A pasted API key → whose key it is, the models it can use, and the one to
start on. Every rule is data beside the provider list
(``routers.connections``: each tile's ``keys``, ``list`` and ``pick``, and
``MODEL_SKIP``); this module only applies it and names no one.

* **Whose** (``recognise``): a tile whose ``keys.sure`` pattern matches is the
  answer by shape alone. Otherwise the candidates are the tiles whose
  ``keys.maybe`` matches (every tile with ``keys`` when none does: formats
  change), and each candidate's own model list is asked with the key, server
  side, in parallel (at most ``MAX_TRIES``); the first, in list order with the
  person's hint first, whose answer shows it knew the key is the answer. A
  tile whose list answers without a key (``list.public``) is never tried: its
  answer proves nothing. The key only ever goes to a tile's own ``base_url``,
  never to an address from the browser, and is never returned or logged.
* **What it can use** (``fetch``): ``GET <base_url>/models`` with the tile's
  own auth header; entries that are not chat models (``MODEL_SKIP``,
  ``pick.skip``, a listed output that is not text) are dropped.
* **Which** (``rank``): ``pick.families`` are patterns, strongest first.
  Within a family: the provider's own ``latest`` alias, then stable before
  preview, then the highest version, then undated before a dated snapshot,
  then the newest ``created``. ``recommended`` is the best of the first family
  present (no family present: the newest listed); ``choices`` the best of each
  family, a handful. Nothing listed: the tile's own ``models``, ranked the
  same way.
* **Why not** (``reason``): one plain cause for a provider's answer —
  ok · wrong_key · no_credit · busy · no_model · down · unreachable · other.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from typing import Any

import httpx

LIST_TIMEOUT = 8.0
MAX_TRIES = 4
MAX_ROWS = 3000
CHOICES = 5
# The provider knew the key (it may still have no credit, or be busy).
KNOWN = ("ok", "no_credit", "busy")
# What a key looks like at all: one token, no spaces. Anything else is never sent.
KEY_SHAPE = re.compile(r"[A-Za-z0-9._~+/=:-]{8,400}")

_CREDIT = ("credit", "balance", "billing", "quota", "insufficient", "payment")
_KEYWORDS = ("api key", "api_key", "x-api-key", "invalid key", "authentication", "unauthorized")
_DATED = re.compile(r"(?:-\d{4}-\d{2}-\d{2}|-\d{8}|-\d{2}-\d{2}|-\d{3,4})$")
_VERSION = re.compile(r"(\d+)(?:[.-](\d{1,2})(?!\d))?")
_LATEST = re.compile(r"(?:^|[-_/~])latest$", re.I)
_UNSTABLE = re.compile(r"(?:^|[-_.:])(?:preview|exp|experimental|beta|alpha)(?:$|[-_.:\d])", re.I)


@lru_cache(maxsize=256)
def _rx(patterns: tuple[str, ...]) -> tuple[re.Pattern, ...]:
    return tuple(re.compile(p, re.I) for p in patterns)


def _any(patterns, text: str) -> bool:
    return any(r.search(text) for r in _rx(tuple(patterns or ())))


# --- why not ----------------------------------------------------------------------


def reason(status: int | None, message: str = "") -> str:
    """One plain cause for a provider's answer (``None``: it did not answer)."""
    m = (message or "").lower()
    if status is None:
        return "unreachable"
    if 200 <= status < 300:
        return "ok"
    if status == 401:
        return "wrong_key"
    if status == 402:
        return "no_credit"
    if status == 403:
        return "no_model" if "model" in m else "wrong_key"
    if status == 404:
        return "no_model"
    if status == 429:
        return "no_credit" if any(w in m for w in _CREDIT) else "busy"
    if status >= 500:
        return "down"
    if any(w in m for w in _CREDIT):
        return "no_credit"
    if any(w in m for w in _KEYWORDS):
        return "wrong_key"
    if "model" in m:
        return "no_model"
    return "other"


def _message(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:300]
    if isinstance(body, list) and body:
        body = body[0]
    if not isinstance(body, dict):
        return ""
    err = body.get("error", body)
    if isinstance(err, dict):
        return str(err.get("message") or "")[:300]
    return str(err or body.get("message") or "")[:300]


# --- what it can use --------------------------------------------------------------


def _created(x: dict) -> int:
    v = x.get("created")
    if isinstance(v, int | float) and not isinstance(v, bool):
        return int(v)
    v = x.get("created_at")
    if isinstance(v, str) and v:
        try:
            return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return 0
    return 0


def _text_out(x: dict) -> bool:
    """False only when the entry says its output is not text."""
    arch = x.get("architecture")
    if not isinstance(arch, dict):
        return True
    outs = arch.get("output_modalities")
    if isinstance(outs, list) and outs:
        return "text" in outs
    mod = arch.get("modality")
    if isinstance(mod, str) and "->" in mod:
        return "text" in mod.split("->", 1)[1]
    return True


def rows_of(tile: dict, data: Any, skip: list[str] | tuple[str, ...] = ()) -> list[dict]:
    """``[{id, name?, created}]`` from a model list's answer, chat models only."""
    items = data.get("data", data.get("models")) if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    strip = ((tile.get("list") or {}).get("strip")) or ""
    drop = tuple(skip) + tuple((tile.get("pick") or {}).get("skip") or ())
    out: list[dict] = []
    seen: set[str] = set()
    for x in items[:MAX_ROWS]:
        if not isinstance(x, dict):
            continue
        raw = str(x.get("id") or x.get("name") or "").strip()
        mid = raw[len(strip):] if strip and raw.startswith(strip) else raw
        if not mid or len(mid) > 200 or mid in seen or _any(drop, mid) or not _text_out(x):
            continue
        seen.add(mid)
        name = x.get("display_name") or x.get("displayName") or x.get("name")
        name = str(name).strip()[:120] if name else ""
        row: dict = {"id": mid, "created": _created(x)}
        if name and name not in (raw, mid):
            row["name"] = name
        out.append(row)
    return out


def fetch(tile: dict, key: str, *, transport: httpx.BaseTransport | None = None,
          skip: list[str] | tuple[str, ...] = ()) -> tuple[str, list[dict]]:  # fmt: skip
    """``(reason, rows)``: what the tile's own endpoint lists for this key. Never raises."""
    conf = tile.get("list") or {}
    headers = {str(k): str(v) for k, v in (conf.get("headers") or {}).items()}
    if key:
        if conf.get("auth") == "x-api-key":
            headers["x-api-key"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
    url = tile["base_url"].rstrip("/") + "/models"
    try:
        with httpx.Client(transport=transport, timeout=LIST_TIMEOUT, follow_redirects=False) as c:
            r = c.get(url, headers=headers, params=conf.get("query") or None)
    except httpx.HTTPError:
        return "unreachable", []
    if r.status_code != 200:
        why = reason(r.status_code, _message(r))
        return ("other" if why == "no_model" else why), []  # a 404 here: it lists nothing
    try:
        return "ok", rows_of(tile, r.json(), skip)
    except ValueError:
        return "other", []


# --- which ------------------------------------------------------------------------


def _version(mid: str) -> tuple[int, int]:
    tail = mid.rsplit("/", 1)[-1]
    while (m := _DATED.search(tail)) and m.start() > 0:
        tail = tail[: m.start()]
    v = _VERSION.search(tail)
    return (int(v.group(1)), int(v.group(2) or 0)) if v else (0, 0)


def _order(row: dict) -> tuple:
    mid = row["id"]
    return (
        not _LATEST.search(mid),
        bool(_UNSTABLE.search(mid)),
        tuple(-n for n in _version(mid)),
        bool(_DATED.search(mid.rsplit("/", 1)[-1])),
        -int(row.get("created") or 0),
        len(mid),
        mid,
    )


def rank(tile: dict, rows: list[dict]) -> dict:
    """``{models, choices, recommended}``: the family members first, strongest
    first; then the rest by name. ``models`` rows are ``{id, name?}``."""
    fams = _rx(tuple((tile.get("pick") or {}).get("families") or ()))

    def family(mid: str) -> int:
        return next((i for i, r in enumerate(fams) if r.search(mid)), len(fams))

    inside = sorted((r for r in rows if family(r["id"]) < len(fams)),
                    key=lambda r: (family(r["id"]), _order(r)))  # fmt: skip
    rest = sorted((r for r in rows if family(r["id"]) == len(fams)),
                  key=lambda r: (r.get("name") or r["id"]).lower())  # fmt: skip
    choices: list[str] = []
    for r in inside:
        if family(r["id"]) not in (family(c) for c in choices):
            choices.append(r["id"])
    choices = choices[:CHOICES]
    if choices:
        recommended = choices[0]
    elif rest:
        recommended = max(rest, key=lambda r: (int(r.get("created") or 0), r["id"]))["id"]
    else:
        recommended = ""
    models = [{k: v for k, v in r.items() if k in ("id", "name")} for r in inside + rest]
    return {"models": models, "choices": choices, "recommended": recommended}


def answer(tile: dict, how: str | None, why: str, rows: list[dict]) -> dict:
    """The answer for one tile: its live list when it gave one; otherwise nothing
    (a named provider lists no names of its own: they go stale)."""
    listed = why == "ok" and bool(rows)
    if not listed:
        rows = [{"id": m} for m in tile.get("models") or []]
    return {"provider": tile["key"], "how": how, "problem": None if why == "ok" else why,
            "listed": listed, **rank(tile, rows)}  # fmt: skip


def nobody(problem: str) -> dict:
    return {"provider": None, "how": None, "problem": problem, "listed": False,
            "models": [], "choices": [], "recommended": ""}  # fmt: skip


# --- whose ------------------------------------------------------------------------


def candidates(key: str, tiles: list[dict], hint: str | None = None) -> tuple[str, list[dict]]:
    """``("shape", [tile])`` when the key's shape settles it; else ``("tried",
    tiles to ask)``, the hint first."""
    tiles = [t for t in tiles if t.get("keys")]
    sure = [t for t in tiles if _any(t["keys"].get("sure"), key)]
    if len(sure) == 1:
        return "shape", sure
    # A key of no known shape is a secret of unknown origin: it is sent nowhere
    # unless the person named a provider, and then only to that one.
    maybe = (sure or [t for t in tiles if _any(t["keys"].get("maybe"), key)]
             or [t for t in tiles if t["key"] == hint])  # fmt: skip
    maybe = sorted(maybe, key=lambda t: t["key"] != hint)
    return "tried", [t for t in maybe if not (t.get("list") or {}).get("public")][:MAX_TRIES]


def recognise(key: str, tiles: list[dict], *, hint: str | None = None,
              transport: httpx.BaseTransport | None = None, offline: bool = False,
              skip: list[str] | tuple[str, ...] = ()) -> dict:  # fmt: skip
    """Whose key this is, what it can use and the model to start on. ``offline``:
    nothing is sent (every provider counts as unreachable)."""
    if not KEY_SHAPE.fullmatch(key):
        return nobody("not_a_key")
    how, found = candidates(key, tiles, hint)
    if not found:
        return nobody("unknown_key")

    def ask(t: dict) -> tuple[str, list[dict]]:
        return ("unreachable", []) if offline else fetch(t, key, transport=transport, skip=skip)

    if len(found) == 1:
        results = [ask(found[0])]
    else:
        with ThreadPoolExecutor(max_workers=len(found), thread_name_prefix="sn-key") as ex:
            results = list(ex.map(ask, found))
    for t, (why, rows) in zip(found, results, strict=True):
        if why in KNOWN:
            return answer(t, how, why, rows)
    if how == "shape":  # its shape says whose it is: say why it did not answer
        return answer(found[0], how, results[0][0], [])
    if all(w == "unreachable" for w, _ in results):
        return answer(found[0], how, "unreachable", []) if len(found) == 1 else nobody("unreachable")
    return nobody("unknown_key")  # tried and turned down: never name a guess
