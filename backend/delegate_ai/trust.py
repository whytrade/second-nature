"""Earned trust, as pure functions (no DB).

Per scope (task kind × project) the reviewer is in one of three states:

| State | When |
|---|---|
| ``shadow`` | default; or ANY false accept in the last ``miss_window`` settled samples |
| ``earned`` | decayed samples ≥ ``min_samples`` AND decayed agreement ≥ ``min_agreement`` AND no false accept in the last ``miss_window`` |
| ``confirmed`` | no false accept in the window AND a person confirmed the prior "Let the reviewer handle <kind> reviews in <project>" |

A **settled sample** is a prediction a person's decision was compared with
(``actual`` set). ``agreed`` = predicted == actual (an escalation never
agrees: it is honest, but it is not the decision). A **false accept** is the
reviewer predicting/deciding accept where the person rejected, or reopened
what the reviewer accepted — the one mistake that drops trust immediately.
Only ``confirmed`` hands items over without a person asking.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

STATES = ("shadow", "earned", "confirmed")


@dataclass(frozen=True)
class Sample:
    predicted: str  # accept | reject | escalate
    actual: str | None  # accept | reject | reopened | None (not settled)
    age_days: float


@dataclass(frozen=True)
class Thresholds:
    min_samples: float = 10.0
    min_agreement: float = 0.9
    miss_window: int = 10
    window: int = 30
    half_life_days: float = 30.0
    grace_days: float = 1.0  # a sample this recent counts fully


@dataclass(frozen=True)
class Assessment:
    state: str
    agreement: float | None  # decayed; None with no settled samples
    samples: int  # settled samples considered (raw count)
    weight: float  # decayed sample weight
    misses: int  # false accepts in the last miss_window settled samples
    demoted: bool  # shadow BECAUSE of a recent false accept


def is_false_accept(s: Sample) -> bool:
    return s.predicted == "accept" and s.actual in ("reject", "reopened")


def agreed(s: Sample) -> bool:
    return s.actual is not None and s.predicted == s.actual


def weight(age_days: float, half_life_days: float, grace_days: float = 1.0) -> float:
    return 0.5 ** (max(age_days - grace_days, 0.0) / half_life_days)


def assess(
    samples: Sequence[Sample], *, prior_confirmed: bool, t: Thresholds = Thresholds()
) -> Assessment:
    """``samples`` newest first (any order is sorted by age)."""
    settled = sorted((s for s in samples if s.actual is not None), key=lambda s: s.age_days)
    settled = settled[: t.window]
    w = [weight(s.age_days, t.half_life_days, t.grace_days) for s in settled]
    total = sum(w)
    agreement = (sum(wi for wi, s in zip(w, settled, strict=True) if agreed(s)) / total
                 if total else None)  # fmt: skip
    misses = sum(1 for s in settled[: t.miss_window] if is_false_accept(s))
    if misses:
        state = "shadow"
    elif prior_confirmed:
        state = "confirmed"
    elif total >= t.min_samples and agreement is not None and agreement >= t.min_agreement:
        state = "earned"
    else:
        state = "shadow"
    return Assessment(
        state=state,
        agreement=round(agreement, 4) if agreement is not None else None,
        samples=len(settled),
        weight=round(total, 3),
        misses=misses,
        demoted=misses > 0,
    )


def overall(states: Sequence[str]) -> str:
    """The most advanced state any scope reached (for a one-word summary)."""
    best = 0
    for s in states:
        if s in STATES:
            best = max(best, STATES.index(s))
    return STATES[best]
