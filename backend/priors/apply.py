"""Hard priors on tool args — the one place a learned value reaches a tool.

Used wherever the system PROPOSES a task's args: the planner's plan and the
plan gate of any task (``backend/worker.py``). Only HARD priors
(``mode == "hard"``) touch args; soft priors are prompt context only. A prior
value the tool's input model rejects is dropped and the proposed value stays.

* ``confirmed_only=False`` (a person will see the proposal): the best value
  by trust then specificity — a derived value may shape a PROPOSAL, never
  pass a gate.
* ``confirmed_only=True`` (no person will see it: the gate was auto-passed by
  a confirmed prior): only values a person confirmed.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from .. import tools

log = logging.getLogger(__name__)


def _arg_errors(model, args: dict, arg: str) -> bool:
    """True when ``args`` fails the tool's input model ON ``arg`` (errors on
    other args — e.g. a required one left out — are not this prior's)."""
    try:
        model.model_validate(args)
    except ValidationError as e:
        return any(err.get("loc") and str(err["loc"][0]) == arg for err in e.errors())
    return False


def apply_hard(
    conn, tool: str, args: dict, scopes: list[tuple[str, str]], *, confirmed_only: bool = False
) -> tuple[dict, dict[str, Any]]:
    """(args with hard priors applied, {field_id: Resolved} of the priors used)."""
    from .. import priors  # noqa: PLC0415

    facet, _, short = tool.partition(".")
    try:
        model = tools.get(tool, conn).input_model
        props = model.model_json_schema().get("properties", {})
    except tools.ToolNotFound:
        model, props = None, {}
    used: dict[str, Any] = {}
    resolve = priors.resolve_confirmed if confirmed_only else priors.resolve
    for arg in sorted(set(props) | set(args)):
        r = resolve(conn, facet, f"{short}.{arg}", scopes)
        if r is None or r.value is None or r.mode != "hard":
            continue
        candidate = {**args, arg: r.value}
        if model is not None and _arg_errors(model, candidate, arg):
            log.info("prior %s.%s=%r invalid for %s; ignored", facet, arg, r.value, tool)
            continue
        args = candidate
        used[str(r.field_id)] = r
    return args, used
