"""The one ordering rule for lists of work (Home's Needs you and In flight, a
project's Needs you and In flight). Pure: it reads a row's facts, nothing else.

1. a person marked it urgent (``tasks.urgent``);
2. its day is past (most late first), then today;
3. a blocker or question holding a task up, then a silent task;
4. a result the person asked for, still new: newest first;
5. a day still ahead: soonest first;
6. the rest: oldest first.

Ties keep the order they came in by (oldest first, newest for 4). Each view
item already carries the facts it was placed by (``urgent``, ``day``, its kind,
``stale``), so a row can say why it sits where it does.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, TypeVar

T = TypeVar("T")
HOLDING_KINDS = ("blocker", "question")


@dataclass(frozen=True)
class Facts:
    urgent: bool = False
    day: date | None = None
    holding: bool = False  # a blocker or question holding a task up
    silent: bool = False  # a live task that has gone quiet
    asked: bool = False  # a result a person asked for, still new
    at: datetime | str | None = None  # when it came


def _ts(at: datetime | str | None) -> float:
    if at is None:
        return 0.0
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at)
        except ValueError:
            return 0.0
    return at.timestamp()


def _day(v: date | str | None) -> date | None:
    if v is None or isinstance(v, date):
        return v
    try:
        return date.fromisoformat(v)
    except ValueError:
        return None


def key(f: Facts, today: date) -> tuple[int, int, float]:
    """The sort key of one row: (place in the rule, day, time)."""
    t = _ts(f.at)
    if f.urgent:
        return (0, 0, t)
    if f.day is not None and f.day <= today:
        return (1, f.day.toordinal(), t)
    if f.holding or f.silent:
        return (2, 0 if f.holding else 1, t)
    if f.asked:
        return (3, 0, -t)
    if f.day is not None:
        return (4, f.day.toordinal(), t)
    return (5, 0, t)


def ordered(items: Iterable[T], facts: Callable[[T], Facts], today: date | None = None) -> list[T]:
    today = today or date.today()
    return sorted(items, key=lambda x: key(facts(x), today))


# --- facts of the view shapes (engine/views.py) ----------------------------------------


def of_task(t: dict[str, Any]) -> Facts:
    """A task view (``views.task_view``). Finished work is not ranked by its day."""
    live = t.get("status") not in ("done", "cancelled")
    return Facts(
        urgent=live and bool(t.get("urgent")),
        day=_day(t.get("day")) if live else None,
        silent=live and bool(t.get("stale")),
        at=t.get("created_at"),
    )


def of_proposal(p: dict[str, Any], asked: Collection[str] = ()) -> Facts:
    """A pending proposal view: its task's urgency and day, its own kind and time."""
    task = p.get("task") or {}
    return Facts(
        urgent=bool(task.get("urgent")),
        day=_day(task.get("day")),
        holding=p.get("kind") in HOLDING_KINDS,
        asked=p.get("id") in asked,
        at=p.get("created_at"),
    )


def of_needs(item: dict[str, Any], asked: Collection[str] = ()) -> Facts:
    """One Needs you item: ``{"type": "proposal", ...}`` or ``{"type": "stale", ...}``."""
    if item.get("type") == "stale":
        return of_task({**item["task"], "stale": True})
    return of_proposal(item["proposal"], asked)
