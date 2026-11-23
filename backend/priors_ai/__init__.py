"""priors_ai — the priors compiler (one folder per AI app: ``agent.py``,
``prompt/``, ``fake.py``). Entry points: ``compile`` and ``maybe_compile``."""

from __future__ import annotations

from .agent import compile, maybe_compile  # noqa: A004

__all__ = ["compile", "maybe_compile"]
