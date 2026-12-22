"""The conditions model (spec 2026-12-22 rev 2, owner ruling of 2026-12-22): every weather multiplier is a
relative risk estimated from our own accidents, never a hand-set number. Accident days are compared with
control days at the same place (time-stratified case-crossover): same cell, same calendar month, same
weekday, other years. Within a stratum the place, season and weekday are fixed, so a factor's odds ratio
is how much more often accidents happen on days with that weather than on that place's ordinary days of
the same season. Factors are defined as anomalies against the cell's own climatology (ETCCDI-style
percentile indices) or as physical states (freeze-thaw, measurable snow), never as tuned thresholds.

A factor is adopted only if, with Holm control over every factor tested, its relative risk is above 1,
it has at least MIN_EXPOSED_CASES exposed accident days, its direction holds without the 'likely'-dated
accidents, and the adopted set improves held-out conditional log-likelihood on the latest years. With
nothing adopted CM is 1. Pure here: the DB reader and writer live in conditions_store."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final, Literal

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]
Family = Literal["rock_family", "mountain"]

FAMILY_OF: Final[dict[str, Family]] = {"sport": "rock_family", "trad": "rock_family", "rock": "rock_family",
                                       "alpine": "mountain", "ice": "mountain", "mixed": "mountain"}
# Standard environmental lapse rate (owner Q8): cell temperatures are moved to the route's elevation before
# any physical threshold (0 °C) is applied. Percentile anomalies are unaffected (both sides shift alike).
LAPSE_C_PER_M: Final = 0.0065
# ETCCDI wet-day definition (daily precipitation >= 1 mm) and WMO measurable snowfall.
WET_DAY_MM: Final = 1.0
MEASURABLE_SNOW_CM: Final = 1.0
CM_MAX: Final = 3.0
# The Phase 3 spec's v2.3 gate ("at least 100 exposed cases per replaced rule"): below it a relative risk
# of ~1.5 is not reliably separable from 1 at 1:10 matching (approximate power, spec rev 2 §1.5).
MIN_EXPOSED_CASES: Final = 100
ALPHA: Final = 0.05
LIKELY_WEIGHT: Final = 0.5
CONTROL_YEARS: Final = 8
HOLDOUT_SHARE: Final = 0.2
Z975: Final = 1.959963984540054


@dataclass(frozen=True)
class DayValues:
    """One local day at one cell; None is missing (never zero). Climatology is the cell's own day-of-year
    percentiles (cell_climatology)."""

    tmax: float | None
    tmin: float | None
    precip: float | None
    snow: float | None
    gust: float | None
    precip_prev: float | None
    snow_prev: float | None
    tmax_p90: float | None
    tmin_p10: float | None
    precip_p90: float | None
    gust_p90: float | None


Indicator = Callable[[DayValues, float, bool], "bool | None"]


def _lapse(t: float | None, delta_m: float) -> float | None:
    return None if t is None else t - LAPSE_C_PER_M * delta_m


def _wet(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    tmax = _lapse(v.tmax, delta_m)
    if v.precip is None or v.precip_p90 is None or tmax is None:
        return None
    return v.precip >= max(WET_DAY_MM, v.precip_p90) and tmax > 0.0


def _wet_sandstone(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    if not sandstone:
        return False
    if v.precip is None and v.precip_prev is None:
        return None
    return any(p is not None and p >= WET_DAY_MM for p in (v.precip, v.precip_prev))


def _snow48(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    if v.snow is None and v.snow_prev is None:
        return None
    return any(s is not None and s >= MEASURABLE_SNOW_CM for s in (v.snow, v.snow_prev))


def _freeze_thaw(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    tmax, tmin = _lapse(v.tmax, delta_m), _lapse(v.tmin, delta_m)
    if tmax is None or tmin is None:
        return None
    return tmin < 0.0 < tmax


def _warm(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    if v.tmax is None or v.tmax_p90 is None:
        return None
    return v.tmax >= v.tmax_p90


def _warm_ice(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    warm, tmax = _warm(v, delta_m, sandstone), _lapse(v.tmax, delta_m)
    if warm is None or tmax is None:
        return None
    return warm and tmax > 0.0


def _cold(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    if v.tmin is None or v.tmin_p10 is None:
        return None
    return v.tmin <= v.tmin_p10


def _windy(v: DayValues, delta_m: float, sandstone: bool) -> bool | None:
    if v.gust is None or v.gust_p90 is None:
        return None
    return v.gust >= v.gust_p90


@dataclass(frozen=True)
class FactorDef:
    name: str
    groups: frozenset[str]
    indicator: Indicator
    definition: str
    tier: Literal["owner_candidate", "evidence_only"]


ROCK, MOUNTAIN = frozenset({"sport", "trad", "rock"}), frozenset({"alpine", "ice", "mixed"})
# Bit order is part of the stored rule_mask: append only, never reorder.
FACTORS: Final[tuple[FactorDef, ...]] = (
    FactorDef("wet_rock", ROCK, _wet, "precip >= max(1 mm, cell doy p90) and lapse-adjusted tmax > 0", "owner_candidate"),
    FactorDef("wet_sandstone", ROCK, _wet_sandstone, "sandstone route and a wet day (>= 1 mm) on D-1 or D",
              "owner_candidate"),
    FactorDef("snow_on_rock", ROCK, _snow48, "measurable snowfall (>= 1 cm) on D-1 or D", "owner_candidate"),
    FactorDef("freeze_thaw", MOUNTAIN, _freeze_thaw, "lapse-adjusted tmin < 0 < tmax", "owner_candidate"),
    FactorDef("warm_ice", frozenset({"ice", "mixed"}), _warm_ice, "tmax >= cell doy p90 (TX90p) and lapse-adjusted "
              "tmax > 0", "owner_candidate"),
    FactorDef("heat", ROCK | {"alpine"}, _warm, "tmax >= cell doy p90 (TX90p)", "evidence_only"),
    FactorDef("cold", ROCK | MOUNTAIN, _cold, "tmin <= cell doy p10 (TN10p)", "evidence_only"),
    FactorDef("wind", ROCK | MOUNTAIN, _windy, "max gust >= cell doy p90", "evidence_only"),
    FactorDef("new_snow", MOUNTAIN, _snow48, "measurable snowfall (>= 1 cm) on D-1 or D", "evidence_only"),
)
FACTOR_BITS: Final = {f.name: i for i, f in enumerate(FACTORS)}
# Not estimable from the archive yet (no history): thunderstorm (lightning/weather-code history), nws_alert
# (no alerts history), avalanche_danger (no data access; spec §1.7). Listed so the model card says so.
NOT_ESTIMABLE: Final = {"thunderstorm": "no lightning or weather-code history in cell_daily_conditions",
                        "nws_alert": "no NWS alert history stored",
                        "avalanche_danger": "avalanche.org API needs written permission (spec §1.7)"}


# Owner Q7: avalanche danger and new snow measure overlapping hazards; when both are adopted for a family the
# first of each pair is used and the second is skipped, so one snowfall never counts twice.
EXCLUSIVE: Final = (("avalanche_danger", "new_snow"), ("avalanche_danger", "snow_on_rock"))


def factors_for(family: Family) -> list[FactorDef]:
    groups = ROCK if family == "rock_family" else MOUNTAIN
    return [f for f in FACTORS if f.groups & groups]


def indicators(v: DayValues, group: str, delta_m: float, sandstone: bool,
               factors: Sequence[FactorDef]) -> list[bool | None]:
    """One value per factor; a factor that does not apply to the group is False (structurally unexposed)."""
    return [f.indicator(v, delta_m, sandstone) if group in f.groups else False for f in factors]


@dataclass(frozen=True)
class Case:
    case_id: int
    family: Family
    group: str
    day: date
    likely: bool
    delta_m: float
    sandstone: bool


@dataclass
class Stratum:
    case_id: int
    year: int
    likely: bool
    X: F64  # row 0 is the case day; columns are the family's factors then the year-trend term
    weight: float = 1.0


def control_days(day: date, years: int = CONTROL_YEARS, last: date | None = None) -> list[date]:
    """Same calendar month and weekday, up to `years` years either side (time-stratified referent)."""
    out = []
    for dy in range(-years, years + 1):
        if dy == 0:
            continue
        y = day.year + dy
        for d in range(1, 32):
            try:
                c = date(y, day.month, d)
            except ValueError:
                break
            if c.weekday() == day.weekday() and (last is None or c <= last):
                out.append(c)
    return out


def build_strata(cases: Iterable[Case], values: Callable[[Case, date], DayValues | None], *,
                 likely_weight: float = LIKELY_WEIGHT, busy: Callable[[Case, date], bool] = lambda c, d: False,
                 last: date | None = None) -> dict[Family, list[Stratum]]:
    """A control day with any missing factor input is dropped (missing is not 'no exposure'); a case whose own
    day is missing drops its stratum; a stratum needs at least one control. `busy` drops a control day on
    which another accident happened at the same cell (it would be a case, not a referent)."""
    out: dict[Family, list[Stratum]] = {"rock_family": [], "mountain": []}
    for c in cases:
        facs = factors_for(c.family)
        rows: list[list[float]] = []
        for i, d in enumerate([c.day, *control_days(c.day, last=last)]):
            if i > 0 and busy(c, d):
                continue
            v = values(c, d)
            if v is None:
                if i == 0:
                    break
                continue
            ind = indicators(v, c.group, c.delta_m, c.sandstone, facs)
            if any(x is None for x in ind):
                if i == 0:
                    break
                continue
            rows.append([float(bool(x)) for x in ind] + [(d.year - c.day.year) / 10.0])
        else:
            if len(rows) >= 2:
                out[c.family].append(Stratum(c.case_id, c.day.year, c.likely, np.array(rows),
                                             likely_weight if c.likely else 1.0))
            continue
    return out


@dataclass(frozen=True)
class Fit:
    beta: F64
    cov: F64
    loglik: float
    converged: bool


def _loglik_grad_hess(strata: Sequence[Stratum], beta: F64) -> tuple[float, F64, F64, list[F64]]:
    p = beta.shape[0]
    ll, g, h = 0.0, np.zeros(p), np.zeros((p, p))
    scores = []
    for s in strata:
        eta = s.X @ beta
        m = eta.max()
        w = np.exp(eta - m)
        pr = w / w.sum()
        xbar = pr @ s.X
        ll += s.weight * (eta[0] - m - math.log(w.sum()))
        sc = s.X[0] - xbar
        scores.append(s.weight * sc)
        g += s.weight * sc
        xc = s.X - xbar
        h -= s.weight * (xc.T * pr) @ xc
    return ll, g, h, scores


def fit_clogit(strata: Sequence[Stratum], p: int, *, max_iter: int = 50, tol: float = 1e-9) -> Fit:
    """Weighted conditional logit by Newton-Raphson with step halving. The variance is the robust sandwich
    (weights are precision weights, not frequencies), clustered by stratum."""
    beta = np.zeros(p)
    ll, g, h, _ = _loglik_grad_hess(strata, beta)
    converged = False
    for _ in range(max_iter):
        try:
            step = np.linalg.solve(-h, g)
        except np.linalg.LinAlgError:
            break
        t = 1.0
        while t > 1e-8:
            cand = beta + t * step
            ll2, g2, h2, _ = _loglik_grad_hess(strata, cand)
            if ll2 >= ll - 1e-12:
                break
            t /= 2
        beta, gain = cand, ll2 - ll
        ll, g, h = ll2, g2, h2
        if abs(gain) < tol and float(np.max(np.abs(g))) < 1e-6:
            converged = True
            break
    _, _, h, scores = _loglik_grad_hess(strata, beta)
    try:
        hinv = np.linalg.inv(-h)
    except np.linalg.LinAlgError:
        return Fit(beta, np.full((p, p), np.nan), ll, False)
    meat = sum((np.outer(s, s) for s in scores), np.zeros((p, p)))
    return Fit(beta, hinv @ meat @ hinv, ll, converged and bool(np.all(np.abs(beta) < 20)))


def _p_two_sided(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def holm(pvalues: Sequence[float]) -> list[float]:
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    adj = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[i]))
        adj[i] = running
    return adj


@dataclass
class FactorResult:
    factor: str
    family: Family
    beta: float | None
    se: float | None
    p_value: float | None
    n_strata: int
    n_exposed_cases: int
    beta_exact_only: float | None = None
    p_holm: float | None = None
    adopted: bool = False
    reason: str = ""

    @property
    def rr(self) -> float | None:
        return None if self.beta is None else math.exp(self.beta)

    @property
    def ci(self) -> tuple[float | None, float | None]:
        if self.beta is None or self.se is None:
            return None, None
        return math.exp(self.beta - Z975 * self.se), math.exp(self.beta + Z975 * self.se)

    @property
    def multiplier(self) -> float | None:
        return min(CM_MAX, self.rr) if self.adopted and self.rr is not None else None


@dataclass
class ConditionsEstimate:
    factors: list[FactorResult]
    validation: dict[str, object] = field(default_factory=dict)

    def adopted(self) -> dict[tuple[str, Family], float]:
        return {(f.factor, f.family): m for f in self.factors if (m := f.multiplier) is not None}


def _usable_columns(strata: Sequence[Stratum], k: int) -> list[int]:
    """Factor columns that vary inside at least one stratum; others carry no information in a conditional fit."""
    return [j for j in range(k) if any(np.ptp(s.X[:, j]) > 0 for s in strata)]


def _fit_family(strata: Sequence[Stratum], family: Family) -> list[FactorResult]:
    facs = factors_for(family)
    k = len(facs)
    cols = _usable_columns(strata, k)
    exposed = [int(sum(s.X[0, j] for s in strata)) for j in range(k)]
    results = [FactorResult(f.name, family, None, None, None, len(strata), exposed[j], reason="no within-stratum "
                            "variation") for j, f in enumerate(facs)]
    if not cols:
        return results
    use = [*cols, k]

    def sub(ss: Iterable[Stratum]) -> list[Stratum]:
        return [Stratum(s.case_id, s.year, s.likely, s.X[:, use], s.weight) for s in ss]

    fit = fit_clogit(sub(strata), len(use))
    exact = [s for s in strata if not s.likely]
    exact_fit = fit_clogit(sub(exact), len(use)) if len(exact) >= 2 and len(exact) < len(strata) else fit
    for i, j in enumerate(cols):
        r = results[j]
        se = math.sqrt(fit.cov[i, i]) if fit.converged and fit.cov[i, i] > 0 else None
        if se is None:
            r.reason = "fit did not converge or separation"
            continue
        r.beta, r.se, r.p_value = float(fit.beta[i]), se, _p_two_sided(float(fit.beta[i]) / se)
        r.beta_exact_only = float(exact_fit.beta[i]) if exact_fit.converged else None
        r.reason = ""
    return results


def estimate(strata: dict[Family, list[Stratum]], *, alpha: float = ALPHA,
             min_exposed: int = MIN_EXPOSED_CASES, holdout_share: float = HOLDOUT_SHARE) -> ConditionsEstimate:
    results = [r for fam, ss in strata.items() if ss for r in _fit_family(ss, fam)]
    tested = [r for r in results if r.p_value is not None]
    for r, p in zip(tested, holm([r.p_value for r in tested if r.p_value is not None])):
        r.p_holm = p
    for r in results:
        if r.p_value is None:
            continue
        lo, _ = r.ci
        if r.beta is None or r.beta <= 0:
            r.reason = "relative risk not above 1"
        elif r.p_holm is None or r.p_holm >= alpha:
            r.reason = f"not significant after Holm (p_holm={r.p_holm:.3g})"
        elif r.n_exposed_cases < min_exposed:
            r.reason = f"{r.n_exposed_cases} exposed cases < {min_exposed}"
        elif r.beta_exact_only is None or r.beta_exact_only <= 0:
            r.reason = "direction not confirmed without likely-dated accidents"
        elif lo is None or lo <= 1.0:
            r.reason = "95% CI includes 1"
        else:
            r.adopted, r.reason = True, "adopted"
    est = ConditionsEstimate(results)
    est.validation = validate(strata, est, holdout_share)
    if est.validation.get("adopted_set_improves_holdout") is False:
        for r in results:
            if r.adopted:
                r.adopted, r.reason = False, "adopted set did not improve held-out log-likelihood"
    return est


def validate(strata: dict[Family, list[Stratum]], est: ConditionsEstimate, share: float) -> dict[str, object]:
    """Refit the adopted factors on all but the latest `share` of case years and score the held-out strata:
    conditional log-likelihood against the null (every day equally likely) and the mean probability the model
    gives the true accident day (null: 1 / stratum size)."""
    out: dict[str, object] = {}
    adopted = est.adopted()
    if not adopted:
        out["adopted_set_improves_holdout"] = None
        return out
    gain_total = 0.0
    for fam, ss in strata.items():
        facs = factors_for(fam)
        cols = [j for j, f in enumerate(facs) if (f.name, fam) in adopted]
        if not cols or not ss:
            continue
        years = sorted({s.year for s in ss})
        cut = years[max(1, int(len(years) * (1 - share))) - 1] if len(years) > 1 else years[0]
        use = [*cols, len(facs)]
        train = [Stratum(s.case_id, s.year, s.likely, s.X[:, use], s.weight) for s in ss if s.year <= cut]
        test = [Stratum(s.case_id, s.year, s.likely, s.X[:, use], s.weight) for s in ss if s.year > cut]
        if not train or not test:
            out[f"{fam}_holdout"] = "too few years to hold out"
            continue
        fit = fit_clogit(train, len(use))
        ll_model = _loglik_grad_hess(test, fit.beta)[0]
        ll_null = _loglik_grad_hess(test, np.zeros(len(use)))[0]
        probs = []
        for s in test:
            eta = s.X @ fit.beta
            w = np.exp(eta - eta.max())
            probs.append(float(w[0] / w.sum()))
        out[f"{fam}_holdout"] = {"cut_year": cut, "n_strata": len(test), "ll_model": float(ll_model), "ll_null": float(ll_null),
                                 "mean_case_prob": float(np.mean(probs)),
                                 "mean_case_prob_null": float(np.mean([1 / s.X.shape[0] for s in test]))}
        gain_total += ll_model - ll_null
    out["holdout_ll_gain"] = float(gain_total)
    out["adopted_set_improves_holdout"] = bool(gain_total > 0)
    return out


def definitions() -> dict[str, object]:
    return {"factors": {f.name: {"groups": sorted(f.groups), "definition": f.definition, "tier": f.tier}
                        for f in FACTORS},
            "not_estimable": NOT_ESTIMABLE, "lapse_c_per_m": LAPSE_C_PER_M, "control_years": CONTROL_YEARS,
            "referent": "same cell, calendar month and weekday; other years; days with another accident at the "
                        "cell dropped", "trend": "linear year offset / 10 as a nuisance term"}


def data_hash(strata: dict[Family, list[Stratum]]) -> str:
    h = hashlib.sha256(json.dumps(definitions(), sort_keys=True).encode())
    for fam in sorted(strata):
        for s in sorted(strata[fam], key=lambda s: s.case_id):
            h.update(f"{fam}:{s.case_id}:{s.weight}".encode())
            h.update(np.ascontiguousarray(s.X).tobytes())
    return h.hexdigest()


@dataclass(frozen=True)
class Adopted:
    multiplier: float
    ci_lo: float
    ci_hi: float


def cm_for(adopted: dict[tuple[str, Family], Adopted], group: str, ind: Sequence[bool | None],
           factors: Sequence[FactorDef], *, lead: int,
           miss_rate: Callable[[str, int], float | None] = lambda f, lead: None) -> tuple[float, float, float, int]:
    """(CM, CM_lo, CM_hi, mask) for one route-day from the adopted factors only. A factor that holds
    multiplies CM by its fitted relative risk and the range by its 95% CI. A factor that does not hold, or
    whose inputs are missing, cannot raise CM (unknown is not exposure) but can raise CM_hi: on day 0 the
    forecast is taken as the day, on later days a factor the forecast does not show may still happen, so
    its upper bound joins CM_hi unless a measured miss rate for that lead day says it almost never does
    (miss_rate below 1%, from the forecast-vs-ERA5 comparison). Everything is capped at CM_MAX."""
    fam = FAMILY_OF[group]
    cm = lo = hi = 1.0
    mask = 0
    skip = {second for first, second in EXCLUSIVE if (first, fam) in adopted}
    for f, x in zip(factors, ind):
        a = adopted.get((f.name, fam))
        if a is None or f.name in skip:
            continue
        if x:
            cm *= a.multiplier
            lo *= max(1.0, min(a.ci_lo, a.multiplier))
            hi *= max(a.ci_hi, a.multiplier)
            mask |= 1 << FACTOR_BITS[f.name]
        elif x is None or lead > 0:
            r = miss_rate(f.name, lead) if x is not None else None
            if r is None or r >= 0.01:
                hi *= max(a.ci_hi, a.multiplier)
    cm = min(cm, CM_MAX)
    return cm, min(lo, cm), max(min(hi, CM_MAX), cm), mask


def fired(mask: int) -> list[str]:
    return [f.name for f in FACTORS if mask & (1 << FACTOR_BITS[f.name])]
