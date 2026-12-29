import dataclasses
import json
import math

import numpy as np
import pytest

from app.ml import posterior
from app.ml import tuning as tuning_mod
from app.ml.cells import STATE_GROUPS
from app.ml.fixtures import fold_results_toy, synthetic_fold_data, synthetic_raw, toy_fold_result
from app.ml.metrics import interval_coverage, pit_coverage
from app.ml.model import Fitted, ModelParams
from app.ml.tuning import NEUTRAL, PHI_GRID, select_conf, select_d_star, select_phi, stability, tune


SMALL = 60  # areas: tune runs ~19 sweeps of 12 folds, so CI uses the small world


@pytest.fixture(scope="module")
def tuned31():
    return tune(synthetic_fold_data(seed=31, n_areas=SMALL))


def test_d_star_is_the_last_helpful_band():
    pooled, geo, dist = fold_results_toy(gain_by_band=(0.2, 0.1, -0.05, -0.1, -0.2))
    assert select_d_star(pooled, geo, dist) == np.quantile(dist, 0.5)


def test_d_star_zero_when_neighbours_never_help():
    pooled, geo, dist = fold_results_toy(gain_by_band=(-0.1,) * 5)
    assert select_d_star(pooled, geo, dist) == 0.0


def test_conf_selection_respects_coverage_and_monotone_error():
    good = fold_results_toy(calibrated=True)[0]
    assert select_conf(good, phi=1.0) is not None
    assert select_conf(fold_results_toy(calibrated=False)[0], phi=1.0) is None


def _tiers(spec, seed=0):
    """One FoldResult from (shape, cells, true-rate bias, tilt, deterministic) tiers. tilt bends the true
    rate with predicted risk (scale), so O/E runs low in low-risk bins and high in high-risk ones;
    deterministic counts are round(expected), far tighter than any posterior predicts."""
    rng = np.random.default_rng(seed)
    parts = []
    for a, n, bias, tilt, det in spec:
        shape = np.full(n, float(a))
        scale = rng.uniform(0.5, 2.0, n)
        theta = rng.gamma(shape, 1.0 / shape)
        obs = np.round(scale * bias) if det else rng.poisson(theta * scale * bias * (scale / 1.25) ** tilt)
        parts.append((shape, scale, np.asarray(obs, dtype=np.float64)))
    shape, scale, obs = (np.concatenate([p[i] for p in parts]) for i in range(3))
    return [toy_fold_result(shape, shape.copy(), scale, obs, np.zeros(shape.size))]


TIERS = [(40, 6000, 1.0, 0.0, False), (8, 2000, 1.0, 0.0, False), (2, 600, 1.0, 0.0, False)]


def test_select_conf_rejects_error_that_falls_as_confidence_drops():
    # The narrow tier (always "high") runs 12% hot: coverage still passes everywhere, but High's |log O/E|
    # beats the less confident levels' by far more than ERROR_ORDER_TOL, so every pair fails.
    hot = _tiers([(40, 6000, 1.12, 0.0, False), *TIERS[1:]])
    assert select_conf(hot, phi=1.0) is None


def test_error_order_allows_noise_within_tolerance():
    assert tuning_mod.errors_ordered([0.066, 0.065, 0.2])
    assert tuning_mod.errors_ordered([0.0, 0.0 - tuning_mod.ERROR_ORDER_TOL + 1e-9])
    assert not tuning_mod.errors_ordered([0.1, 0.05])


def test_select_conf_rejects_a_pair_whose_low_stratum_is_miscalibrated():
    # A very wide tier (ratio above 15) is "low" under every pair, and its O/E tilts with predicted risk,
    # so Low's decile calibration fails. Without that check (2, 15) wins: everything else is High/Medium.
    tilted = _tiers([*TIERS, (0.5, 3000, 1.2, 1.5, False)])
    assert select_conf(tilted, phi=1.0) is None


def test_select_conf_rejects_on_coverage_alone():
    # Deterministic counts: every level covers about 100% (> LEVEL_COVERAGE[1]) while O/E is the same in
    # every level and (2, 15) leaves Low empty, so only the coverage rule can reject.
    tight = _tiers([(a, n, b, t, True) for a, n, b, t, _ in TIERS])
    assert select_conf(tight, phi=1.0) is None


