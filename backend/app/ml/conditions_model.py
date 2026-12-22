"""The conditions model (spec 2026-12-22 rev 3; owner ruling 2026-12-22): every weather multiplier is a
relative risk estimated from our own accidents, never a hand-set number.

Primary design: the standard time-stratified case-crossover (Janes, Sheppard & Lumley 2005, Epidemiology
16:717-726). The referents of an accident day are the other days with the same weekday in the same calendar
month and year at the same cell, in fixed strata, other accident days included (dropping them biases the
relative risk upward). Fitted by conditional logistic regression. A cross-year referent scheme is kept as a
sensitivity analysis only. Factors are anomalies against the cell's own day-of-year climatology or physical
states. Selection happens on the training years only and is then checked on held-out years, per family.
Pure here: the DB reader and writer live in conditions_store."""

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
# Owner ruling 2026-12-22: the cap on the combined multiplier comes from the data (data_caps: the largest
# relative risk of a factor combination seen on an accident day), and 3.0 is only the hard upper bound.
CM_MAX: Final = 3.0
ALPHA: Final = 0.05
Z975: Final = 1.959963984540054
ReferentScheme = Literal["same_month", "cross_year"]


@dataclass(frozen=True)
class ConditionsConfig:
    """Every value here is an OWNER DECISION listed in the spec (§1.6); app.config carries the settings that
    set them, and the defaults below are the values the spec states. None of them sets a multiplier."""

    likely_weight: float = 0.75
    referent_scheme: ReferentScheme = "same_month"
    cross_year_years: int = 8
    # The Phase 3 spec's v2.3 gate ("at least 100 exposed cases per replaced rule"); power in spec §1.3.
    min_exposed_cases: int = 100
    holdout_share: float = 0.2
    alpha: float = ALPHA


DEFAULT_CONFIG: Final = ConditionsConfig()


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


def calendar_doy(day: date) -> int:
    """cell_climatology's day-of-year: a leap-year calendar, so 1 March is 61 in every year. The same mapping
    as app.pipelines.normals.calendar_doy (a test pins them equal), copied so the worker image need not import
    the normals job. Training and serving both look climatology up with this, never tm_yday."""
    return date(2000, day.month, day.day).timetuple().tm_yday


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
    FactorDef("wet_rock", ROCK, _wet, "precip >= max(1 mm, the cell's 90th percentile of all-day precipitation for that calendar "
              "day) and lapse-adjusted tmax > 0", "owner_candidate"),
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
# (no alerts history), avalanche_danger (no data access; spec §1.5). Listed so the model card says so.
NOT_ESTIMABLE: Final = {"thunderstorm": "no lightning or weather-code history in cell_daily_conditions",
                        "nws_alert": "no NWS alert history stored",
                        "avalanche_danger": "avalanche.org API needs written permission (spec §1.5)"}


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
    X: F64  # row 0 is the case day; columns are the family's factors, then the trend term for cross_year
    weight: float = 1.0


def referent_days(day: date, scheme: ReferentScheme = "same_month", *, years: int = 8,
                  last: date | None = None) -> list[date]:
    """same_month (primary, Janes et al. 2005): every other day with the same weekday in the same calendar
    month and year, so 3 or 4 referents. cross_year (sensitivity): the same weekday in the same calendar month
    of up to `years` other years either side."""
    years_span = [day.year] if scheme == "same_month" else [day.year + dy for dy in range(-years, years + 1)]
    out = []
    for y in years_span:
        for d in range(1, 32):
            try:
                c = date(y, day.month, d)
            except ValueError:
                break
            if c != day and c.weekday() == day.weekday() and (last is None or c <= last):
                out.append(c)
    return out


def build_strata(cases: Iterable[Case], values: Callable[[Case, date], DayValues | None], *,
                 config: ConditionsConfig = DEFAULT_CONFIG, scheme: ReferentScheme | None = None,
                 last: date | None = None) -> dict[Family, list[Stratum]]:
    """A referent with any missing factor input is dropped (missing is not 'no exposure'); a case whose own
    day is missing drops its stratum; a stratum needs at least one referent. Other accident days stay as
    referents (the standard design; excluding them biases the estimate). The cross_year scheme adds a
    year-offset trend term, because its referents span years."""
    scheme = scheme or config.referent_scheme
    out: dict[Family, list[Stratum]] = {"rock_family": [], "mountain": []}
    for c in cases:
        facs = factors_for(c.family)
        rows: list[list[float]] = []
        ok = True
        for i, d in enumerate([c.day, *referent_days(c.day, scheme, years=config.cross_year_years, last=last)]):
            v = values(c, d)
            ind = None if v is None else indicators(v, c.group, c.delta_m, c.sandstone, facs)
            if ind is None or any(x is None for x in ind):
                if i == 0:
                    ok = False
                    break
                continue
            row = [float(bool(x)) for x in ind]
            if scheme == "cross_year":
                row.append((d.year - c.day.year) / 10.0)
            rows.append(row)
        if ok and len(rows) >= 2:
            out[c.family].append(Stratum(c.case_id, c.day.year, c.likely, np.array(rows),
                                         config.likely_weight if c.likely else 1.0))
    return out


