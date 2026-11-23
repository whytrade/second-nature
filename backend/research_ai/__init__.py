"""research_ai — turns fetched pages (or a task's instructions) into an insight proposal."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import run

__all__ = ["run"]
