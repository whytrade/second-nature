"""The one ordering rule (backend/engine/order.py), over a row's facts alone."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from backend.engine import order
from backend.engine.order import Facts

TODAY = date(2026, 11, 27)
T0 = datetime(2026, 11, 20, 9, 0)


def at(h: int) -> datetime:
    return T0 + timedelta(hours=h)


def test_the_rule_in_full():
    rows = {
        "rest_new": Facts(at=at(5)),
        "rest_old": Facts(at=at(1)),
        "ahead_far": Facts(day=TODAY + timedelta(days=9), at=at(0)),
        "ahead_soon": Facts(day=TODAY + timedelta(days=2), at=at(6)),
        "asked_old": Facts(asked=True, at=at(2)),
        "asked_new": Facts(asked=True, at=at(8)),
        "silent": Facts(silent=True, at=at(0)),
        "question": Facts(holding=True, at=at(7)),
        "today": Facts(day=TODAY, at=at(0)),
        "late_1d": Facts(day=TODAY - timedelta(days=1), at=at(9)),
        "late_3d": Facts(day=TODAY - timedelta(days=3), at=at(9)),
        "urgent_new": Facts(urgent=True, at=at(9)),
        "urgent_old": Facts(urgent=True, day=TODAY + timedelta(days=5), at=at(3)),
    }
    got = order.ordered(rows, lambda k: rows[k], today=TODAY)
    assert got == [
        "urgent_old", "urgent_new",
        "late_3d", "late_1d", "today",
        "question", "silent",
        "asked_new", "asked_old",
        "ahead_soon", "ahead_far",
        "rest_old", "rest_new",
    ]  # fmt: skip


def test_urgency_beats_a_blocker_and_a_late_day_beats_a_question():
    blocker = Facts(holding=True, at=at(0))
    urgent = Facts(urgent=True, at=at(9))
    late = Facts(day=TODAY - timedelta(days=1), at=at(9))
    assert order.key(urgent, TODAY) < order.key(blocker, TODAY)
    assert order.key(late, TODAY) < order.key(blocker, TODAY)


def test_facts_of_the_view_shapes():
    live = {"status": "running", "urgent": True, "day": "2026-11-26", "stale": False,
            "created_at": "2026-11-20T09:00:00+00:00"}  # fmt: skip
    f = order.of_task(live)
    assert f.urgent and f.day == date(2026, 11, 26)
    # finished work is not ranked by urgency or day
    done = order.of_task({**live, "status": "done"})
    assert not done.urgent and done.day is None

    p = {"id": "p1", "kind": "question", "created_at": "2026-11-21T09:00:00+00:00",
         "task": {"id": "t1", "urgent": False, "day": None}}  # fmt: skip
    assert order.of_proposal(p).holding and not order.of_proposal(p).asked
    assert order.of_proposal({**p, "kind": "change"}, {"p1"}).asked
    stale = order.of_needs({"type": "stale", "task": live, "minutes_silent": 90})
    assert stale.silent and stale.urgent
    # a proposal with no task, or a day that is not a day, still sorts
    assert order.of_proposal({**p, "task": None}).day is None
    assert order.of_task({**live, "day": "soon"}).day is None
