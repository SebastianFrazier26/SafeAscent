"""Conditions multiplier (CM) rules, proposal rules-v1-proposal (spec 2026-12-22 §1). Pure and vectorized
over cell-days: no DB, no network. Every multiplier is a placeholder until C3's case-crossover estimates;
the thresholds cite their source in the spec's rules table. Change RULES_VERSION with any number.

Missing is never zero: inputs are NaN when unknown, a NaN comparison is False, so a rule without its
inputs contributes 1.0. Rules only raise (owner question Q4); the product is capped at CM_MAX."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]

RULES_VERSION: Final = "rules-v1-proposal"
CM_MAX: Final = 3.0
ROCK_GROUPS: Final = frozenset({"sport", "trad", "rock"})
MOUNTAIN_GROUPS: Final = frozenset({"alpine", "ice", "mixed"})
THUNDER_CODES: Final = (95, 96, 99)

# Bit order is part of the stored rule_mask: append only, never reorder.
RULE_BITS: Final[dict[str, int]] = {
    "thunderstorm": 0, "wet_rock": 1, "wet_sandstone": 2, "new_snow": 3, "snow_on_rock": 4,
    "freeze_thaw": 5, "warm_ice": 6, "heat": 7, "cold": 8, "wind": 9,
}


@dataclass(frozen=True)
class DayWeather:
    """One value per cell-day; NaN where the forecast has no value. `*_prev` are the day before."""

    tmax: F64
    tmin: F64
    rain: F64
    snow: F64
    gust: F64
    code: F64
    prob: F64
    rain_prev: F64
    snow_prev: F64

    def __post_init__(self) -> None:
        n = self.tmax.shape
        for name in ("tmin", "rain", "snow", "gust", "code", "prob", "rain_prev", "snow_prev"):
            if getattr(self, name).shape != n:
                raise ValueError(f"{name} shape differs from tmax")


@dataclass(frozen=True)
class RuleResult:
    cm: F64
    mask: NDArray[np.int16]


def _tier(value: F64, thresholds: tuple[float, ...], mults: tuple[float, ...]) -> F64:
    out = np.ones_like(value)
    for th, m in zip(thresholds, mults):
        out = np.where(value >= th, m, out)
    return out


def _likely(m: F64, prob: F64) -> F64:
    """Expected multiplier 1 + p(m - 1) when a probability exists; the full m when it does not."""
    p = np.where(np.isnan(prob), 1.0, np.clip(prob / 100.0, 0.0, 1.0))
    return np.asarray(1.0 + p * (m - 1.0), dtype=np.float64)


def _sum2(a: F64, b: F64) -> F64:
    # With one day missing the known day is a lower bound on the 48-hour total: enough to fire a rule,
    # never enough to rule it out. Both missing stays NaN (unknown), not 0.
    both = np.isnan(a) & np.isnan(b)
    return np.where(both, np.nan, np.where(np.isnan(a), 0.0, a) + np.where(np.isnan(b), 0.0, b))


def apply_rules(w: DayWeather, group: str, sandstone: NDArray[np.bool_] | None = None) -> RuleResult:
    if group not in ROCK_GROUPS | MOUNTAIN_GROUPS:
        raise ValueError(f"no rules for type group {group!r}")
    rock = group in ROCK_GROUPS
    n = w.tmax.shape
    one = np.ones(n)
    factors: dict[str, F64] = {}

    thunder = np.isin(w.code, THUNDER_CODES)
    factors["thunderstorm"] = _likely(np.where(thunder, 1.5 if rock else 1.8, 1.0), w.prob)
    if rock:
        factors["wet_rock"] = _likely(_tier(w.rain, (2.0, 10.0), (1.2, 1.4)), w.prob)
        if sandstone is not None:
            if sandstone.shape != n:
                raise ValueError("sandstone shape differs from the weather arrays")
            wet48 = _sum2(w.rain_prev, w.rain) >= 5.0
            factors["wet_sandstone"] = _likely(np.where(sandstone & wet48, 1.3, 1.0), w.prob)
        factors["snow_on_rock"] = _likely(np.where(w.snow >= 2.0, 1.2, 1.0), w.prob)
        factors["heat"] = np.where(w.tmax >= 32.0, 1.1, 1.0)
        factors["wind"] = _tier(w.gust, (15.0, 20.0), (1.1, 1.25))
    else:
        factors["new_snow"] = _likely(_tier(_sum2(w.snow_prev, w.snow), (15.0, 30.0), (1.3, 1.6)), w.prob)
        factors["freeze_thaw"] = np.where((w.tmin < 0.0) & (w.tmax > 0.0), 1.15, 1.0)
        if group in ("ice", "mixed"):
            factors["warm_ice"] = np.where(w.tmax >= 5.0, 1.4, 1.0)
        if group == "alpine":
            factors["heat"] = np.where(w.tmax >= 25.0, 1.2, 1.0)
        factors["wind"] = _tier(w.gust, (15.0, 20.0), (1.15, 1.5))
    factors["cold"] = np.where((w.tmax <= -15.0) | ((w.tmin <= -20.0) & (w.gust >= 10.0)), 1.2, 1.0)

    cm = one.copy()
    mask = np.zeros(n, dtype=np.int16)
    for name, f in factors.items():
        cm = np.asarray(cm * f, dtype=np.float64)
        mask |= np.where(f > 1.0, np.int16(1 << RULE_BITS[name]), np.int16(0)).astype(np.int16)
    return RuleResult(cm=np.minimum(cm, CM_MAX), mask=mask)


def fired(mask: int) -> list[str]:
    return [name for name, bit in RULE_BITS.items() if mask & (1 << bit)]
