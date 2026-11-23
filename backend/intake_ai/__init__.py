"""intake_ai — reads a person's own material (code makes the evidence), words
guesses about it that cite that evidence (checked by code), and asks one
question at a time about what they pick. See ``agent.py``; the evidence is
``evidence.py``, the checks ``check.py``."""

from .agent import APP, analyse, candidates, evidence_for, model_connected, next_question, read

__all__ = [
    "APP", "analyse", "candidates", "evidence_for", "model_connected", "next_question", "read",
]
