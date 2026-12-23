"""The conditions model (spec 2026-12-22 rev 2 §1): factors are estimated from accident days against control
days, never set by hand. Synthetic worlds with known effects check that the estimator recovers them, that a
null factor is not adopted, and that the adoption gates (Holm, exposed cases, exact-only direction, held-out
gain) hold. Plus the per-day ranking that uses the result."""

import math
from datetime import date

import numpy as np
import pytest

from app.ml.conditions_model import (CM_MAX, ConditionsEstimate, data_caps, FACTORS, FACTOR_BITS, LAPSE_C_PER_M, Adopted, Case, ConditionsConfig,
                                     DayValues, FactorResult, Stratum, build_strata, calendar_doy, cm_for, estimate,
                                     factors_for,
                                     fired, fit_clogit, fit_family, holm, indicators, referent_days, split_years)
from app.ml.daily import CM_SOURCE_CODES, DayInputs, forecast_confidence, percentile_in, score_day

FACS = factors_for("rock_family")
COL = {f.name: i for i, f in enumerate(FACS)}


def world(n, effects, *, rng, k=5, p=0.2, likely_share=0.0, years=(1995, 2024), late_effects=None):
    """Strata for the rock family in the standard design (a case day and its 3-4 same-month referents, k days):
    each factor holds on a day with probability p; the accident day is drawn among the stratum's days with
    probability proportional to exp(sum of log effects of the factors that hold). `late_effects` replaces the
    effects for case years from 2019 on (to test that selection uses only training years)."""
    out = []
    late = late_effects if late_effects is not None else effects
    for i in range(n):
        year = int(rng.integers(*years))
        eff = late if year >= 2019 else effects
        beta = np.array([math.log(eff.get(f.name, 1.0)) for f in FACS])
        X = np.zeros((k, len(FACS)))
        X[:, :] = rng.random((k, len(FACS))) < p
        X[:, COL["wet_sandstone"]] = 0.0  # dormant: no lithology yet
        w = np.exp(X @ beta)
        c = rng.choice(k, p=w / w.sum())
        X[[0, c]] = X[[c, 0]]
        likely = rng.random() < likely_share
        out.append(Stratum(i, year, likely, X, 0.5 if likely else 1.0))
    return {"rock_family": out, "mountain": []}


def by_name(est):
    return {f.factor: f for f in est.factors}


def test_recovers_a_known_effect_and_adopts_only_it():
    est = estimate(world(5000, {"wet_rock": 2.0}, rng=np.random.default_rng(1)))
    got = by_name(est)
    wet = got["wet_rock"]
    lo, hi = wet.ci
    assert lo < 2.0 < hi and wet.adopted and wet.multiplier == pytest.approx(wet.rr)
    assert not any(f.adopted for name, f in got.items() if name != "wet_rock")
    val = est.validation["rock_family"]
    assert val["selected_on_training"] == ["wet_rock"] and val["holdout_passed"] is True
    assert val["holdout"]["ll_gain"] > 0 and val["holdout"]["mean_case_prob"] > val["holdout"]["mean_case_prob_null"]
    assert est.adopted() == {("wet_rock", "rock_family"): pytest.approx(wet.rr)}


def test_no_effect_adopts_nothing_so_cm_stays_one():
    est = estimate(world(3000, {}, rng=np.random.default_rng(2)))
    assert est.adopted() == {}
    assert all(f.reason for f in est.factors)


def test_protective_factor_is_never_adopted():
    est = estimate(world(5000, {"snow_on_rock": 0.5}, rng=np.random.default_rng(3)))
    snow = by_name(est)["snow_on_rock"]
    assert snow.rr < 1 and not snow.adopted and snow.reason == "relative risk not above 1"


def test_too_few_exposed_cases_blocks_adoption():
    est = estimate(world(400, {"wet_rock": 3.0}, rng=np.random.default_rng(4), p=0.05),
                   config=ConditionsConfig(min_exposed_cases=100))
    wet = by_name(est)["wet_rock"]
    assert wet.n_exposed_cases < 100 and not wet.adopted


def test_multiplier_is_capped():
    est = estimate(world(4000, {"wet_rock": 6.0}, rng=np.random.default_rng(5)))
    wet = by_name(est)["wet_rock"]
    assert wet.adopted and wet.rr > CM_MAX and wet.multiplier == CM_MAX


def test_likely_dates_are_down_weighted_and_checked():
    est = estimate(world(5000, {"wet_rock": 2.0}, rng=np.random.default_rng(6), likely_share=0.1))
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


def test_referents_are_the_same_weekday_in_the_same_month_and_year():
    d = date(2015, 7, 14)  # a Tuesday
    same = referent_days(d)
    assert same == [date(2015, 7, 7), date(2015, 7, 21), date(2015, 7, 28)]
    cross = referent_days(d, "cross_year", years=2)
    assert {c.year for c in cross} == {2013, 2014, 2015, 2016, 2017}
    assert all(c.month == 7 and c.weekday() == d.weekday() and c != d for c in cross)
    assert all(c <= date(2015, 7, 21) for c in referent_days(d, last=date(2015, 7, 21)))


