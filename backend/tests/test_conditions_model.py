"""The conditions model (spec 2026-12-22 rev 2 §1): factors are estimated from accident days against control
days, never set by hand. Synthetic worlds with known effects check that the estimator recovers them, that a
null factor is not adopted, and that the adoption gates (Holm, exposed cases, exact-only direction, held-out
gain) hold. Plus the per-day ranking that uses the result."""

import math
from datetime import date

import numpy as np
import pytest

from app.ml.conditions_model import (CM_MAX, FACTORS, FACTOR_BITS, LAPSE_C_PER_M, Adopted, Case, DayValues, Stratum,
                                     build_strata, cm_for, control_days, estimate, factors_for, fired, fit_clogit,
                                     holm, indicators)
from app.ml.daily import CM_SOURCE_CODES, DayInputs, forecast_confidence, percentile_in, score_day

FACS = factors_for("rock_family")
COL = {f.name: i for i, f in enumerate(FACS)}


def world(n, effects, *, rng, k=12, p=0.2, likely_share=0.0, years=(1995, 2024)):
    """Strata for the rock family: each factor holds on a day with probability p; the accident day is drawn
    among the stratum's days with probability proportional to exp(sum of log effects of the factors that hold)."""
    out = []
    beta = np.array([math.log(effects.get(f.name, 1.0)) for f in FACS] + [0.0])
    for i in range(n):
        X = np.zeros((k, len(FACS) + 1))
        X[:, :len(FACS)] = rng.random((k, len(FACS))) < p
        X[:, COL["wet_sandstone"]] = 0.0  # dormant: no lithology yet
        X[:, -1] = rng.integers(-8, 9, size=k) / 10.0
        w = np.exp(X @ beta)
        c = rng.choice(k, p=w / w.sum())
        X[[0, c]] = X[[c, 0]]
        likely = rng.random() < likely_share
        out.append(Stratum(i, int(rng.integers(*years)), likely, X, 0.5 if likely else 1.0))
    return {"rock_family": out, "mountain": []}


def by_name(est):
    return {f.factor: f for f in est.factors}


def test_recovers_a_known_effect_and_adopts_only_it():
    est = estimate(world(4000, {"wet_rock": 2.0}, rng=np.random.default_rng(1)))
    got = by_name(est)
    wet = got["wet_rock"]
    lo, hi = wet.ci
    assert lo < 2.0 < hi and wet.adopted and wet.multiplier == pytest.approx(wet.rr)
    assert not any(f.adopted for name, f in got.items() if name != "wet_rock")
    assert est.validation["adopted_set_improves_holdout"] is True
    assert est.adopted() == {("wet_rock", "rock_family"): pytest.approx(wet.rr)}


def test_no_effect_adopts_nothing_so_cm_stays_one():
    est = estimate(world(3000, {}, rng=np.random.default_rng(2)))
    assert est.adopted() == {}
    assert all(f.reason for f in est.factors)


def test_protective_factor_is_never_adopted():
    est = estimate(world(4000, {"snow_on_rock": 0.5}, rng=np.random.default_rng(3)))
    snow = by_name(est)["snow_on_rock"]
    assert snow.rr < 1 and not snow.adopted and snow.reason == "relative risk not above 1"


def test_too_few_exposed_cases_blocks_adoption():
    est = estimate(world(400, {"wet_rock": 3.0}, rng=np.random.default_rng(4), p=0.05), min_exposed=100)
    wet = by_name(est)["wet_rock"]
    assert wet.n_exposed_cases < 100 and not wet.adopted


def test_multiplier_is_capped():
    est = estimate(world(3000, {"wet_rock": 6.0}, rng=np.random.default_rng(5)))
    wet = by_name(est)["wet_rock"]
    assert wet.adopted and wet.rr > CM_MAX and wet.multiplier == CM_MAX


def test_likely_dates_are_down_weighted_and_checked():
    est = estimate(world(4000, {"wet_rock": 2.0}, rng=np.random.default_rng(6), likely_share=0.1))
    wet = by_name(est)["wet_rock"]
    assert wet.beta_exact_only is not None and wet.beta_exact_only > 0 and wet.adopted


def test_dormant_factor_without_variation_is_reported_not_estimated():
    est = estimate(world(1000, {}, rng=np.random.default_rng(7)))
    s = by_name(est)["wet_sandstone"]
    assert s.beta is None and s.reason == "no within-stratum variation"


