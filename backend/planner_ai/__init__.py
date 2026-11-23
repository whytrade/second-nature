"""planner_ai — a project goal becomes one plan proposal."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import propose_plan, propose_plan_or_blocker

__all__ = ["propose_plan", "propose_plan_or_blocker"]