def test_level_coverage_admits_conservative_ranges():
    # Controller ruling: shown ranges run ~94-95% by design, so 0.96 must still pass.
    lo, hi = tuning_mod.LEVEL_COVERAGE
    assert lo == 0.85 and hi == 0.97


def _pooled(results):
    return {f: np.concatenate([getattr(r, f) for r in results]) for f in ("obs", "shape", "rate", "scale")}


def test_select_phi_judges_the_shown_union_interval():
    # Carry 1: the shown interval (posterior.interval90, union) on the count scale, never raw PIT of
    # the widened Gamma. Small shapes under true overdispersion make the two rules disagree: there the
    # widened Gamma alone pulls q95 down as phi grows, the union never does.
    res = fold_results_toy(tiers=((0.3, 3000), (0.1, 3000)), true_phi=2.0)[0]
    c = _pooled(res)
    union = {f: interval_coverage(c["obs"], c["shape"], c["rate"], c["scale"], f) for f in PHI_GRID}
    raw = {f: pit_coverage(c["obs"], c["shape"] / f, c["rate"] / f, c["scale"]) for f in PHI_GRID}
    by_union = min(PHI_GRID, key=lambda f: (abs(union[f] - 0.9), f))
    by_raw = min(PHI_GRID, key=lambda f: (abs(raw[f] - 0.9), f))
    assert by_union != by_raw
    assert select_phi(res) == by_union


def test_select_conf_judges_levels_by_the_shown_interval(monkeypatch):
    good = fold_results_toy(calibrated=True)[0]
    seen = []

    def never_covers(k, shape, rate, scale, phi, **kw):
        seen.append(phi)
        return 0.5

    monkeypatch.setattr(tuning_mod, "interval_coverage", never_covers)
    assert select_conf(good, phi=1.25) is None
    assert seen and set(seen) == {1.25}


def test_select_conf_levels_follow_the_evidence_gate(monkeypatch):
    # Levels are the shown ones: posterior.confidence_level with each cell's evidence, not width alone.
    good = fold_results_toy(calibrated=True)[0]
    bare = [dataclasses.replace(r, n_eff_geo=np.zeros_like(r.n_eff_geo), n_eff_feature=np.zeros_like(r.n_eff_feature))
            for r in good]
    calls = []
    real = tuning_mod.confidence_level

    def spy(ratio, insufficient, th, n_geo, n_feat, y_own):
        calls.append((n_geo, n_feat, y_own))
        return real(ratio, insufficient, th, n_geo, n_feat, y_own)

    monkeypatch.setattr(tuning_mod, "confidence_level", spy)
    select_conf(bare, phi=1.0)
    assert calls and all((g == 0).all() and (f == 0).all() for g, f, _ in calls)
    # No evidence: nothing is high or medium under any pair, so no pair is a selection (G4 fails;
    # until 2026-10-22 this returned the first pair with share 0, a vacuous pass).
    assert select_conf(bare, phi=1.0) is None


def test_phi_grid_is_posteriors_and_no_conf_is_none_never_inf():
    # Carry 3.
    assert PHI_GRID is posterior.PHI_GRID
    assert NEUTRAL.conf_high is None and NEUTRAL.conf_medium is None and math.isinf(NEUTRAL.d_star)
    th = tuning_mod.thresholds_from(d_star=1.5, conf=None, phi=2.0)
    assert th.conf_high is None and th.conf_medium is None
    th = tuning_mod.thresholds_from(d_star=1.5, conf=tuning_mod.ConfChoice(2.0, 6.0, 5.0, 2.0, 1.0), phi=2.0)
    assert (th.conf_high, th.conf_medium, th.n_high, th.n_geo, th.n_own) == (2.0, 6.0, 5.0, 2.0, 1.0)


def test_tune_is_deterministic(tuned31):
    again = tune(synthetic_fold_data(seed=31, n_areas=SMALL))
    assert again.thresholds == tuned31.thresholds
    assert again.params == tuned31.params and again.report == tuned31.report


