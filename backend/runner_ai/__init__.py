"""runner_ai — generic executor for instruction tasks."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import run

__all__ = ["run"]