def test_calendar_doy_is_the_climatology_calendar_in_every_year():
    from app.pipelines.normals import calendar_doy as normals_doy

    for d in (date(2027, 3, 1), date(2028, 3, 1), date(2028, 2, 29), date(2026, 12, 31), date(2026, 1, 1)):
        assert calendar_doy(d) == normals_doy(d)
    assert calendar_doy(date(2027, 3, 1)) == 61 and date(2027, 3, 1).timetuple().tm_yday == 60


def test_selection_uses_training_years_only():
    # The effect exists only in the held-out years: training-year selection must not see it.
    est = estimate(world(5000, {}, rng=np.random.default_rng(8), late_effects={"wet_rock": 3.0}))
    wet = by_name(est)["wet_rock"]
    assert not wet.adopted
    assert est.validation["rock_family"]["selected_on_training"] == []
    train, test, cut = split_years([Stratum(i, y, False, np.zeros((2, 1))) for i, y in enumerate(range(2000, 2010))],
                                   0.2)
    assert cut == 2007 and {s.year for s in test} == {2008, 2009} and len(train) == 8


def test_holdout_is_judged_per_family():
    rock = world(5000, {"wet_rock": 2.0}, rng=np.random.default_rng(9))["rock_family"]
    mfacs = factors_for("mountain")
    rng = np.random.default_rng(10)
    mountain = [Stratum(i, int(rng.integers(1995, 2024)), False, (rng.random((5, len(mfacs))) < 0.2).astype(float))
                for i in range(2000)]
    est = estimate({"rock_family": rock, "mountain": mountain})
    assert set(est.validation) >= {"rock_family", "mountain"}
    assert est.validation["rock_family"]["holdout_passed"] is True
    assert est.validation["mountain"]["holdout_passed"] is False and not any(
        f.adopted for f in est.factors if f.family == "mountain")


def test_collinear_factor_is_flagged_and_the_rest_still_fit():
    ss = world(3000, {"wet_rock": 2.0}, rng=np.random.default_rng(11))["rock_family"]
    for s in ss:
        s.X[:, COL["heat"]] = s.X[:, COL["wind"]]  # two identical columns
    res = {r.factor: r for r in fit_family(ss, "rock_family")}
    assert "collinear" in res["wind"].reason or "collinear" in res["heat"].reason
    assert res["wet_rock"].beta is not None and res["wet_rock"].rr == pytest.approx(2.0, rel=0.2)


def test_sensitivity_designs_are_recorded_and_never_gate():
    primary = world(5000, {"wet_rock": 2.0}, rng=np.random.default_rng(12))
    alt = world(2000, {}, rng=np.random.default_rng(13))
    est = estimate(primary, sensitivity={"referents_cross_year": alt})
    wet = by_name(est)["wet_rock"]
    assert wet.adopted and "referents_cross_year" in wet.sensitivity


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
    assert cm_for(adopted, "trad", wet, fl, lead=2, miss_rate=lambda f, d: 0.001, miss_rate_max=0.0005)[2] == \
        pytest.approx(2.0 * 1.4)
    calm = indicators(_dv(), "trad", 0.0, False, fl)
    assert cm_for(adopted, "trad", calm, fl, lead=0) == (1.0, 1.0, 1.0, 0)
    assert cm_for({}, "trad", wet, fl, lead=3) == (1.0, 1.0, 1.0, 0)


def test_cm_is_capped():
    fl = factors_for("rock_family")
    adopted = {(f.name, "rock_family"): Adopted(2.0, 1.5, 2.5) for f in fl}
    v = indicators(_dv(precip=8.0, snow=2.0, tmax=30.0, gust=20.0, tmin=-5.0), "trad", 0.0, False, fl)
    cm, lo, hi, _ = cm_for(adopted, "trad", v, fl, lead=0)
    assert cm == CM_MAX and lo <= cm <= hi <= CM_MAX


def test_build_strata_keeps_other_accident_days_and_drops_missing():
    case = Case(1, "rock_family", "trad", date(2010, 6, 15), False, 0.0, False)
    refs = referent_days(case.day)
    missing = refs[0]

    def values(c, d):
        return None if d == missing else _dv(precip=8.0 if d == case.day else 0.0)

    s = build_strata([case], values)["rock_family"]
    assert len(s) == 1 and s[0].X.shape == (1 + len(refs) - 1, len(FACS))  # no trend column in the primary design
    assert s[0].X[0, COL["wet_rock"]] == 1.0 and s[0].X[1:, COL["wet_rock"]].sum() == 0
    assert build_strata([case], lambda c, d: None if d == case.day else _dv())["rock_family"] == []
    cross = build_strata([case], values, scheme="cross_year")["rock_family"]
    assert cross[0].X.shape[1] == len(FACS) + 1  # the trend term
    assert build_strata([case], values, config=ConditionsConfig(likely_weight=0.3))["rock_family"][0].weight == 1.0


