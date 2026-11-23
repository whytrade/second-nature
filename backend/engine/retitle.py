"""Keep a task title true to its tool args.

A plan task titled "Transcode the clip to 1080p mp4" whose ``height`` became
720 (a person edited it, or a hard prior set it) must not keep saying 1080p.
``retitle`` rewrites only the tokens that name a value that changed; a title
that never mentioned the value is left alone. Pure functions, no DB.
"""

from __future__ import annotations

import re
from typing import Any


def _token(old: Any, new: Any) -> tuple[re.Pattern, str] | None:
    if isinstance(old, bool) or isinstance(new, bool):
        return None
    if isinstance(old, int) and isinstance(new, int):
        # 1080 → 720 also covers "1080p" (the suffix is kept)
        return re.compile(rf"(?<![\w.]){old}(p?)(?![\w.])"), rf"{new}\1"
    if isinstance(old, str) and isinstance(new, str) and old.strip() and new.strip():
        if len(old) > 40 or not re.fullmatch(r"[\w.+-]+", old):
            return None  # only short word-like values (formats, codecs, presets)
        return re.compile(rf"(?<![\w.]){re.escape(old)}(?![\w.])"), new.replace("\\", r"\\")
    return None


def retitle(title: str, before: dict | None, after: dict | None) -> str:
    """``title`` with every changed short arg value swapped for its new one."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return title
    out = title
    for arg, new in after.items():
        old = before.get(arg)
        if arg not in before or old == new:
            continue
        tok = _token(old, new)
        if tok is not None:
            out = tok[0].sub(tok[1], out)
    return out


def task_args(task: Any) -> tuple[str | None, dict]:
    """(tool, args) of a plan task dict, or (None, {})."""
    spec = task.get("spec") if isinstance(task, dict) else None
    if not isinstance(spec, dict) or not spec.get("tool"):
        return None, {}
    args = spec.get("args")
    return str(spec["tool"]), dict(args) if isinstance(args, dict) else {}


def plan_tasks(plan: Any) -> list[tuple[int, int, dict]]:
    """Every (milestone index, task index, task dict) of a plan payload."""
    out = []
    for mi, m in enumerate((plan or {}).get("milestones") or [] if isinstance(plan, dict) else []):
        if not isinstance(m, dict):
            continue
        for ti, t in enumerate(m.get("tasks") or []):
            if isinstance(t, dict):
                out.append((mi, ti, t))
    return out


def retitle_plan(original: Any, final: Any) -> dict[tuple[int, int], str]:
    """For each final task whose args changed vs the task at the same position
    of ``original`` (same tool) and whose title the person did NOT edit:
    ``{(mi, ti): new title}``."""
    before = {(mi, ti): t for mi, ti, t in plan_tasks(original)}
    out: dict[tuple[int, int], str] = {}
    for mi, ti, t in plan_tasks(final):
        o = before.get((mi, ti))
        if o is None:
            continue
        tool, args = task_args(t)
        otool, oargs = task_args(o)
        if tool is None or tool != otool or args == oargs:
            continue
        title = str(t.get("title") or "")
        if title != str(o.get("title") or ""):
            continue  # the person wrote their own title: theirs stands
        new = retitle(title, oargs, args)
        if new != title:
            out[(mi, ti)] = new
    return out


def explained_title(original_task: Any, final_task: Any) -> bool:
    """True when the final task's title differs from the original's ONLY as
    ``retitle`` would have rewritten it for the arg change — i.e. the title
    change is a consequence of an arg edit, not an edit of its own."""
    if not isinstance(original_task, dict) or not isinstance(final_task, dict):
        return False
    tool, args = task_args(final_task)
    otool, oargs = task_args(original_task)
    if tool is None or tool != otool:
        return False
    ot, ft = str(original_task.get("title") or ""), str(final_task.get("title") or "")
    return ot != ft and retitle(ot, oargs, args) == ft
