"""distill_ai — learn a chore from one of a person's own sessions (see ``agent``)."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import change, judge, revise, write

__all__ = ["change", "judge", "revise", "write"]