def test_factor_bits_fit_a_smallint():
    assert len(FACTOR_BITS) == len(FACTORS) and max(FACTOR_BITS.values()) < 15


def test_forecast_confidence_by_lead():
    assert [forecast_confidence(i) for i in range(7)] == ["high", "high", "medium", "medium", "low", "low", "low"]
    assert [forecast_confidence(i, high_max=0, medium_max=5) for i in (0, 1, 5, 6)] == ["high", "medium", "medium",
                                                                                      "low"]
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


def test_factor_frequencies_count_only_evaluable_days():
    from app.ml.conditions_store import factor_frequencies

    freq = factor_frequencies([_dv(precip=8.0), _dv(), _dv(precip=None)])
    assert freq["wet_rock"] == (1, 2) and "wet_sandstone" not in freq


def _fake_family(fam, p_first):
    names = [f.name for f in factors_for(fam)]
    return [FactorResult(n, fam, 0.5 if i == 0 else 0.01, 0.1, p_first if i == 0 else 0.9, 1500, 200,
                         beta_exact_only=0.4) for i, n in enumerate(names)]


def test_holm_runs_across_every_family_not_per_family(monkeypatch):
    # p = 0.006: 6 tests (one family) -> Holm 0.036, adopted; 12 tests (both families) -> 0.072, not adopted.
    import app.ml.conditions_model as cmod

    monkeypatch.setattr(cmod, "fit_family", lambda ss, fam: _fake_family(fam, 0.006 if fam == "rock_family" else 0.9))
    monkeypatch.setattr(cmod, "heldout_score", lambda train, test, cols: {"ll_gain": 1.0})
    stratum = [Stratum(i, 2000 + i % 10, False, np.zeros((4, 1))) for i in range(20)]
    assert len(factors_for("rock_family")) == 6 and len(factors_for("mountain")) == 6
    one = by_name(cmod.estimate({"rock_family": stratum, "mountain": []}))["wet_rock"]
    assert one.adopted and one.p_holm == pytest.approx(0.036)
    both = cmod.estimate({"rock_family": stratum, "mountain": stratum})
    wet = next(f for f in both.factors if f.factor == "wet_rock")
    assert not wet.adopted and wet.p_holm == pytest.approx(0.072) and "Holm" in wet.reason



def _adopted_est(mults):
    return ConditionsEstimate([FactorResult(n, "rock_family", math.log(m), 0.05, 1e-6, 1000, 200, adopted=True,
                                            reason="adopted") for n, m in mults.items()])


def _case_rows(*patterns):
    """One stratum per case-day pattern of (wet_rock, snow_on_rock)."""
    out = []
    for i, (wet, snow) in enumerate(patterns):
        X = np.zeros((4, len(FACS)))
        X[0, COL["wet_rock"]], X[0, COL["snow_on_rock"]] = wet, snow
        X[1, COL["wet_rock"]] = X[1, COL["snow_on_rock"]] = 1.0  # a referent day with both: never counts
        out.append(Stratum(i, 2000, False, X))
    return {"rock_family": out, "mountain": []}


def test_cap_is_the_largest_combination_seen_on_an_accident_day():
    est = _adopted_est({"wet_rock": 1.5, "snow_on_rock": 1.6})
    # Both together on an accident day: the data support 1.5 x 1.6.
    assert data_caps(_case_rows((1, 0), (0, 1), (1, 1)), est)["rock_family"] == pytest.approx(2.4)
    # Never together on an accident day (only on a referent): the cap is the largest single one.
    caps = data_caps(_case_rows((1, 0), (0, 1)), est)
    assert caps == {"rock_family": pytest.approx(1.6), "mountain": 1.0}
    fl = factors_for("rock_family")
    adopted = {("wet_rock", "rock_family"): Adopted(1.5, 1.2, 1.8), ("snow_on_rock", "rock_family"): Adopted(1.6, 1.3, 2.0)}
    both = indicators(_dv(precip=8.0, snow=2.0), "trad", 0.0, False, fl)
    cm, lo, hi, mask = cm_for(adopted, "trad", both, fl, lead=0, cap=caps["rock_family"])
    assert cm == pytest.approx(1.6) and lo <= cm <= hi and fired(mask) == ["wet_rock", "snow_on_rock"]


def test_cap_never_exceeds_the_hard_bound_and_is_one_with_nothing_adopted():
    assert data_caps(_case_rows((1, 1)), _adopted_est({"wet_rock": 2.0, "snow_on_rock": 2.0}))["rock_family"] == CM_MAX
    assert data_caps(_case_rows((1, 1)), ConditionsEstimate([])) == {"rock_family": 1.0, "mountain": 1.0}


def test_estimate_records_its_data_cap():
    est = estimate(world(5000, {"wet_rock": 2.0}, rng=np.random.default_rng(1)))
    wet = by_name(est)["wet_rock"]
    assert wet.adopted and est.caps["rock_family"] == pytest.approx(wet.multiplier) and est.caps["mountain"] == 1.0
