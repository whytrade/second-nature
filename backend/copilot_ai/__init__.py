"""copilot_ai — talk to the queue: a small, fast model routes what a person
says about the items on screen to decisions; code validates every intent and
decides what may commit on its own. It writes nothing; the client commits
through the resolve door (``decided_via='voice'``)."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import route

__all__ = ["route"]
