"""The ONE definition of a proposal delta and of ``edited``.

Every caller (the feed, the engine's proposal row, the confirm door, the
bench) goes through ``compute(before, after)``. There is no second definition
anywhere — not in SQL, not in the client.

Semantics:

* dicts: changed keys only, recursively. ``{path: {"from": x, "to": y}}``. A key
  that is missing on one side and ``null`` on the other is NOT a change.
* lists: diffed as **sets** keyed by a stable key — for dict items the first of
  ``id`` / ``key`` / ``title`` / ``name`` that is present, else the item's
  canonical JSON. ``{path: {"added": [...], "removed": [...], "changed": [keys]}}``;
  the atomic changes inside a changed item appear under their own path, e.g.
  ``milestones[Media].tasks[Shrink clip].spec.args.height``.
  Pure reordering produces no entry, so ``edited`` is False. Items sharing a
  key compare as a multiset (identical items cancel first), so swapping two
  same-titled tasks is not an edit either.
* scalars: canonical JSON comparison (``720.0 == 720``; ``true != 1``).

``edited`` is simply ``bool(delta)``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

KEY_FIELDS = ("id", "key", "title", "name")
_BRACKETED = re.compile(r"\[(?:\\.|[^\]\\])*\]")


def _norm(v: Any) -> Any:
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return v


def canonical(v: Any) -> str:
    """Stable JSON text for comparisons and signatures."""
    return json.dumps(
        _norm(v), sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False
    )


def same(a: Any, b: Any) -> bool:
    return canonical(a) == canonical(b)


def item_key(item: Any) -> str:
    if isinstance(item, dict):
        for k in KEY_FIELDS:
            v = item.get(k)
            if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v) != "":
                return str(v)
    return canonical(item)


def _groups(items: list[Any]) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for it in items:
        out.setdefault(item_key(it), []).append(it)
    return out


def keyed(items: list[Any]) -> dict[str, Any]:
    """Items by stable key, in first-occurrence order. Duplicate keys get
    ``#2``, ``#3``… so nothing is silently collapsed."""
    out: dict[str, Any] = {}
    seen: dict[str, int] = {}
    for it in items:
        k = item_key(it)
        n = seen.get(k, 0) + 1
        seen[k] = n
        out[k if n == 1 else f"{k}#{n}"] = it
    return out


def _esc(key: str) -> str:
    return key.replace("\\", "\\\\").replace("]", "\\]")


def join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else str(key)


def index(path: str, key: str) -> str:
    return f"{path}[{_esc(key)}]"


def normalize_path(path: str) -> str:
    """``milestones[A].tasks[B].title`` → ``milestones[].tasks[].title``."""
    return _BRACKETED.sub("[]", path)


def diff(before: Any, after: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    _diff(before, after, "", out)
    return out


def _diff(a: Any, b: Any, path: str, out: dict[str, Any]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        keys = list(a.keys()) + [k for k in b.keys() if k not in a]
        for k in keys:
            p = join(path, str(k))
            av, bv = a.get(k), b.get(k)
            if av is None and bv is None:
                continue
            if k not in b or k not in a or av is None or bv is None:
                if not same(av, bv):
                    out[p] = {"from": av, "to": bv}
                continue
            _diff(av, bv, p, out)
        return
    if isinstance(a, list) and isinstance(b, list):
        ga, gb = _groups(a), _groups(b)
        entry: dict[str, Any] = {}
        added: list[Any] = []
        removed: list[Any] = []
        changed = []
        for k in list(ga) + [k for k in gb if k not in ga]:
            xa, xb = list(ga.get(k, [])), list(gb.get(k, []))
            if len(xa) > 1 or len(xb) > 1:
                # Same key more than once: a multiset. Identical items (by
                # canonical JSON) cancel out first, so swapping two same-titled
                # items is not an edit; what remains pairs up in order.
                rest = []
                for it in xb:
                    c = canonical(it)
                    m = next((i for i, x in enumerate(xa) if canonical(x) == c), None)
                    if m is None:
                        rest.append(it)
                    else:
                        xa.pop(m)
                xb = rest
            for n, (ia, ib) in enumerate(zip(xa, xb, strict=False)):
                key = k if n == 0 else f"{k}#{n + 1}"
                sub: dict[str, Any] = {}
                _diff(ia, ib, index(path, key), sub)
                if sub:
                    changed.append(key)
                    out.update(sub)
            added += xb[len(xa):]
            removed += xa[len(xb):]
        if added:
            entry["added"] = added
        if removed:
            entry["removed"] = removed
        if changed:
            entry["changed"] = changed
        if entry:
            out[path or "$"] = entry
        return
    if not same(a, b):
        out[path or "$"] = {"from": a, "to": b}


def compute(before: Any, after: Any | None) -> tuple[bool, dict[str, Any]]:
    """(edited, delta). ``after=None`` means "accepted as proposed"."""
    if after is None:
        return False, {}
    delta = diff(before, after)
    return bool(delta), delta


def atomic_changes(delta: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a delta into atomic changes: ``{path, op, from, to}`` with op in
    changed|added|removed. A list's ``changed`` keys are skipped — their inner
    changes already have their own paths."""
    out: list[dict[str, Any]] = []
    for path, entry in delta.items():
        if "from" in entry or "to" in entry:
            out.append({"path": path, "op": "changed", "from": entry.get("from"), "to": entry.get("to")})
            continue
        for item in entry.get("added", []):
            out.append({"path": path, "op": "added", "from": None, "to": item})
        for item in entry.get("removed", []):
            out.append({"path": path, "op": "removed", "from": item, "to": None})
    return out


def iter_tool_specs(payload: Any, path: str = "") -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Every ``{"tool": str, "args": dict}`` inside a payload, as
    ``(spec_path, tool, args)``. Paths use the same keys as ``diff`` so an arg's
    delta path is ``join(spec_path, "args") + "." + arg``."""
    if isinstance(payload, dict):
        if isinstance(payload.get("tool"), str) and isinstance(payload.get("args"), dict):
            yield path, payload["tool"], payload["args"]
        for k, v in payload.items():
            if isinstance(v, (dict, list)):
                yield from iter_tool_specs(v, join(path, str(k)))
    elif isinstance(payload, list):
        for k, item in keyed(payload).items():
            yield from iter_tool_specs(item, index(path, k))


def tool_args(payload: Any) -> dict[str, tuple[str, str, Any]]:
    """``{arg_path: (tool, arg, value)}`` for every tool arg in a payload."""
    out: dict[str, tuple[str, str, Any]] = {}
    for spec_path, tool, args in iter_tool_specs(payload):
        for arg, value in args.items():
            out[join(join(spec_path, "args"), str(arg))] = (tool, str(arg), value)
    return out