@dataclass(frozen=True)
class Fit:
    beta: F64
    cov: F64
    loglik: float
    converged: bool


def _loglik_grad_hess(strata: Sequence[Stratum], beta: F64) -> tuple[float, F64, F64, list[F64]]:
    """Weighted conditional log-likelihood, gradient, Hessian and per-stratum scores, vectorized over strata of
    equal size (the standard design has strata of 4 or 5 days)."""
    p = beta.shape[0]
    ll, g, h = 0.0, np.zeros(p), np.zeros((p, p))
    by_size: dict[int, list[int]] = {}
    for idx, s in enumerate(strata):
        by_size.setdefault(s.X.shape[0], []).append(idx)
    scores: list[F64] = [np.zeros(p)] * len(strata)
    for idxs in by_size.values():
        X = np.stack([strata[i].X for i in idxs])  # (n, m, p)
        w = np.array([strata[i].weight for i in idxs])
        eta = X @ beta  # (n, m)
        mx = eta.max(axis=1, keepdims=True)
        e = np.exp(eta - mx)
        tot = e.sum(axis=1)
        pr = e / tot[:, None]
        xbar = np.einsum("nm,nmp->np", pr, X)
        ll += float(np.sum(w * (eta[:, 0] - mx[:, 0] - np.log(tot))))
        sc = X[:, 0, :] - xbar
        g += (w[:, None] * sc).sum(axis=0)
        xc = X - xbar[:, None, :]
        h -= np.einsum("n,nm,nmp,nmq->pq", w, pr, xc, xc)
        for k, i in enumerate(idxs):
            scores[i] = w[k] * sc[k]
    return ll, g, h, scores


def fit_clogit(strata: Sequence[Stratum], p: int, *, max_iter: int = 50, tol: float = 1e-9) -> Fit:
    """Weighted conditional logit by Newton-Raphson with step halving. The variance is the robust sandwich
    (weights are precision weights, not frequencies), clustered by stratum."""
    beta = np.zeros(p)
    if p == 0:
        return Fit(beta, np.zeros((0, 0)), _loglik_grad_hess(strata, beta)[0], True)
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
    sensitivity: dict[str, float | None] = field(default_factory=dict)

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
    caps: dict[Family, float] = field(default_factory=lambda: {"rock_family": 1.0, "mountain": 1.0})

    def adopted(self) -> dict[tuple[str, Family], float]:
        return {(f.factor, f.family): m for f in self.factors if (m := f.multiplier) is not None}


def independent_columns(strata: Sequence[Stratum], cols: Sequence[int]) -> tuple[list[int], list[int]]:
    """Columns that carry within-stratum information and are not linear combinations of earlier ones (a
    conditional fit sees only within-stratum contrasts, so that is the design to check). Returns (kept,
    collinear); a column with no within-stratum variation is in neither."""
    centered = np.vstack([s.X - s.X.mean(axis=0) for s in strata]) if strata else np.zeros((0, 0))
    kept: list[int] = []
    collinear: list[int] = []
    for j in cols:
        if not np.any(np.abs(centered[:, j]) > 1e-12):
            continue
        trial = centered[:, [*kept, j]]
        if np.linalg.matrix_rank(trial) > len(kept):
            kept.append(j)
        else:
            collinear.append(j)
    return kept, collinear


def _sub(strata: Iterable[Stratum], use: Sequence[int]) -> list[Stratum]:
    return [Stratum(s.case_id, s.year, s.likely, s.X[:, list(use)], s.weight) for s in strata]


