"""Daily scores (spec 2026-12-22): the CM rules proposal, lead-time treatment and per-day ranking. Pure."""

import numpy as np
import pytest

from app.ml.daily import (CM_SOURCE_CODES, LEAD_WEIGHTS, DayInputs, band, forecast_confidence, lead_cm,
                          percentile_in, score_day)
from app.ml.rules import CM_MAX, RULE_BITS, DayWeather, apply_rules, fired

NAN = np.nan


def wx(n=1, **kw):
    base = dict(tmax=15.0, tmin=5.0, rain=0.0, snow=0.0, gust=3.0, code=1.0, prob=NAN, rain_prev=0.0, snow_prev=0.0)
    base.update(kw)
    return DayWeather(**{k: np.full(n, v, dtype=np.float64) for k, v in base.items()})


def cm(group, sandstone=None, **kw):
    r = apply_rules(wx(**kw), group, None if sandstone is None else np.array([sandstone]))
    return float(r.cm[0]), fired(int(r.mask[0]))


def test_a_fair_day_is_exactly_the_baseline_for_every_group():
    for g in ("sport", "trad", "rock", "alpine"):
        assert cm(g) == (1.0, [])
    for g in ("ice", "mixed"):  # a fair ice day is cold and stays frozen
        assert cm(g, tmax=-4.0, tmin=-12.0) == (1.0, [])


def test_missing_inputs_contribute_one_never_zero():
    all_nan = {k: NAN for k in ("tmax", "tmin", "rain", "snow", "gust", "code", "prob", "rain_prev", "snow_prev")}
    for g in ("trad", "alpine", "ice"):
        assert cm(g, **all_nan) == (1.0, [])


@pytest.mark.parametrize("group,kw,expected,rules", [
    ("trad", {"code": 95.0}, 1.5, ["thunderstorm"]),
    ("alpine", {"code": 99.0}, 1.8, ["thunderstorm"]),
    ("sport", {"rain": 3.0}, 1.2, ["wet_rock"]),
    ("sport", {"rain": 12.0}, 1.4, ["wet_rock"]),
    ("trad", {"snow": 2.0}, 1.2, ["snow_on_rock"]),
    ("alpine", {"snow": 20.0}, 1.3, ["new_snow"]),
    ("ice", {"snow": 10.0, "snow_prev": 25.0, "tmax": -5.0, "tmin": -10.0}, 1.6, ["new_snow"]),
    ("alpine", {"tmin": -3.0, "tmax": 4.0}, 1.15, ["freeze_thaw"]),
    ("ice", {"tmin": 1.0, "tmax": 6.0}, 1.4, ["warm_ice"]),
    ("trad", {"tmax": 33.0, "tmin": 20.0}, 1.1, ["heat"]),
    ("alpine", {"tmax": 26.0, "tmin": 12.0}, 1.2, ["heat"]),
    ("trad", {"tmax": -16.0, "tmin": -25.0}, 1.2, ["cold"]),
    ("trad", {"gust": 16.0}, 1.1, ["wind"]),
    ("mixed", {"gust": 21.0, "tmax": -5.0, "tmin": -8.0}, 1.5, ["wind"]),
])
def test_each_rule_fires_alone_with_its_proposed_multiplier(group, kw, expected, rules):
    value, names = cm(group, **kw)
    assert value == pytest.approx(expected) and names == rules


def test_rules_belong_to_their_groups():
    assert cm("alpine", rain=15.0) == (1.0, [])      # wet rock is a rock-group rule
    assert cm("trad", tmin=-3.0, tmax=4.0) == (1.0, [])  # freeze-thaw is a mountain rule
    assert cm("alpine", tmin=1.0, tmax=8.0) == (1.0, [])  # warm ice is ice/mixed only


def test_probability_weights_precipitation_and_thunder_only():
    assert cm("trad", code=95.0, prob=30.0)[0] == pytest.approx(1.15)
    assert cm("trad", rain=12.0, prob=50.0)[0] == pytest.approx(1.2)
    assert cm("trad", gust=16.0, prob=0.0)[0] == pytest.approx(1.1)


def test_a_missing_yesterday_is_a_lower_bound_not_unknown():
    assert cm("alpine", snow=31.0, snow_prev=NAN)[0] == pytest.approx(1.6)
    assert cm("alpine", snow=NAN, snow_prev=NAN)[0] == 1.0


def test_wet_sandstone_needs_lithology_and_48h_rain():
    assert cm("trad", sandstone=True, rain=1.0, rain_prev=5.0) == (pytest.approx(1.3), ["wet_sandstone"])
    assert cm("trad", sandstone=False, rain=1.0, rain_prev=5.0) == (1.0, [])


