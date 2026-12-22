"""Daily scores (spec 2026-12-22 §2-3): the lead-time treatment of CM and the per-day ranking. Pure:
no DB, no network. The display score of a route on day D is the route-weighted mid-rank of
rr_mean x CM_eff among the sufficient routes of its type group that day; with CM = 1 that is the
monthly percentile, so the flag that turns rules on changes scores only where weather does."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

import numpy as np
from numpy.typing import NDArray

from app.ml.rules import CM_MAX, DayWeather, apply_rules

F64 = NDArray[np.float64]
CmSource = Literal["rules", "disabled", "no_forecast"]
ForecastConfidence = Literal["high", "medium", "low"]

N_DAYS: Final = 7
# Placeholders until measured forecast skill replaces them (spec §2): far days lean to the baseline.
LEAD_WEIGHTS: Final = (1.0, 0.95, 0.9, 0.8, 0.7, 0.6, 0.5)
BAND_BASE: Final = 0.05
BAND_PER_DAY: Final = 0.05
CM_SOURCE_CODES: Final[dict[str, int]] = {"rules": 0, "disabled": 1, "no_forecast": 2}


def forecast_confidence(lead: int) -> ForecastConfidence:
    _check_lead(lead)
    return "high" if lead <= 1 else "medium" if lead <= 3 else "low"


def _check_lead(lead: int) -> None:
    if not 0 <= lead < N_DAYS:
        raise ValueError(f"lead day {lead} outside 0..{N_DAYS - 1}")


def band(lead: int) -> float:
    _check_lead(lead)
    return BAND_BASE + BAND_PER_DAY * lead


def lead_cm(cm_raw: F64, lead: int) -> tuple[F64, F64, F64]:
    """(CM_eff, CM_lo, CM_hi). CM_lo is floored at 1 (rules only raise); CM_hi keeps an upward
    allowance on a day where nothing fired, because the forecast can still turn."""
    _check_lead(lead)
    if np.any(~np.isfinite(cm_raw)) or np.any(cm_raw < 1.0):
        raise ValueError("cm_raw must be finite and >= 1")
    eff = np.minimum(cm_raw ** LEAD_WEIGHTS[lead], CM_MAX)
    s = band(lead)
    return eff, np.maximum(1.0, eff * np.exp(-s)), np.minimum(CM_MAX, eff * np.exp(s))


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
    """One day's sufficient routes. `cell` indexes the weather arrays; -1 means no cell (no point or
    no timezone). `has_forecast[c]` is whether tonight's fetch delivered cell c."""

    route_id: NDArray[np.int64]
    group: NDArray[np.str_]
    cell: NDArray[np.int64]
    sandstone: NDArray[np.bool_]
    rr_mean: F64
    rr_q05: F64
    rr_q95: F64
    weather: DayWeather
    has_forecast: NDArray[np.bool_]
    lead: int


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


def _take(a: F64, idx: NDArray[np.int64]) -> F64:
    return np.where(idx >= 0, a[np.maximum(idx, 0)], np.nan)


def score_day(d: DayInputs, *, rules_enabled: bool) -> DayScores:
    n = d.route_id.shape[0]
    for name in ("group", "cell", "sandstone", "rr_mean", "rr_q05", "rr_q95"):
        if getattr(d, name).shape != (n,):
            raise ValueError(f"{name} must be one value per route")
    if not (np.all(np.isfinite(d.rr_mean)) and np.all(d.rr_q05 > 0)
            and np.all(d.rr_q05 <= d.rr_mean) and np.all(d.rr_mean <= d.rr_q95)):
        raise ValueError("RR must be finite, positive and ordered on every sufficient route")
    cm_raw = np.ones(n)
    mask = np.zeros(n, dtype=np.int16)
    has = np.where(d.cell >= 0, d.has_forecast[np.maximum(d.cell, 0)], False)
    source = np.full(n, CM_SOURCE_CODES["disabled" if not rules_enabled else "no_forecast"], dtype=np.int8)
    if rules_enabled:
        w = d.weather
        for g in np.unique(d.group):
            sel = (d.group == g) & has
            if not sel.any():
                continue
            idx = d.cell[sel]
            sub = DayWeather(*(_take(getattr(w, f), idx) for f in (
                "tmax", "tmin", "rain", "snow", "gust", "code", "prob", "rain_prev", "snow_prev")))
            res = apply_rules(sub, str(g), d.sandstone[sel])
            cm_raw[sel], mask[sel] = res.cm, res.mask
        source[has] = CM_SOURCE_CODES["rules"]
    eff, lo, hi = lead_cm(cm_raw, d.lead)
    one = source != CM_SOURCE_CODES["rules"]
    eff[one], lo[one], hi[one] = 1.0, 1.0, 1.0
    pct, q05, q95 = (np.full(n, np.nan) for _ in range(3))
    for g in np.unique(d.group):
        sel = d.group == g
        ref = d.rr_mean[sel] * eff[sel]
        w1 = np.ones(int(sel.sum()))
        pct[sel] = percentile_in(ref, ref, w1)
        q05[sel] = percentile_in(d.rr_q05[sel] * lo[sel], ref, w1)
        q95[sel] = percentile_in(d.rr_q95[sel] * hi[sel], ref, w1)
    return DayScores(d.route_id, eff, lo, hi, source, mask, pct, q05, q95)