def test_clogit_matches_closed_form_for_one_binary_factor():
    # One exposed day per stratum of 2: the conditional MLE of a binary factor is log(cases exposed / not).
    strata = [Stratum(i, 2000, False, np.array([[1.0], [0.0]]) if i < 30 else np.array([[0.0], [1.0]]))
              for i in range(40)]
    fit = fit_clogit(strata, 1)
    assert fit.converged and fit.beta[0] == pytest.approx(math.log(30 / 10), rel=1e-6)


def test_holm():
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])


def test_control_days_share_month_and_weekday_in_other_years():
    d = date(2015, 7, 14)
    cs = control_days(d, years=2)
    assert cs and all(c.month == 7 and c.weekday() == d.weekday() and c.year != 2015 for c in cs)
    assert {c.year for c in cs} == {2013, 2014, 2016, 2017}
    assert all(c <= date(2015, 12, 31) for c in control_days(d, years=2, last=date(2015, 12, 31)))


def _dv(**kw):
    base = dict(tmax=15.0, tmin=5.0, precip=0.0, snow=0.0, gust=5.0, precip_prev=0.0, snow_prev=0.0,
                tmax_p90=25.0, tmin_p10=-2.0, precip_p90=6.0, gust_p90=15.0)
    base.update(kw)
    return DayValues(**base)


def ind(group, v, delta=0.0, sandstone=False):
    fl = factors_for("rock_family" if group in ("sport", "trad", "rock") else "mountain")
    return dict(zip([f.name for f in fl], indicators(v, group, delta, sandstone, fl)))


def test_factor_definitions_are_anomalies_or_physical_states():
    assert ind("trad", _dv(precip=7.0))["wet_rock"] is True
    assert ind("trad", _dv(precip=5.0))["wet_rock"] is False  # below the cell's own p90
    assert ind("trad", _dv(precip=0.5, precip_p90=0.2))["wet_rock"] is False  # not a wet day (< 1 mm)
    assert ind("trad", _dv(tmax=26.0))["heat"] is True
    assert ind("ice", _dv(tmax=3.0, tmax_p90=2.0))["warm_ice"] is True
    assert ind("alpine", _dv(tmax=3.0, tmax_p90=2.0))["warm_ice"] is False  # ice/mixed only
    assert ind("trad", _dv(snow_prev=1.5))["snow_on_rock"] is True
    assert ind("trad", _dv(precip=None))["wet_rock"] is None  # missing is unknown, not "no"


def test_lapse_rate_moves_freeze_thaw_to_route_elevation():
    v = _dv(tmax=4.0, tmin=1.0)
    assert ind("alpine", v)["freeze_thaw"] is False
    # 1000 m above the cell is 6.5 °C colder: tmin -5.5, tmax -2.5, still no thaw.
    assert ind("alpine", v, delta=1000.0)["freeze_thaw"] is False
    assert ind("alpine", v, delta=300.0)["freeze_thaw"] is True  # tmin -0.95, tmax 2.05
    assert LAPSE_C_PER_M == 0.0065


def test_cm_uses_only_adopted_factors_and_their_cis():
    fl = factors_for("rock_family")
    adopted = {("wet_rock", "rock_family"): Adopted(1.6, 1.3, 2.0), ("wind", "rock_family"): Adopted(1.2, 1.05, 1.4)}
    wet = indicators(_dv(precip=8.0), "trad", 0.0, False, fl)
    assert cm_for(adopted, "trad", wet, fl, lead=0) == (1.6, 1.3, 2.0, 1 << FACTOR_BITS["wet_rock"])
    # Day 2: the unforecast wind factor may still happen, so it joins the upper bound only.
    cm, lo, hi, mask = cm_for(adopted, "trad", wet, fl, lead=2)
    assert (cm, lo) == (1.6, 1.3) and hi == pytest.approx(2.0 * 1.4) and fired(mask) == ["wet_rock"]
    # A measured miss rate under 1% removes that allowance.
    assert cm_for(adopted, "trad", wet, fl, lead=2, miss_rate=lambda f, d: 0.001)[2] == 2.0
    calm = indicators(_dv(), "trad", 0.0, False, fl)
    assert cm_for(adopted, "trad", calm, fl, lead=0) == (1.0, 1.0, 1.0, 0)
    assert cm_for({}, "trad", wet, fl, lead=3) == (1.0, 1.0, 1.0, 0)


def test_cm_is_capped():
    fl = factors_for("rock_family")
    adopted = {(f.name, "rock_family"): Adopted(2.0, 1.5, 2.5) for f in fl}
    v = indicators(_dv(precip=8.0, snow=2.0, tmax=30.0, gust=20.0, tmin=-5.0), "trad", 0.0, False, fl)
    cm, lo, hi, _ = cm_for(adopted, "trad", v, fl, lead=0)
    assert cm == CM_MAX and lo <= cm <= hi <= CM_MAX