def fit_family(strata: Sequence[Stratum], family: Family) -> list[FactorResult]:
    """One conditional fit of all the family's estimable factors together (plus the trend term when the
    strata carry one). A factor without within-stratum variation, or collinear with another, is reported
    and left out; the rest are still fitted."""
    facs = factors_for(family)
    k = len(facs)
    exposed = [int(sum(s.X[0, j] for s in strata)) for j in range(k)]
    results = [FactorResult(f.name, family, None, None, None, len(strata), exposed[j],
                            reason="no within-stratum variation") for j, f in enumerate(facs)]
    if not strata:
        return results
    has_trend = strata[0].X.shape[1] > k
    cols, collinear = independent_columns(strata, range(k))
    for j in collinear:
        results[j].reason = "collinear with other factors in this family; not estimable separately"
    if not cols:
        return results
    use = [*cols, k] if has_trend else list(cols)
    fit = fit_clogit(_sub(strata, use), len(use))
    exact = [s for s in strata if not s.likely]
    exact_fit = fit_clogit(_sub(exact, use), len(use)) if 2 <= len(exact) < len(strata) else fit
    for i, j in enumerate(cols):
        r = results[j]
        se = math.sqrt(fit.cov[i, i]) if fit.converged and fit.cov[i, i] > 0 else None
        if se is None:
            r.reason = "fit did not converge (separation)"
            continue
        r.beta, r.se, r.p_value = float(fit.beta[i]), se, _p_two_sided(float(fit.beta[i]) / se)
        r.beta_exact_only = float(exact_fit.beta[i]) if exact_fit.converged else None
        r.reason = ""
    return results


def _gate(results: list[FactorResult], config: ConditionsConfig) -> None:
    tested = [r for r in results if r.p_value is not None]
    for r, p in zip(tested, holm([r.p_value for r in tested if r.p_value is not None])):
        r.p_holm = p
    for r in results:
        if r.p_value is None:
            continue
        lo, _ = r.ci
        if r.beta is None or r.beta <= 0:
            r.reason = "relative risk not above 1"
        elif r.p_holm is None or r.p_holm >= config.alpha:
            r.reason = f"not significant after Holm (p_holm={r.p_holm:.3g})"
        elif r.n_exposed_cases < config.min_exposed_cases:
            r.reason = f"{r.n_exposed_cases} exposed cases < {config.min_exposed_cases}"
        elif r.beta_exact_only is None or r.beta_exact_only <= 0:
            r.reason = "direction not confirmed without likely-dated accidents"
        elif lo is None or lo <= 1.0:
            r.reason = "95% CI includes 1"
        else:
            r.adopted, r.reason = True, "adopted"


def split_years(strata: Sequence[Stratum], share: float) -> tuple[list[Stratum], list[Stratum], int | None]:
    """Training and held-out strata: the latest `share` of the distinct case years are held out."""
    years = sorted({s.year for s in strata})
    if len(years) < 2:
        return list(strata), [], None
    n_hold = max(1, int(round(len(years) * share)))
    cut = years[-n_hold - 1]
    return [s for s in strata if s.year <= cut], [s for s in strata if s.year > cut], cut


def heldout_score(train: Sequence[Stratum], test: Sequence[Stratum], cols: Sequence[int]) -> dict[str, float | int]:
    """Refit `cols` on the training strata and score the held-out ones: conditional log-likelihood against the
    null (every day of a stratum equally likely), and the mean probability given to the true accident day."""
    fit = fit_clogit(_sub(train, cols), len(cols))
    tst = _sub(test, cols)
    ll_model = _loglik_grad_hess(tst, fit.beta)[0]
    ll_null = _loglik_grad_hess(tst, np.zeros(len(cols)))[0]
    probs = []
    for s in tst:
        eta = s.X @ fit.beta
        w = np.exp(eta - eta.max())
        probs.append(float(w[0] / w.sum()))
    return {"n_strata": len(tst), "ll_model": float(ll_model), "ll_null": float(ll_null),
            "ll_gain": float(ll_model - ll_null), "mean_case_prob": float(np.mean(probs)),
            "mean_case_prob_null": float(np.mean([1 / s.X.shape[0] for s in tst]))}


