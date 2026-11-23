"""Lenses: the same work, looked at another way.

A lens changes no work and adds no workflow. It reads two optional facts a
task may carry (when: ``on_day`` + a time range; where: ``place``, its own or
its milestone's) plus who it is assigned to, and lays the same tasks out
differently:

* ``list``: what exists without any of this; always there.
* ``schedule``: a week by day. There only when some task has a day.
* ``places``: grouped by place. There only when some task has a place.

A lens whose data does not exist is not offered (absent, never disabled).
Each project remembers the lens it was last looked at through
(``projects.lens``); the workspace remembers one for Home
(``tenants.settings.home_lens``). A remembered lens whose data has gone
falls back to the list.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from .. import db
from . import views

LENSES = ("list", "schedule", "places")
WEEK = 7
PLACES_LIMIT = 400
# finished work stays in its place group for this long after its day
PLACES_RECENT_DAYS = 7

_SCOPE = "t.status <> 'cancelled' AND p.status <> 'archived'"


def _in_project(project_id) -> tuple[str, dict]:
    if project_id is None:
        return "", {}
    return " AND t.project_id = %(lens_pid)s", {"lens_pid": project_id}


def available(conn, project_id=None) -> list[str]:
    """The lenses that have something to show, in order; ``list`` always."""
    scope, params = _in_project(project_id)
    row = db.query_one(
        conn,
        f"""
        SELECT coalesce(bool_or(t.on_day IS NOT NULL), false) AS schedule,
               coalesce(bool_or(coalesce(t.place, ms.place) IS NOT NULL), false) AS places
        FROM tasks t
        JOIN projects p ON p.id = t.project_id
        LEFT JOIN milestones ms ON ms.id = t.milestone_id
        WHERE {_SCOPE}{scope}
        """,
        params,
    )
    return ["list", *(k for k in ("schedule", "places") if row[k])]


def _home_lens(conn) -> str | None:
    row = db.query_one(conn, "SELECT settings FROM tenants WHERE id = %s", (conn.tenant_id,))
    return ((row or {}).get("settings") or {}).get("home_lens")


def choice(conn, *, project: dict | None = None) -> dict:
    """``{lens, lenses}`` for a project row, or for Home: what is offered and
    which one is in use (the remembered one while its data exists)."""
    offered = available(conn, project["id"] if project else None)
    kept = project.get("lens") if project else _home_lens(conn)
    return {"lens": kept if kept in offered else "list", "lenses": offered}


def remember(conn, lens: str, *, project_id=None) -> None:
    if lens not in LENSES:
        raise ValueError(f"unknown lens {lens!r}")
    if project_id is not None:
        if not db.execute(conn, "UPDATE projects SET lens = %s WHERE id = %s", (lens, project_id)):
            raise LookupError("project not found")
        return
    db.execute(
        conn,
        """
        UPDATE tenants SET settings = jsonb_set(
            coalesce(settings, '{}'::jsonb), '{home_lens}', to_jsonb(%s::text), true)
        WHERE id = %s
        """,
        (lens, conn.tenant_id),
    )


def schedule(conn, start: date, project_id=None) -> dict:
    """The week from ``start``: every task meant to happen on one of its seven
    days (cancelled ones left out), in day then time order. One query."""
    scope, params = _in_project(project_id)
    end = start + timedelta(days=WEEK - 1)
    rows = views.task_rows(
        conn,
        f"{_SCOPE} AND t.on_day BETWEEN %(lens_from)s AND %(lens_to)s{scope}",
        {**params, "lens_from": start, "lens_to": end},
        order="t.on_day, t.from_time NULLS LAST, t.created_at, t.seq",
    )
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "tasks": [views.task_view(r) for r in rows],
    }


def _place_key(place: str) -> str:
    """One group per address however it was typed ("Unit 5, Dock Road" and
    "unit 5 dock road" are the same place)."""
    return re.sub(r"[^\w]+", " ", place.casefold()).strip()


def places(conn, project_id=None) -> dict:
    """Work grouped by place: what is live there, what happened there in the
    last few days, who is on it, and how much is finished. One query."""
    scope, params = _in_project(project_id)
    rows = views.task_rows(
        conn,
        f"{_SCOPE} AND coalesce(t.place, ms.place) IS NOT NULL{scope}",
        params,
        order="t.on_day NULLS LAST, t.from_time NULLS LAST, t.created_at, t.seq",
        limit=PLACES_LIMIT,
    )
    recent = date.today() - timedelta(days=PLACES_RECENT_DAYS)
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(
            _place_key(r["at_place"]),
            {"place": "", "spelt": {}, "tasks": [], "people": [], "done": 0, "next": None},
        )
        spelt = r["at_place"].strip()
        g["spelt"][spelt] = g["spelt"].get(spelt, 0) + 1
        live = r["status"] != "done"
        if not live and not (r["on_day"] and r["on_day"] >= recent):
            g["done"] += 1  # finished and past: counted, not listed
            continue
        g["tasks"].append(views.task_view(r))
        if live and r["who_name"] and r["who_name"] not in g["people"]:
            g["people"].append(r["who_name"])
        if live and r["on_day"] and (g["next"] is None or r["on_day"] < g["next"]):
            g["next"] = r["on_day"]

    def order(g: dict):
        has_live = any(t["status"] != "done" for t in g["tasks"])
        return (not has_live, g["next"] or date.max, g["place"].casefold())

    for g in groups.values():
        # the spelling most of its work uses (the first of those on a tie)
        g["place"] = max(g.pop("spelt").items(), key=lambda kv: kv[1])[0]
    out = sorted(groups.values(), key=order)
    for g in out:
        g["next"] = g["next"].isoformat() if g["next"] else None
    return {"places": out}