def test_build_strata_drops_missing_and_busy_days():
    case = Case(1, "rock_family", "trad", date(2010, 6, 15), False, 0.0, False)
    controls = set(control_days(case.day, years=1))
    missing = sorted(controls)[0]
    busy = sorted(controls)[1]

    def values(c, d):
        return None if d == missing else _dv(precip=8.0 if d == case.day else 0.0)

    s = build_strata([case], values, busy=lambda c, d: d == busy)["rock_family"]
    assert len(s) == 1 and s[0].X.shape[0] == 1 + len([c for c in control_days(case.day) if c not in (missing, busy)])
    assert s[0].X[0, COL["wet_rock"]] == 1.0 and s[0].X[1:, COL["wet_rock"]].sum() == 0
    assert build_strata([case], lambda c, d: None if d == case.day else _dv())["rock_family"] == []


def test_factor_bits_fit_a_smallint():
    assert len(FACTOR_BITS) == len(FACTORS) and max(FACTOR_BITS.values()) < 15


def test_forecast_confidence_by_lead():
    assert [forecast_confidence(i) for i in range(7)] == ["high", "high", "medium", "medium", "low", "low", "low"]
    with pytest.raises(ValueError):
        forecast_confidence(7)


def test_percentile_matches_the_trainers():
    pytest.importorskip("scipy")
    from app.ml.posterior import percentile_in as trainer

    rng = np.random.default_rng(0)
    ref, x, w = rng.gamma(2.0, size=200), rng.gamma(2.0, size=50), rng.integers(1, 5, size=200).astype(float)
    assert np.allclose(percentile_in(x, ref, w), trainer(x, ref, w))


def _day(rr, groups, cm=None, lo=None, hi=None):
    n = len(rr)
    rr = np.asarray(rr, dtype=np.float64)
    one = np.ones(n)
    return DayInputs(route_id=np.arange(900000001, 900000001 + n, dtype=np.int64), group=np.array(groups),
                     rr_mean=rr, rr_q05=rr * 0.5, rr_q95=rr * 2.0,
                     cm=one if cm is None else np.asarray(cm, float), cm_lo=one if lo is None else np.asarray(lo, float),
                     cm_hi=one if hi is None else np.asarray(hi, float), mask=np.zeros(n, dtype=np.int16),
                     source=np.full(n, CM_SOURCE_CODES["rules"], dtype=np.int8))


def test_cm_one_reproduces_the_monthly_route_weighted_percentile():
    cell_rr, counts = np.array([0.5, 1.0, 1.0, 2.0, 4.0]), np.array([3, 1, 2, 4, 1])
    monthly = percentile_in(cell_rr, cell_rr, counts.astype(float))
    rr = np.repeat(cell_rr, counts)
    assert np.allclose(score_day(_day(rr, ["trad"] * len(rr))).percentile, np.repeat(monthly, counts))


def test_fitted_cm_raises_rank_within_group_and_ranges_bracket():
    s = score_day(_day([1.0, 1.0, 1.2, 1.0], ["trad", "trad", "trad", "alpine"], cm=[1, 1.5, 1, 1],
                       lo=[1, 1.2, 1, 1], hi=[1.3, 1.9, 1.3, 1]))
    assert s.percentile[1] > s.percentile[2] > s.percentile[0]
    assert np.all(s.pct_q05 <= s.percentile) and np.all(s.percentile <= s.pct_q95)
    assert s.percentile[3] == 50.0


def test_bad_inputs_refuse():
    with pytest.raises(ValueError):
        score_day(_day([1.0, np.nan], ["trad"] * 2))
    with pytest.raises(ValueError):
        score_day(_day([1.0], ["trad"], cm=[0.9], lo=[0.9], hi=[1.0]))


def test_avalanche_danger_never_doubles_with_snow_factors():
    fl = factors_for("mountain")
    snowy = indicators(_dv(snow=5.0), "alpine", 0.0, False, fl)
    adopted = {("new_snow", "mountain"): Adopted(1.4, 1.2, 1.7)}
    assert cm_for(adopted, "alpine", snowy, fl, lead=0)[0] == 1.4
    adopted[("avalanche_danger", "mountain")] = Adopted(1.8, 1.4, 2.3)
    assert cm_for(adopted, "alpine", snowy, fl, lead=0)[0] == 1.0  # new snow yields to avalanche danger