def estimate(strata: dict[Family, list[Stratum]], *, config: ConditionsConfig = DEFAULT_CONFIG,
             sensitivity: dict[str, dict[Family, list[Stratum]]] | None = None) -> ConditionsEstimate:
    """Select factors with every gate on the training years only, Holm-adjusted across every (factor, family)
    tested in the run (spec §1.3), not per family; score each family's selected set on its held-out years;
    adopt a family's selected factors only when that family's held-out log-likelihood gain is positive, with
    the multiplier refitted on all years and required to pass the gates there too, again with Holm across
    every family's refits. Sensitivity designs are recorded per factor and never gate."""
    fams = [fam for fam, ss in strata.items() if ss]
    splits = {fam: split_years(strata[fam], config.holdout_share) for fam in fams}
    selected = {fam: fit_family(splits[fam][0], fam) for fam in fams}
    _gate([r for fam in fams for r in selected[fam]], config)
    final = {fam: fit_family(strata[fam], fam) for fam in fams}
    _gate([r for fam in fams for r in final[fam]], config)
    results: list[FactorResult] = []
    validation: dict[str, object] = {"selection": "training years only; Holm across all families; held-out per family"}
    for fam in fams:
        train, test, cut = splits[fam]
        chosen = [j for j, r in enumerate(selected[fam]) if r.adopted]
        fam_val: dict[str, object] = {"cut_year": cut,
                                      "selected_on_training": [selected[fam][j].factor for j in chosen]}
        passed = False
        if chosen and test:
            score = heldout_score(train, test, chosen)
            fam_val["holdout"] = score
            passed = score["ll_gain"] > 0
        elif chosen:
            fam_val["holdout"] = "too few case years to hold out"
        fam_val["holdout_passed"] = passed
        validation[fam] = fam_val
        for j, r in enumerate(final[fam]):
            if r.adopted and not (j in chosen and passed):
                r.adopted = False
                r.reason = ("not selected on the training years" if j not in chosen
                            else "selected set did not improve held-out log-likelihood")
        results.extend(final[fam])
    for name, alt in (sensitivity or {}).items():
        for fam, ss in alt.items():
            for r in fit_family(ss, fam):
                for target in results:
                    if target.factor == r.factor and target.family == fam:
                        target.sensitivity[name] = r.beta
    est = ConditionsEstimate(results, validation)
    est.caps = data_caps(strata, est)
    return est


def data_caps(strata: dict[Family, list[Stratum]], est: ConditionsEstimate) -> dict[Family, float]:
    """Per family, the largest combined multiplier the data support: the product of the adopted multipliers
    over each combination of adopted factors that actually held together on at least one accident day, the
    maximum over those days, never above CM_MAX. A combination never seen on an accident day is not
    extrapolated to (its product is cut to this cap). With nothing adopted the cap is 1."""
    adopted = est.adopted()
    caps: dict[Family, float] = {"rock_family": 1.0, "mountain": 1.0}
    for fam, ss in strata.items():
        cols = [(j, adopted[(f.name, fam)]) for j, f in enumerate(factors_for(fam)) if (f.name, fam) in adopted]
        if not cols:
            continue
        best = 1.0
        for st in ss:
            prod = 1.0
            for j, m in cols:
                if st.X[0, j] > 0:
                    prod *= m
            best = max(best, prod)
        caps[fam] = min(CM_MAX, best)
    return caps


def definitions() -> dict[str, object]:
    return {"factors": {f.name: {"groups": sorted(f.groups), "definition": f.definition, "tier": f.tier}
                        for f in FACTORS},
            "not_estimable": NOT_ESTIMABLE, "lapse_c_per_m": LAPSE_C_PER_M,
            "referent": "time-stratified (Janes et al. 2005): same cell, weekday, calendar month and year; other "
                        "accident days kept as referents", "sensitivity": "cross-year referents with a year trend",
            "climatology": "cell_climatology: trailing 10 complete ERA5 years, each calendar day pooled +-7 days"}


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
           miss_rate: Callable[[str, int], float | None] = lambda f, lead: None,
           miss_rate_max: float = 0.01, cap: float = CM_MAX) -> tuple[float, float, float, int]:
    """(CM, CM_lo, CM_hi, mask) for one route-day from the adopted factors only. A factor that holds
    multiplies CM by its fitted relative risk and the range by its 95% CI. A factor that does not hold, or
    whose inputs are missing, cannot raise CM (unknown is not exposure) but can raise CM_hi: on day 0 the
    forecast is taken as the day, on later days a factor the forecast does not show may still happen, so
    its upper bound joins CM_hi unless a measured miss rate for that lead day is below `miss_rate_max` (an
    owner decision, default 1%; from the forecast-vs-ERA5 comparison). CM is capped at the family's data cap
    (`cap`, from data_caps, never above CM_MAX); the range's upper end only at CM_MAX."""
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
            if r is None or r >= miss_rate_max:
                hi *= max(a.ci_hi, a.multiplier)
    cm = min(cm, cap, CM_MAX)
    return cm, min(lo, cm), max(min(hi, CM_MAX), cm), mask


def fired(mask: int) -> list[str]:
    return [f.name for f in FACTORS if mask & (1 << FACTOR_BITS[f.name])]
