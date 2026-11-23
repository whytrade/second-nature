"""Reviewer tunables, read from the environment at call time (like
``backend/priors/config.py``) so tests and the eval can change them.

| Env | Default | Meaning |
|---|---|---|
| ``REVIEWER_SHADOW`` | 1 | predict on every human review/approve decision |
| ``REVIEWER_SHADOW_TIMEOUT`` | 8 | seconds the model may take for a shadow prediction |
| ``REVIEWER_MIN_SAMPLES`` | 10 | decayed settled samples a scope needs to be ``earned`` |
| ``REVIEWER_MIN_AGREEMENT`` | 0.9 | decayed agreement a scope needs to be ``earned`` |
| ``REVIEWER_MISS_WINDOW`` | 10 | a false accept in the last N settled samples → ``shadow`` |
| ``REVIEWER_WINDOW`` | 30 | settled samples per scope considered at all (newest first) |
| ``REVIEWER_HALF_LIFE_DAYS`` | 30 | a sample's weight halves every N days |
| ``REVIEWER_MARGIN`` | 0.08 | argmax must beat the runner-up by this, else escalate |
| ``REVIEWER_OWN_ANCHORS_MIN`` | 3 | owner notes per outcome before they join the anchors |
| ``REVIEWER_PROFILE_TOKENS`` | 400 | token budget of the owner's behaviour profile |
| ``EMBEDDING_MODEL`` | (off) | use the configured endpoint's embeddings for similarity |
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class ReviewerConfig:
    shadow: bool
    shadow_timeout: float
    min_samples: float
    min_agreement: float
    miss_window: int
    window: int
    half_life_days: float
    margin: float
    own_anchors_min: int
    profile_tokens: int
    embedding_model: str


def get() -> ReviewerConfig:
    return ReviewerConfig(
        shadow=os.environ.get("REVIEWER_SHADOW", "1").strip().lower() not in ("0", "false", "no"),
        shadow_timeout=max(_f("REVIEWER_SHADOW_TIMEOUT", 8.0), 1.0),
        min_samples=_f("REVIEWER_MIN_SAMPLES", 10.0),
        min_agreement=_f("REVIEWER_MIN_AGREEMENT", 0.9),
        miss_window=max(int(_f("REVIEWER_MISS_WINDOW", 10)), 1),
        window=max(int(_f("REVIEWER_WINDOW", 30)), 1),
        half_life_days=max(_f("REVIEWER_HALF_LIFE_DAYS", 30.0), 0.01),
        margin=max(_f("REVIEWER_MARGIN", 0.08), 0.0),
        own_anchors_min=max(int(_f("REVIEWER_OWN_ANCHORS_MIN", 3)), 1),
        profile_tokens=max(int(_f("REVIEWER_PROFILE_TOKENS", 400)), 50),
        embedding_model=os.environ.get("EMBEDDING_MODEL", "").strip(),
    )
