"""Owner ruling 2026-12-23: a likely-dated accident counts 1.0 in the risk numbers but only
DatePolicy.likely_evidence_weight (0.8) toward the evidence behind the confidence word."""
import dataclasses
import functools
from datetime import date, timedelta

import numpy as np
import pytest

from app.ml.backtest import fit_full, prepare, run_fold
from app.ml.dataset import DEFAULT_DATE_POLICY, DatePolicy, assemble_cells, count_incidents
from app.ml.fixtures import FIXTURE_GATES, permute_problem, synthetic_problem, synthetic_raw
from app.ml.folds import rolling_folds
from app.ml.incidents import LIKELY_DATE_FLAG, Placement
from app.ml.model import ModelParams, fit_model
from app.ml.posterior import Thresholds as _Thresholds
from tests.ml.test_dataset_assemble import AREAS, PATHS, _exposure, _static

# #71 made the evidence gates required (tuned, never hand-set); these tests keep the fixture values.
Thresholds = functools.partial(_Thresholds, **FIXTURE_GATES)
TH = Thresholds(d_star=float("inf"), conf_high=3.0, conf_medium=None, phi=1.5)
RISK = ("rr_mean", "rr_q05", "rr_q95", "percentile", "pct_q05", "pct_q95", "per10k_mean", "per10k_q05", "per10k_q95")


def _day(aid, flags=frozenset()):
    lo = date(2010, 7, 4)
    return Placement(aid, "cell", "route_link", 900000110, "CO", (("trad", 1.0),), 7, lo, lo + timedelta(days=1),
                     1.0, flags)


def test_default_policy_counts_likely_as_evidence_at_0_8():
    assert DEFAULT_DATE_POLICY.likely_weight == 1.0 and DEFAULT_DATE_POLICY.likely_evidence_weight == 0.8
    for bad in (1.2, 0.0):
        with pytest.raises(ValueError, match="likely_evidence_weight"):
            DatePolicy(likely_evidence_weight=bad)


def test_count_incidents_weights_likely_days_in_evidence_only():
    cells = assemble_cells(_exposure(), _static(), AREAS, PATHS)
    c = count_incidents([_day(1), _day(2, frozenset({LIKELY_DATE_FLAG}))], cells,
                        start=date(2004, 1, 1), end=date(2027, 1, 1))
    i = cells.index[(900000110, 1, 7)]
    assert c.y[i] == pytest.approx(2.0) and c.placed["cell"] == pytest.approx(2.0)
    assert c.evidence[i] == pytest.approx(1.8) and c.evidence.sum() == pytest.approx(1.8)
    full = count_incidents([_day(1), _day(2, frozenset({LIKELY_DATE_FLAG}))], cells,
                           start=date(2004, 1, 1), end=date(2027, 1, 1),
                           policy=DatePolicy(likely_evidence_weight=1.0))
    np.testing.assert_array_equal(full.y, c.y)
    np.testing.assert_array_equal(full.evidence, full.y)


def _scaled(counts, share):
    return dataclasses.replace(counts, y_evidence=counts.y * share)


def test_evidence_scales_n_eff_and_leaves_risk_unchanged():
    cells, counts = synthetic_problem(seed=41)
    base = fit_model(cells, counts, ModelParams())
    ev = fit_model(cells, _scaled(counts, 0.8), ModelParams())
    s0 = base.summarize(cells, base.y_train, TH, base.evidence_train)
    s1 = ev.summarize(cells, ev.y_train, TH, ev.evidence_train)
    for name in RISK:
        np.testing.assert_array_equal(getattr(s1, name), getattr(s0, name), err_msg=name)
    # n_eff is linear in the evidence mass with the fit's own weights, so every-incident-likely is exactly 0.8x.
    np.testing.assert_allclose(s1.n_eff_geo, 0.8 * s0.n_eff_geo, rtol=1e-12)
    np.testing.assert_allclose(s1.n_eff_feature, 0.8 * s0.n_eff_feature, rtol=1e-12)
    np.testing.assert_array_equal(s1.insufficient, s0.insufficient)


def test_high_held_only_by_likely_evidence_drops():
    cells, counts = synthetic_problem(seed=42)
    base = fit_model(cells, counts, ModelParams())
    ev = fit_model(cells, _scaled(counts, 0.8), ModelParams())
    wide = Thresholds(d_star=float("inf"), conf_high=1e6, conf_medium=1e6, phi=1.5, n_geo=0.0)
    s0 = base.summarize(cells, base.y_train, wide, base.evidence_train)
    total = s0.n_eff_geo + s0.n_eff_feature
    top = int(np.nanargmax(total))
    th = dataclasses.replace(wide, n_high=0.9 * float(total[top]))
    s0 = base.summarize(cells, base.y_train, th, base.evidence_train)
    s1 = ev.summarize(cells, ev.y_train, th, ev.evidence_train)
    assert s0.conf_level[top] == "high" and s1.conf_level[top] == "medium"
    np.testing.assert_array_equal(s1.rr_mean, s0.rr_mean)
    # Down-weighting only ever lowers a level.
    rank = {"insufficient": 0, "low": 1, "medium": 2, "high": 3}
    assert all(rank[b] <= rank[a] for a, b in zip(s0.conf_level, s1.conf_level))


