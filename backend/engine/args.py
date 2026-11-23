"""A tool step's args as a model wrote them, made usable before the call.

A planner (a model) writes a step's args. A small one names things where an
id is needed ("project_id": "Client B") or leaves the content it could not
know yet ("body": "[Draft content to be inserted here]"). Neither may reach a
person as a dead end:

* ``resolve``: an id field (``*_id``, typed as an id) holding a name is read
  as the one thing in this workspace with that key, name or ref — a project
  ("Client B" is the project named "Draft weekly update for Client B" when it
  is the only one whose name says so; else the step's own project), a task
  ("DWUCB-3"), a milestone of the step's project, a file by name. Not found:
  an optional field is left out; a required one stays as written (the call
  then fails its check). Every reading is returned so the run can say it.
* ``gaps``: string args that hold a gap left to fill. A step like that is not
  run as written: the worker does it from the person's files instead.

Lookups go through the caller's tenant connection: another workspace's
projects or tasks are never found.
"""

from __future__ import annotations

import re
import types
import typing
from typing import Any
from uuid import UUID

from .. import db

_REF = re.compile(r"^\s*([A-Za-z][A-Za-z0-9]{0,11})-(\d{1,6})\s*$")


def _is_uuid(v: Any) -> bool:
    try:
        UUID(str(v))
        return True
    except (TypeError, ValueError):
        return False


def id_fields(model) -> dict[str, bool]:
    """Input fields typed as an id → whether they may be left out."""
    out: dict[str, bool] = {}
    for name, f in getattr(model, "model_fields", {}).items():
        ann = f.annotation
        args = typing.get_args(ann) if typing.get_origin(ann) in (typing.Union, types.UnionType) else ()
        if ann is UUID or UUID in args:
            out[name] = (not f.is_required()) or type(None) in args
    return out


def _words(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


def _project(conn, value: str, task: dict) -> tuple[str | None, str]:
    rows = db.query(conn, "SELECT id, key, name, is_inbox FROM projects WHERE status = 'active'")
    said = _words(value)
    if not said:
        return None, ""
    exact = [r for r in rows if said in (_words(r["key"] or ""), _words(r["name"] or ""))]
    if len(exact) == 1:
        return str(exact[0]["id"]), exact[0]["name"]
    inside = [r for r in rows if re.search(rf"(?<![a-z0-9]){re.escape(said)}(?![a-z0-9])",
                                           _words(r["name"] or ""))]  # fmt: skip
    if len(inside) == 1:
        return str(inside[0]["id"]), inside[0]["name"]
    own = next((r for r in rows if r["id"] == task.get("project_id") and not r["is_inbox"]), None)
    if own is not None:
        # a step of this project naming something that is no project here: its own
        return str(own["id"]), own["name"]
    return None, ""


def _task(conn, value: str) -> tuple[str | None, str]:
    m = _REF.match(value)
    if not m:
        return None, ""
    row = db.query_one(
        conn,
        "SELECT t.id, t.title FROM tasks t JOIN projects p ON p.id = t.project_id"
        " WHERE upper(p.key) = upper(%s) AND t.seq = %s",
        (m.group(1), int(m.group(2))),
    )
    return (str(row["id"]), f"{m.group(1).upper()}-{m.group(2)}") if row else (None, "")


def _milestone(conn, value: str, task: dict) -> tuple[str | None, str]:
    if not task.get("project_id"):
        return None, ""
    rows = db.query(conn, "SELECT id, name FROM milestones WHERE project_id = %s",
                    (task["project_id"],))  # fmt: skip
    hit = [r for r in rows if _words(r["name"] or "") == _words(value)]
    return (str(hit[0]["id"]), hit[0]["name"]) if len(hit) == 1 else (None, "")


def _file(conn, value: str) -> tuple[str | None, str]:
    rows = db.query(
        conn,
        """
        SELECT id, title FROM artifacts
        WHERE NOT coalesce(meta ? 'gone_at', false)
          AND (lower(title) = lower(%s) OR lower(meta ->> 'relative_path') = lower(%s))
        ORDER BY updated_at DESC LIMIT 2
        """,
        (value.strip(), value.strip()),
    )
    return (str(rows[0]["id"]), rows[0]["title"]) if len(rows) == 1 else (None, "")


def _lookup(conn, field: str, value: str, task: dict) -> tuple[str | None, str]:
    if field.endswith("project_id"):
        return _project(conn, value, task)
    if field.endswith("task_id"):
        return _task(conn, value)
    if field.endswith("milestone_id"):
        return _milestone(conn, value, task)
    if field.endswith(("artifact_id", "file_id")):
        return _file(conn, value)
    return None, ""


def resolve(conn, model, args: dict, task: dict) -> tuple[dict, list[str]]:
    """``(args, readings)``: names in id fields read as ids (see the module
    docstring); ``readings`` say each one plainly ("Client B: Draft weekly
    update for Client B")."""
    if not isinstance(args, dict):
        return args, []
    out = dict(args)
    said: list[str] = []
    for name, optional in id_fields(model).items():
        v = out.get(name)
        if v is None or _is_uuid(v):
            continue
        if not isinstance(v, str) or not v.strip():
            if optional:
                out.pop(name, None)
            continue
        found, label = _lookup(conn, name, v, task)
        if found is not None:
            out[name] = found
            said.append(f"{v.strip()[:60]}: {label}"[:120])
        elif optional:
            out.pop(name, None)
            said.append(f"{v.strip()[:60]}: not found here, left out"[:120])
    return out, said


def gaps(args: Any) -> list[str]:
    """Gaps left to fill in a step's string args ("[Draft content to be
    inserted here]")."""
    from ..runner_ai.check import gap_marks  # noqa: PLC0415

    found: list[str] = []
    stack = [args]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, str):
            found += gap_marks(v)
    return found
