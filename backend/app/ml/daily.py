"""Daily scores (spec 2026-12-22 rev 2 §2-3): the per-day ranking. Pure: no DB, no network. The display
score of a route on day D is the route-weighted mid-rank of rr_mean x CM among the sufficient routes of its
type group that day; with CM = 1 that is the monthly percentile. CM and its range come in already computed
from fitted factors (app.ml.conditions_model); nothing here holds a weather number of its own."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

import numpy as np
from numpy.typing import NDArray

from app.ml.conditions_model import CM_MAX

F64 = NDArray[np.float64]
CmSource = Literal["rules", "disabled", "no_forecast", "no_model"]
ForecastConfidence = Literal["high", "medium", "low"]

N_DAYS: Final = 7
CM_SOURCE_CODES: Final[dict[str, int]] = {"rules": 0, "disabled": 1, "no_forecast": 2, "no_model": 3}


def forecast_confidence(lead: int, *, high_max: int = 1, medium_max: int = 3) -> ForecastConfidence:
    """An ordinal word for the lead day (owner Q5), not a number in the score: the range carries the numbers.
    The cut-points are an owner decision (spec §2; settings FORECAST_CONFIDENCE_*_MAX_LEAD)."""
    if not 0 <= lead < N_DAYS:
        raise ValueError(f"lead day {lead} outside 0..{N_DAYS - 1}")
    return "high" if lead <= high_max else "medium" if lead <= medium_max else "low"


def percentile_in(x: F64, ref: F64, w: F64) -> F64:
    """Weighted mid-rank of each x in ref, 100 * (W(< x) + 0.5 * W(= x)) / W: the same formula as
    app.ml.posterior.percentile_in (a test pins them equal), copied because posterior imports scipy,
    which the worker image does not carry."""
    order = np.argsort(ref)
    r = ref[order]
    c0 = np.concatenate([[0.0], np.cumsum(w[order])])
    below, upto = c0[np.searchsorted(r, x, "left")], c0[np.searchsorted(r, x, "right")]
    return np.asarray(100.0 * (below + 0.5 * (upto - below)) / c0[-1], dtype=np.float64)


@dataclass(frozen=True)
class DayInputs:
    route_id: NDArray[np.int64]
    group: NDArray[np.str_]
    rr_mean: F64
    rr_q05: F64
    rr_q95: F64
    cm: F64
    cm_lo: F64
    cm_hi: F64
    mask: NDArray[np.int16]
    source: NDArray[np.int8]


@dataclass(frozen=True)
class DayScores:
    route_id: NDArray[np.int64]
    cm: F64
    cm_lo: F64
    cm_hi: F64
    cm_source: NDArray[np.int8]
    rule_mask: NDArray[np.int16]
    percentile: F64
    pct_q05: F64
    pct_q95: F64


def score_day(d: DayInputs) -> DayScores:
    n = d.route_id.shape[0]
    for name in ("group", "rr_mean", "rr_q05", "rr_q95", "cm", "cm_lo", "cm_hi", "mask", "source"):
        if getattr(d, name).shape != (n,):
            raise ValueError(f"{name} must be one value per route")
    if not (np.all(np.isfinite(d.rr_mean)) and np.all(d.rr_q05 > 0)
            and np.all(d.rr_q05 <= d.rr_mean) and np.all(d.rr_mean <= d.rr_q95)):
        raise ValueError("RR must be finite, positive and ordered on every sufficient route")
    if not (np.all(np.isfinite(d.cm_lo)) and np.all(np.isfinite(d.cm_hi)) and np.all(d.cm_lo >= 1.0)
            and np.all(d.cm_lo <= d.cm) and np.all(d.cm <= d.cm_hi) and np.all(d.cm_hi <= CM_MAX)):
        raise ValueError("CM must satisfy 1 <= lo <= cm <= hi <= CM_MAX")
    pct, q05, q95 = (np.full(n, np.nan) for _ in range(3))
    for g in np.unique(d.group):
        sel = d.group == g
        ref = d.rr_mean[sel] * d.cm[sel]
        w1 = np.ones(int(sel.sum()))
        pct[sel] = percentile_in(ref, ref, w1)
        q05[sel] = percentile_in(d.rr_q05[sel] * d.cm_lo[sel], ref, w1)
        q95[sel] = percentile_in(d.rr_q95[sel] * d.cm_hi[sel], ref, w1)
    return DayScores(d.route_id, d.cm, d.cm_lo, d.cm_hi, d.source, d.mask, pct, q05, q95)


CONF_RANK: Final[dict[str, int]] = {"low": 0, "medium": 1, "high": 2}


WeatherCuts = tuple[float | None, float | None]


def weather_confidence(cm_lo: float, cm_hi: float, cuts: WeatherCuts | None) -> ForecastConfidence | None:
    """The weather side's word from the width of the conditions multiplier's range, cm_hi / cm_lo, against the
    weather word's own cut-points (weather_conf_high / _medium on model.condition_models), calibrated on
    held-out data for this quantity (spec §2.1). The RR width cut-points are never borrowed: until the weather
    cut-points are calibrated (`cuts` None, or both levels None) the word is None, so it does not enter the
    combined word. A disabled (None) level is skipped, as in posterior.confidence_level."""
    if not (1.0 <= cm_lo <= cm_hi):
        raise ValueError("need 1 <= cm_lo <= cm_hi")
    if cuts is None or (cuts[0] is None and cuts[1] is None):
        return None
    t_high, t_medium = cuts
    ratio = cm_hi / cm_lo
    if t_high is not None and ratio <= t_high:
        return "high"
    if t_medium is not None and ratio <= t_medium:
        return "medium"
    return "low"


def combined_confidence(*words: str | None) -> str:
    """Owner ruling 2026-12-22: one confidence word, the lowest of its components (data evidence, weather
    evidence, days ahead). A component that does not apply is None and does not lower it."""
    present = [w for w in words if w is not None]
    if not present or any(w not in CONF_RANK for w in present):
        raise ValueError(f"components must be high/medium/low or None, got {words}")
    return min(present, key=CONF_RANK.__getitem__)