def test_tune_reads_held_out_results_only(tuned31):
    # Carry 2 / G5: a spatial fold's held-out cells score with y_own = fit.y_train (zeros), so their
    # training-window counts cannot move any selection.
    fds = synthetic_fold_data(seed=31, n_areas=SMALL)
    bumped = []
    for fd in fds:
        if fd.fold.kind == "spatial":
            y = fd.train.y.copy()
            y[fd.test_mask] += 100.0
            fd = dataclasses.replace(fd, train=dataclasses.replace(fd.train, y=y))
        bumped.append(fd)
    out = tune(bumped)
    assert out.thresholds == tuned31.thresholds and out.report == tuned31.report


def test_tune_report_is_json_and_phi_on_grid(tuned31):
    th, rep = tuned31.thresholds, tuned31.report
    assert th.phi in PHI_GRID and th.phi <= max(PHI_GRID)
    assert rep["conf_selected"] is (th.conf_high is not None)
    json.dumps(rep, allow_nan=False)


def test_stability_passes_on_stable_synthetic_problem():
    # Tuned and tested on one world; rate_scale 5 gives enough incidents per cell that rankings rest
    # on data, not on which groups were drawn.
    params, th = tune(synthetic_fold_data(seed=32, rate_scale=5.0))[:2]
    s = stability(synthetic_raw(seed=32, rate_scale=5.0), params, th, cutoff=None, n_subsamples=5)
    assert s["passed"] and s["median_spearman"] >= 0.8
    assert s["n_subsamples"] == 5 and s["n_failed"] == 0 and s["method"] == "state_group_subsample"
    json.dumps(s, allow_nan=False)


def test_stability_fails_on_an_unstable_problem():
    # A fifth of the incidents: rankings within (group, month) now move with the draw.
    s = stability(synthetic_raw(seed=32, rate_scale=0.2), ModelParams(), NEUTRAL, cutoff=None, n_subsamples=5)
    assert not s["passed"] and s["n_failed"] == 0


def test_stability_holds_undrawn_groups_out_of_training(monkeypatch):
    # Undrawn state groups are held out like a spatial fold, never trained as accident-free.
    real = tuning_mod.fit_full
    seen = []

    def spy(raw, params, *, cutoff, states=None):
        out = real(raw, params, cutoff=cutoff, states=states)
        seen.append((states, out))
        return out

    monkeypatch.setattr(tuning_mod, "fit_full", spy)
    s = stability(synthetic_raw(seed=33, n_areas=60), ModelParams(), NEUTRAL, cutoff=None, n_subsamples=2)
    assert seen[0][0] is None and len(seen) == 3
    for states, (fit, cells, _) in seen[1:]:
        assert all(set(g) <= states or not set(g) & states for g in STATE_GROUPS.values())
        held = ~np.isin(np.asarray(cells.states)[cells.state_idx[cells.area_idx]], sorted(states))
        assert held.any() and not fit.train_mask[held].any() and fit.train_mask[~held].all()
    assert len(s["spearman"]) == 2


def test_stability_scores_with_training_counts_only(monkeypatch):
    # Carry 2: y_own is fit.y_train (zeros on held-out cells), never the window's counts. The stats
    # compare drawn cells only, so a counts.y leak would not move them; pin the call itself.
    real = Fitted.summarize
    checked = []

    def strict(self, cells, y_own, thresholds, y_own_evidence=None):
        assert np.array_equal(y_own, self.y_train)
        assert y_own_evidence is not None and np.array_equal(y_own_evidence, self.evidence_train)
        checked.append(bool((~self.train_mask).any()))
        return real(self, cells, y_own, thresholds, y_own_evidence)

    monkeypatch.setattr(Fitted, "summarize", strict)
    stability(synthetic_raw(seed=33, n_areas=60), ModelParams(), NEUTRAL, cutoff=None, n_subsamples=2)
    assert checked == [False, True, True]


def test_select_conf_refuses_when_no_cell_is_high_or_medium(monkeypatch):
    good = fold_results_toy(calibrated=True)[0]
    assert select_conf(good, phi=1.0) is not None

    def all_low(ratio, insufficient, th, n_geo, n_feat, y_own):
        return np.where(insufficient, "insufficient", "low")

    monkeypatch.setattr(tuning_mod, "confidence_level", all_low)
    # Every pair would pass on its Low stratum alone with share 0: none is a selection, so
    # conf_selected is False and G4 fails rather than passing vacuously.
    assert select_conf(good, phi=1.0) is None



