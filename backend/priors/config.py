"""Tunables for the priors engine and compiler.

Read from the environment at call time (not import time) so tests and the
bench can change them with ``monkeypatch.setenv``:

* ``PRIORS_HALF_LIFE_DAYS`` (30) — recency weight halves every N days.
* ``PRIORS_MIN_SUPPORT`` (3) — decayed support a correction needs to become a
  derived field.
* ``PRIORS_MIN_RATIO`` (0.8) — support/total a correction needs.
* ``PRIORS_STALE_SUPPORT`` (1.5) — a derived, unconfirmed field whose decayed
  support falls below this goes ``stale``. Lower than MIN_SUPPORT on purpose
  (hysteresis): a field does not flicker stale the day after it was derived.
* ``PRIORS_DECAY_GRACE_DAYS`` (1) — evidence seen within this window counts
  fully (so the resolution that reaches 3 supports compiles at 3, not 2.99).
* ``PRIORS_EVIDENCE_CAP`` (20) — proposal ids kept per correction row.
* ``PRIORS_SKILL_CAP`` (12) — how-it-is-done skills kept per workspace; over
  it, the least supported goes.
* ``PRIORS_SKILL_MIN_RUNS`` (3) — runs that went through as first handed in
  before a kind of job gets a skill.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class PriorsConfig:
    half_life_days: float
    min_support: float
    min_ratio: float
    stale_support: float
    grace_days: float
    evidence_cap: int
    skill_cap: int = 12
    skill_min_runs: int = 3


def get() -> PriorsConfig:
    return PriorsConfig(
        half_life_days=max(_float("PRIORS_HALF_LIFE_DAYS", 30.0), 0.01),
        min_support=_float("PRIORS_MIN_SUPPORT", 3.0),
        min_ratio=_float("PRIORS_MIN_RATIO", 0.8),
        stale_support=_float("PRIORS_STALE_SUPPORT", 1.5),
        grace_days=max(_float("PRIORS_DECAY_GRACE_DAYS", 1.0), 0.0),
        evidence_cap=int(_float("PRIORS_EVIDENCE_CAP", 20)),
        skill_cap=max(int(_float("PRIORS_SKILL_CAP", 12)), 0),
        skill_min_runs=max(int(_float("PRIORS_SKILL_MIN_RUNS", 3)), 1),
    )