def test_product_is_capped():
    value, names = cm("alpine", code=95.0, snow=40.0, tmin=-30.0, tmax=-16.0, gust=25.0)
    assert value == CM_MAX and set(names) == {"thunderstorm", "new_snow", "cold", "wind"}


def test_unknown_group_refuses():
    with pytest.raises(ValueError):
        apply_rules(wx(), "boulder")


def test_rule_bits_are_unique_and_fit_a_smallint():
    assert len(set(RULE_BITS.values())) == len(RULE_BITS) and max(RULE_BITS.values()) < 15


def test_lead_weights_shrink_and_band_widens():
    assert list(LEAD_WEIGHTS) == sorted(LEAD_WEIGHTS, reverse=True) and LEAD_WEIGHTS[0] == 1.0
    assert [band(i) for i in range(7)] == sorted(band(i) for i in range(7))
    raw = np.array([1.0, 2.0, CM_MAX])
    widths = []
    for lead in range(7):
        eff, lo, hi = lead_cm(raw, lead)
        assert np.all(lo >= 1.0) and np.all(lo <= eff) and np.all(eff <= hi) and np.all(hi <= CM_MAX)
        widths.append(float(hi[0] - lo[0]))
    assert widths == sorted(widths) and widths[0] > 0
    assert lead_cm(raw, 6)[0][1] < lead_cm(raw, 0)[0][1]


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


def _inputs(rr, groups, cells, weather, has, lead=0):
    n = len(rr)
    rr = np.asarray(rr, dtype=np.float64)
    return DayInputs(route_id=np.arange(900000001, 900000001 + n, dtype=np.int64), group=np.array(groups),
                     cell=np.asarray(cells, dtype=np.int64), sandstone=np.zeros(n, dtype=bool), rr_mean=rr,
                     rr_q05=rr * 0.5, rr_q95=rr * 2.0, weather=weather, has_forecast=np.asarray(has), lead=lead)


def test_cm_one_reproduces_the_monthly_route_weighted_percentile():
    # Cells of the trainer hold several routes sharing one RR; the trainer weights by n_routes.
    cell_rr, counts = np.array([0.5, 1.0, 1.0, 2.0, 4.0]), np.array([3, 1, 2, 4, 1])
    monthly = percentile_in(cell_rr, cell_rr, counts.astype(float))
    rr = np.repeat(cell_rr, counts)
    d = _inputs(rr, ["trad"] * len(rr), [0] * len(rr), wx(1), [True])
    for enabled in (False, True):
        s = score_day(d, rules_enabled=enabled)  # a fair day: rules leave CM at 1
        assert np.allclose(s.percentile, np.repeat(monthly, counts))


def test_bad_weather_raises_rank_within_the_group_and_ranges_bracket():
    weather = DayWeather(**{k: np.array([a, b]) for k, (a, b) in {
        "tmax": (15.0, 15.0), "tmin": (5.0, 5.0), "rain": (0.0, 0.0), "snow": (0.0, 0.0), "gust": (3.0, 3.0),
        "code": (1.0, 95.0), "prob": (NAN, NAN), "rain_prev": (0.0, 0.0), "snow_prev": (0.0, 0.0)}.items()})
    d = _inputs([1.0, 1.0, 1.2, 1.0], ["trad", "trad", "trad", "alpine"], [0, 1, 0, 1], weather, [True, True])
    s = score_day(d, rules_enabled=True)
    assert s.percentile[1] > s.percentile[2] > s.percentile[0]
    assert s.cm[1] == pytest.approx(1.5) and s.cm[3] == pytest.approx(1.8)
    assert np.all(s.pct_q05 <= s.percentile) and np.all(s.percentile <= s.pct_q95)
    assert s.percentile[3] == 50.0  # alone in its group: ranked only against alpine routes


def test_disabled_and_no_forecast_are_cm_one_without_band():
    weather = wx(2, code=95.0)
    d = _inputs([1.0, 2.0, 3.0], ["trad"] * 3, [0, 1, -1], weather, [True, False], lead=4)
    off = score_day(d, rules_enabled=False)
    assert np.all(off.cm == 1.0) and np.all(off.cm_hi == 1.0)
    assert set(off.cm_source) == {CM_SOURCE_CODES["disabled"]} and np.all(off.rule_mask == 0)
    on = score_day(d, rules_enabled=True)
    assert list(on.cm_source) == [CM_SOURCE_CODES["rules"], CM_SOURCE_CODES["no_forecast"],
                                  CM_SOURCE_CODES["no_forecast"]]
    assert on.cm[0] > 1.0 and on.cm[1] == on.cm[2] == 1.0 and on.cm_hi[1] == 1.0


def test_insufficient_or_bad_rr_refuses():
    d = _inputs([1.0, NAN], ["trad"] * 2, [0, 0], wx(1), [True])
    with pytest.raises(ValueError):
        score_day(d, rules_enabled=True)