def test_evidence_survives_row_permutation():
    cells, counts = synthetic_problem(seed=43)
    counts = _scaled(counts, 0.8)
    perm = np.random.default_rng(1).permutation(cells.n)
    pc, pk = permute_problem(cells, counts, perm)
    a = fit_model(cells, counts, ModelParams()).summarize(cells, counts.y, TH, counts.evidence)
    b = fit_model(pc, pk, ModelParams()).summarize(pc, pk.y, TH, pk.evidence)
    np.testing.assert_allclose(b.n_eff_geo, a.n_eff_geo[perm], rtol=1e-9)


def test_evidence_above_counts_is_refused():
    cells, counts = synthetic_problem(seed=44)
    with pytest.raises(ValueError, match="exceeds the counts"):
        fit_model(cells, dataclasses.replace(counts, y_evidence=counts.y + 1.0), ModelParams())


def test_fit_full_reads_likely_flags_through_the_default_policy():
    raw = synthetic_raw(seed=45, n_areas=60)
    likely = _marked(raw)
    f0, c0, k0 = fit_full(raw, ModelParams(), cutoff=None)
    f1, c1, k1 = fit_full(likely, ModelParams(), cutoff=None)
    np.testing.assert_array_equal(k1.y, k0.y)
    assert k1.evidence.sum() < k1.y.sum()
    s0 = f0.summarize(c0, f0.y_train, TH, f0.evidence_train)
    s1 = f1.summarize(c1, f1.y_train, TH, f1.evidence_train)
    np.testing.assert_array_equal(s1.rr_mean, s0.rr_mean)
    ok = ~s0.insufficient
    assert np.all(s1.n_eff_geo[ok] <= s0.n_eff_geo[ok] + 1e-12)
    assert np.any(s1.n_eff_geo[ok] < s0.n_eff_geo[ok] - 1e-9)


def test_own_incident_arm_alone_drops_a_single_likely_incident():
    # n_geo out of reach (Thresholds refuses inf) and n_high = 0 leave only y_own >= n_own deciding "high".
    cells, counts = synthetic_problem(seed=46)
    base = fit_model(cells, counts, ModelParams())
    ev = fit_model(cells, _scaled(counts, 0.8), ModelParams())
    th = Thresholds(d_star=float("inf"), conf_high=1e6, conf_medium=1e6, phi=1.5, n_high=0.0,
                    n_geo=1e12, n_own=1.0)
    s0 = base.summarize(cells, base.y_train, th, base.evidence_train)
    s1 = ev.summarize(cells, ev.y_train, th, ev.evidence_train)
    one, two, none = counts.y == 1.0, counts.y >= 2.0, counts.y == 0.0
    assert one.any() and two.any()
    assert set(s0.conf_level[one]) == {"high"} and set(s1.conf_level[one]) == {"medium"}
    assert set(s0.conf_level[two]) == set(s1.conf_level[two]) == {"high"}
    assert "high" not in set(s1.conf_level[none])
    np.testing.assert_array_equal(s1.rr_mean, s0.rr_mean)


def test_run_fold_carries_evidence_into_the_fold_result():
    raw = _marked(synthetic_raw(seed=47, n_areas=60))
    fd = prepare(raw, rolling_folds()[1])
    r = run_fold(fd, ModelParams(), TH)
    t = np.flatnonzero(fd.test_mask)
    np.testing.assert_allclose(r.y_own_evidence, np.where(fd.train_mask, fd.train.evidence, 0.0)[t])
    assert np.any(r.y_own_evidence < np.where(fd.train_mask, fd.train.y, 0.0)[t] - 1e-9)


def test_to_bundle_needs_y_own_and_its_evidence_together():
    cells, counts = synthetic_problem(seed=48)
    fit = fit_model(cells, counts, ModelParams())
    with pytest.raises(ValueError, match="together"):
        fit.to_bundle("v", TH, cells, y_own=fit.y_train)
    with pytest.raises(ValueError, match="together"):
        fit.to_bundle("v", TH, cells, y_own_evidence=fit.evidence_train)


def _marked(raw):
    rng = np.random.default_rng(0)
    return dataclasses.replace(raw, placements=[
        dataclasses.replace(p, flags=p.flags | {LIKELY_DATE_FLAG})
        if p.level == "cell" and p.month is not None and rng.random() < 0.4 else p for p in raw.placements])
