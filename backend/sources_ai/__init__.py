"""sources_ai — picks which of a person's files a task rests on, from an index
(ids only, checked by code), when code's own choice is not confident."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import APP, model_connected, pick

__all__ = ["APP", "model_connected", "pick"]
