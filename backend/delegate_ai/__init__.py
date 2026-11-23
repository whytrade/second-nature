"""delegate_ai — the reviewer: free-text review in the owner's voice → SSR
mapping → decision (see ``agent.py``, ``ssr.py``, ``trust.py``)."""

from . import fake  # noqa: F401 — registers the deterministic fake handler
from .agent import review

__all__ = ["review"]