def test_evidence_gate_is_tuned_not_fixed(tuned31):
    """Owner ruling 2026-12-22: the gate on "high" comes from the same held-out coverage test as the width
    cut-points; its values come from the search grids and are reported with the version."""
    _, th, report = tuned31
    if report["conf_selected"]:
        assert th.n_high in tuning_mod.N_HIGH_GRID and th.n_geo in tuning_mod.N_GEO_GRID
        assert th.n_own in tuning_mod.N_OWN_GRID
    assert (report["n_high"], report["n_geo"], report["n_own"]) == (th.n_high, th.n_geo, th.n_own)


def test_gate_selection_takes_the_largest_confident_share_then_the_stricter_gate(monkeypatch):
    good = fold_results_toy(calibrated=True)[0]

    def fake_levels(ratio, insufficient, th, n_geo, n_feat, y_own):
        # A loose gate (n_high < 5) rates every cell high; a strict one only half; both pass the checks
        # unless the gate is off entirely (n_high == 0), which here breaks coverage.
        out = np.full(ratio.shape, "medium", dtype=object)
        out[: len(out) // 2 if th.n_high >= 5 else len(out)] = "high"
        return out

    monkeypatch.setattr(tuning_mod, "confidence_level", fake_levels)
    monkeypatch.setattr(tuning_mod, "_levels_pass", lambda R, conf, keep, phi, **kw: True)
    pick = select_conf(good, phi=1.0)
    # Every candidate rates all cells high or medium (equal share), so the strictest gate wins the tie,
    # and the smallest t_high pair is kept.
    assert pick == tuning_mod.ConfChoice(2.0, 3.0, max(tuning_mod.N_HIGH_GRID), max(tuning_mod.N_GEO_GRID),
                                         max(tuning_mod.N_OWN_GRID))

    def fake_levels_share(ratio, insufficient, th, n_geo, n_feat, y_own):
        # Now a stricter gate rates fewer cells high or medium at all: the loosest passing gate wins.
        out = np.full(ratio.shape, "low", dtype=object)
        out[: max(1, len(out) // (2 if th.n_high >= 5 else 1))] = "high"
        return out

    monkeypatch.setattr(tuning_mod, "confidence_level", fake_levels_share)
    monkeypatch.setattr(tuning_mod, "_levels_pass", lambda R, conf, keep, phi, **kw: True)
    assert select_conf(good, phi=1.0).n_high < 5


def test_no_passing_gate_disables_both_levels(monkeypatch):
    monkeypatch.setattr(tuning_mod, "_levels_pass", lambda R, conf, keep, phi, **kw: False)
    assert select_conf(fold_results_toy(calibrated=True)[0], phi=1.0) is None



def test_the_gate_can_never_be_tuned_off():
    assert 0.0 not in tuning_mod.N_HIGH_GRID and 0.0 not in tuning_mod.N_OWN_GRID
    assert min(tuning_mod.N_HIGH_GRID) > 0 and min(tuning_mod.N_OWN_GRID) > 0


def test_levels_must_also_cover_on_borrowed_evidence_only_cells(monkeypatch):
    good = fold_results_toy(calibrated=True)[0]
    R = tuning_mod._cat(good)
    # The toy has no own incidents anywhere; give half the cells some so there is a borrowed-only subgroup.
    R = dataclasses.replace(R, y_own_evidence=np.where(np.arange(len(R.y_own_evidence)) % 2 == 0, 1.0, 0.0))
    keep = ~R.insufficient
    conf = np.where(keep, "high", "insufficient").astype(object)

    # Pooled coverage is fine; the borrowed-only subgroup (y_own_evidence == 0) is badly under-covered.
    def fake_cov(obs, shape, rate, scale, phi):
        return 0.30 if len(obs) == int((keep & (R.y_own_evidence <= 0)).sum()) else 0.90

    monkeypatch.setattr(tuning_mod, "interval_coverage", fake_cov)
    monkeypatch.setattr(tuning_mod, "calibration", lambda mu, obs: type("C", (), {"passed": True})())
    assert (R.y_own_evidence <= 0).any() and (R.y_own_evidence > 0).any()
    assert tuning_mod._levels_pass(R, conf, keep, 1.0) is False
    # With every cell carrying own-incident mass there is no borrowed subgroup to fail.
    R2 = dataclasses.replace(R, y_own_evidence=np.ones_like(R.y_own_evidence))
    assert tuning_mod._levels_pass(R2, conf, keep, 1.0) is True


def test_nested_cv_selects_without_the_outer_fold(monkeypatch):
    good = [fold_results_toy(calibrated=True, seed=s)[0][0] for s in range(3)]  # three distinct folds
    seen = []
    real = tuning_mod.select_conf

    def spy(results, phi, *, d_star=math.inf):
        seen.append({id(r) for r in results})
        return real(results, phi, d_star=d_star)

    monkeypatch.setattr(tuning_mod, "select_conf", spy)
    out = tuning_mod.nested_conf_coverage(good, 1.0)
    assert len(out["picks"]) == len(good) == len(seen)
    for k, ids in enumerate(seen):
        assert id(good[k]) not in ids and len(ids) == len(good) - 1
    for lvl, cov in out["outer_coverage"].items():
        assert cov is None or 0.0 <= cov <= 1.0


def test_tune_records_nested_coverage(tuned31):
    nested = tuned31.report["conf_nested_cv"]
    assert set(nested["outer_coverage"]) == {"high", "medium", "low"} and nested["picks"]
    json.dumps(nested)  # it goes into the model card


def _nested_with(monkeypatch, per_fold):
    """nested_conf_coverage with each outer fold's per-level coverage and expected count fixed."""
    folds = [fold_results_toy(calibrated=True, seed=s)[0][0] for s in range(len(per_fold))]
    by_id = {id(f): v for f, v in zip(folds, per_fold)}
    monkeypatch.setattr(tuning_mod, "select_conf", lambda results, phi, d_star=math.inf: None)
    monkeypatch.setattr(tuning_mod, "level_coverage", lambda results, th: by_id[id(results[0])])
    return tuning_mod.nested_conf_coverage(folds, 1.0)


def _lv(high, medium, low, exp=40.0):
    return {"high": high, "medium": medium, "low": low, "high_expected": exp, "medium_expected": exp,
            "low_expected": exp}


def test_nested_verdict_passes_inside_the_range(monkeypatch):
    out = _nested_with(monkeypatch, [_lv(0.90, 0.91, 0.93), _lv(0.88, 0.92, 0.94)])
    assert out["passed"] and out["failures"] == [] and out["skipped_levels"] == []
    assert out["outer_coverage"]["high"] == pytest.approx(0.89)


def test_nested_verdict_blocks_outside_the_range(monkeypatch):
    out = _nested_with(monkeypatch, [_lv(0.70, 0.91, 0.93), _lv(0.74, 0.92, 0.99)])
    assert not out["passed"]
    assert any(f.startswith("high: outer-fold coverage 0.720") for f in out["failures"])
    assert len(out["failures"]) == 1  # low pools to 0.96, inside the range


def test_nested_verdict_skips_thin_levels(monkeypatch):
    # High has only 2 x 5 = 10 expected incidents (< MIN_LEVEL_EXPECTED): too thin to judge, so skipped.
    thin = {**_lv(0.50, 0.91, 0.93), "high_expected": 5.0}
    out = _nested_with(monkeypatch, [thin, thin])
    assert out["passed"] and out["skipped_levels"] == ["high"]


def test_borrowed_coverage_diagnostic_reports_each_level():
    good = fold_results_toy(calibrated=True)[0]
    th = tuning_mod.thresholds_from(d_star=math.inf, conf=tuning_mod.ConfChoice(2.0, 6.0, 5.0, 2.0, 1.0), phi=1.0)
    out = tuning_mod.borrowed_coverage(good, th)
    assert set(out) == {"high", "medium", "low"}
    assert sum(v["cells"] for v in out.values()) == int((~tuning_mod._cat(good).insufficient).sum())
    for v in out.values():
        assert v["coverage"] is None or 0.0 <= v["coverage"] <= 1.0


def test_tune_reports_borrowed_coverage(tuned31):
    diag = tuned31.report["conf_borrowed_coverage"]
    assert diag["thresholds"] in ("selected", "pooled-only pick", "none") and set(diag) >= {"high", "medium", "low"}
    json.dumps(diag)
