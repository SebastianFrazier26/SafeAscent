"""CV selection of everything a version freezes (P3 M6 as amended by A:151; G5): archetype K and
weights, phi, d*, confidence thresholds, plus state-group subsample stability. Only held-out fold results
(backtest.run_fold, which scores with y_own = fit.y_train and gates "high" on its evidence twin,
fit.evidence_train) are read, so nothing is tuned on data it later scores.

Coverage is always the shown interval (posterior.interval90, the nominal/widened union) on the count
scale, via metrics.interval_coverage, never raw PIT of the widened Gamma. Because the union only ever
widens, phi = 1 already over-covers on conservative ranges and is then the pick; nothing here narrows
an interval below interval90."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from itertools import combinations
from typing import Any, NamedTuple

import numpy as np
from numpy.typing import NDArray

from app.ml.backtest import FoldData, FoldResult, RawData, fit_full, run_fold
from app.ml.cells import STATE_GROUPS
from app.ml.metrics import calibration, interval_coverage, mean_log_score, nb_logpmf, spearman
from app.ml.model import Fitted, ModelFitError, ModelParams
from app.ml.dataset import CellData
from app.ml.posterior import PHI_GRID, Thresholds, confidence_level, insufficient_mask, interval90, percentile_in
from app.services.risk_bands import RISK_BAND_THRESHOLDS

__all__ = ["K_GRID", "WEIGHT_GRID", "PHI_GRID", "RATIO_GRID", "N_HIGH_GRID", "N_GEO_GRID", "N_OWN_GRID", "NEUTRAL",
           "ConfChoice", "TuneResult", "select_conf",
           "errors_ordered", "select_d_star", "select_phi", "stability", "thresholds_from", "tune"]

F64 = NDArray[np.float64]
K_GRID = (8, 16, 32, 64)
WEIGHT_GRID = (0.0, 1.0, 2.0)
RATIO_GRID = (2.0, 3.0, 4.0, 6.0, 8.0, 10.0, 15.0)
# Search grids for the evidence gate on "high" (owner ruling 2026-12-22: no hand-set gate). Like RATIO_GRID
# they only bound the search; select_conf picks the values on held-out folds. n_high and n_own have no 0: the
# gate must always ask for some evidence and some own-incident mass, so tuning can never switch it off (review
# of #71). n_geo 0 is kept: it only lets the own-incident arm decide.
N_HIGH_GRID = (1.0, 2.0, 5.0, 10.0, 20.0)
N_GEO_GRID = (0.0, 1.0, 2.0, 5.0, 10.0)
N_OWN_GRID = (0.5, 1.0, 2.0)
BAND_QUANTILES = (0.0, 0.25, 0.5, 0.75, 0.9, 1.0)
TARGET_COVERAGE = 0.90
# Shown ranges are deliberately conservative (about 94-95% of a nominal 90%); a 0.95 ceiling would fail
# G4 on that drift alone, which is not miscalibration (controller ruling, Task 18 review).
LEVEL_COVERAGE = (0.85, 0.97)
# Pooled |log O/E| carries sampling noise; a level may beat the less confident one by this much.
ERROR_ORDER_TOL = 0.01
MIN_BAND_EXPECTED = 20.0
MIN_LEVEL_EXPECTED = 20.0
MIN_LOW_CALIBRATION_EXPECTED = 50.0
WEIGHT_GAIN_MIN = 0.001  # mean log score is per cell, so this is a per-cell gain
STABLE_SPEARMAN = 0.8
STABLE_CHURN = 0.10
# Disabled conf levels are None (posterior refuses inf); d_star inf never grays by distance, so the
# sweeps score every held-out cell.
# With both levels disabled the gate decides nothing, so its zeros are inert.
NEUTRAL = Thresholds(d_star=math.inf, conf_high=None, conf_medium=None, phi=1.0, n_high=0.0, n_geo=0.0, n_own=0.0)


class ConfChoice(NamedTuple):
    t_high: float
    t_medium: float
    n_high: float
    n_geo: float
    n_own: float


class TuneResult(NamedTuple):
    params: ModelParams
    thresholds: Thresholds
    report: dict[str, Any]


@dataclass(frozen=True)
class _Pooled:
    obs: F64
    shape: F64
    rate: F64
    scale: F64
    mu: F64
    routes: F64
    evidence_dist: F64
    insufficient: NDArray[np.bool_]
    geo_evidence: NDArray[np.bool_]
    n_eff_geo: F64
    n_eff_feature: F64
    y_own_evidence: F64


_FIELDS = {"obs": "obs", "shape": "shape", "rate": "rate", "scale": "scale", "mu": "mu_point", "routes": "routes",
           "evidence_dist": "evidence_dist", "insufficient": "insufficient", "geo_evidence": "geo_evidence",
           "n_eff_geo": "n_eff_geo", "n_eff_feature": "n_eff_feature", "y_own_evidence": "y_own_evidence"}


def _cat(results: list[FoldResult]) -> _Pooled:
    if not results:
        raise ValueError("no fold results to select on")
    return _Pooled(**{k: np.concatenate([getattr(r, f) for r in results]) for k, f in _FIELDS.items()})


def thresholds_from(*, d_star: float, conf: ConfChoice | None, phi: float) -> Thresholds:
    """No selection disables both levels (None): every sufficient cell then reads "low" and gate G4 fails,
    never "everything high"; the gate is then inert (zeros)."""
    if conf is None:
        return Thresholds(d_star=d_star, conf_high=None, conf_medium=None, phi=phi, n_high=0.0, n_geo=0.0, n_own=0.0)
    return Thresholds(d_star=d_star, conf_high=conf.t_high, conf_medium=conf.t_medium, phi=phi,
                      n_high=conf.n_high, n_geo=conf.n_geo, n_own=conf.n_own)


def phi_coverage(results: list[FoldResult]) -> dict[float, float]:
    R = _cat(results)
    return {f: interval_coverage(R.obs, R.shape, R.rate, R.scale, f) for f in PHI_GRID}


def select_phi(results: list[FoldResult]) -> float:
    """The PHI_GRID value whose pooled shown-interval coverage is closest to 0.90, ties to the smaller."""
    cov = phi_coverage(results)
    return min(PHI_GRID, key=lambda f: (abs(cov[f] - TARGET_COVERAGE), f))


def select_d_star(pooled: list[FoldResult], geo: list[FoldResult], dist: F64) -> float:
    """Upper edge of the last evidence-distance band, walking out from the nearest, where pooling beats
    geo-only on log score; bands under MIN_BAND_EXPECTED expected incidents are skipped. 0 when the
    first counted band already shows no gain."""
    P, G = _cat(pooled), _cat(geo)
    gain = nb_logpmf(P.obs, P.shape, P.rate, P.scale) - nb_logpmf(G.obs, G.shape, G.rate, G.scale)
    finite = np.isfinite(dist)
    if not finite.any():
        return 0.0
    edges = np.quantile(dist[finite], BAND_QUANTILES)
    d_star, lo = 0.0, -np.inf
    for hi in edges[1:]:
        band = (dist > lo) & (dist <= hi)
        lo = hi
        if P.mu[band].sum() < MIN_BAND_EXPECTED:
            continue
        if gain[band].mean() <= 0.0:
            break  # neighbours this far stop helping; farther bands are not considered
        d_star = float(hi)
    return d_star


def errors_ordered(errs: list[float]) -> bool:
    """Mean |log O/E| per counted level, most confident first, never falls as confidence drops
    (beyond ERROR_ORDER_TOL)."""
    return all(a <= b + ERROR_ORDER_TOL for a, b in zip(errs, errs[1:]))


def select_conf(results: list[FoldResult], phi: float, *, d_star: float = math.inf,
                borrowed_check: bool = True) -> ConfChoice | None:
    """Width cut-points (t_high, t_medium) from RATIO_GRID pairs and the evidence gate (n_high, n_geo, n_own)
    from their grids, jointly. Levels come from posterior.confidence_level on the cells that stay sufficient
    under d_star, exactly as shown. A candidate passes when every counted level's held-out coverage is in
    LEVEL_COVERAGE, errors do not fall as confidence drops, and "low" is calibrated; the pick has the largest
    share of routes rated High or Medium, ties to the smaller t_high and then to the stricter gate."""
    R = _cat(results)
    insufficient = R.insufficient | insufficient_mask(R.geo_evidence, R.n_eff_feature, R.evidence_dist, d_star)
    keep = ~insufficient
    lo, _, hi = interval90(R.shape, R.rate, phi)
    with np.errstate(divide="ignore", over="ignore"):
        ratio = np.asarray(hi / lo, dtype=np.float64)
    total_routes = float(R.routes[keep].sum())
    if total_routes <= 0:
        return None
    best: tuple[tuple[float, float, float, float], ConfChoice] | None = None
    # Many candidates assign identical levels (a gate value between two cells' evidence changes nothing), so
    # each distinct assignment is checked once; nested CV calls this once per fold.
    seen: dict[bytes, tuple[bool, float]] = {}
    for th, tm in combinations(RATIO_GRID, 2):
        for n_high in N_HIGH_GRID:
            for n_geo in N_GEO_GRID:
                for n_own in N_OWN_GRID:
                    cand = Thresholds(d_star, th, tm, phi, n_high=n_high, n_geo=n_geo, n_own=n_own)
                    conf = confidence_level(ratio, insufficient, cand, R.n_eff_geo, R.n_eff_feature, R.y_own_evidence)
                    key_bytes = np.asarray(conf == "high", dtype=np.uint8).tobytes() + \
                        np.asarray(conf == "medium", dtype=np.uint8).tobytes()
                    if key_bytes not in seen:
                        passed = _levels_pass(R, conf, keep, phi, borrowed_check=borrowed_check)
                        hm = keep & ((conf == "high") | (conf == "medium"))
                        seen[key_bytes] = (passed, float(R.routes[hm].sum() / total_routes))
                    passed, share = seen[key_bytes]
                    if not passed:
                        continue
                    # A candidate that makes nothing High or Medium shows every cell as Low: it passes the
                    # checks vacuously and must not count as a selection, or G4 would pass with no confidence.
                    key = (share, n_high, n_geo, n_own)
                    if share > 0 and (best is None or key > best[0]):  # strict: ties keep the smaller t_high
                        best = (key, ConfChoice(th, tm, n_high, n_geo, n_own))
    return None if best is None else best[1]


def _levels_pass(R: _Pooled, conf: NDArray[np.object_], keep: NDArray[np.bool_], phi: float, *,
                 borrowed_check: bool = True) -> bool:
    ok, errs = True, []
    # Borrowed-evidence-only cells (no own incident mass) are where a too-loose gate would show "high" on prior
    # strength alone; pooled coverage can hide them, so every counted level must also cover there.
    borrowed = keep & (R.y_own_evidence <= 0) if borrowed_check else np.zeros_like(keep)
    for lvl in ("high", "medium", "low"):
        sel = keep & (conf == lvl)
        exp = float(R.mu[sel].sum())
        if exp < MIN_LEVEL_EXPECTED:
            continue
        cov = interval_coverage(R.obs[sel], R.shape[sel], R.rate[sel], R.scale[sel], phi)
        ok &= LEVEL_COVERAGE[0] <= cov <= LEVEL_COVERAGE[1]
        errs.append(abs(math.log(max(float(R.obs[sel].sum()), 0.5) / exp)))
        sub = sel & borrowed
        if float(R.mu[sub].sum()) >= MIN_LEVEL_EXPECTED:
            cov_b = interval_coverage(R.obs[sub], R.shape[sub], R.rate[sub], R.scale[sub], phi)
            ok &= LEVEL_COVERAGE[0] <= cov_b <= LEVEL_COVERAGE[1]
    ok &= errors_ordered(errs)
    low = keep & (conf == "low")
    if R.mu[low].sum() >= MIN_LOW_CALIBRATION_EXPECTED:
        ok &= calibration(R.mu[low], R.obs[low]).passed
    return bool(ok)


def level_coverage(results: list[FoldResult], th: Thresholds) -> dict[str, float | None]:
    """Shown-interval coverage per confidence level on `results`, with `th` applied as posterior would."""
    R = _cat(results)
    insufficient = R.insufficient | insufficient_mask(R.geo_evidence, R.n_eff_feature, R.evidence_dist, th.d_star)
    lo, _, hi = interval90(R.shape, R.rate, th.phi)
    with np.errstate(divide="ignore", over="ignore"):
        ratio = np.asarray(hi / lo, dtype=np.float64)
    conf = confidence_level(ratio, insufficient, th, R.n_eff_geo, R.n_eff_feature, R.y_own_evidence)
    out: dict[str, float | None] = {}
    for lvl in ("high", "medium", "low"):
        sel = ~insufficient & (conf == lvl)
        out[lvl] = (interval_coverage(R.obs[sel], R.shape[sel], R.rate[sel], R.scale[sel], th.phi)
                    if sel.any() else None)
        out[f"{lvl}_expected"] = float(R.mu[sel].sum())
    return out


def borrowed_coverage(results: list[FoldResult], th: Thresholds) -> dict[str, dict[str, float | int | None]]:
    """Diagnostic for the training report: per confidence level under `th`, held-out coverage on the
    borrowed-evidence-only cells (no own incident mass) and their expected incidents, so a C3 failure of the
    borrowed check shows where."""
    R = _cat(results)
    insufficient = R.insufficient | insufficient_mask(R.geo_evidence, R.n_eff_feature, R.evidence_dist, th.d_star)
    lo, _, hi = interval90(R.shape, R.rate, th.phi)
    with np.errstate(divide="ignore", over="ignore"):
        ratio = np.asarray(hi / lo, dtype=np.float64)
    conf = confidence_level(ratio, insufficient, th, R.n_eff_geo, R.n_eff_feature, R.y_own_evidence)
    borrowed = ~insufficient & (R.y_own_evidence <= 0)
    out: dict[str, dict[str, float | int | None]] = {}
    for lvl in ("high", "medium", "low"):
        sel = borrowed & (conf == lvl)
        out[lvl] = {"cells": int(sel.sum()), "expected": float(R.mu[sel].sum()),
                    "coverage": (interval_coverage(R.obs[sel], R.shape[sel], R.rate[sel], R.scale[sel], th.phi)
                                 if sel.any() else None)}
    return out


def nested_conf_coverage(results: list[FoldResult], phi: float, *, d_star: float = math.inf) -> dict[str, Any]:
    """Selecting from ~1,600 candidates on the same held-out folds overstates the coverage it reports. Nested
    CV (review of #71): for each outer fold, select_conf on the other folds only, then measure per-level
    coverage on the outer fold, pooled over outer folds. This is the honest coverage of the selection
    procedure; the version's own thresholds are still selected on all folds."""
    picks: list[dict[str, Any]] = []
    outer_results: list[tuple[FoldResult, Thresholds]] = []
    for k, outer in enumerate(results):
        inner = results[:k] + results[k + 1:]
        if not inner:
            continue
        choice = select_conf(inner, phi, d_star=d_star)
        th = thresholds_from(d_star=d_star, conf=choice, phi=phi)
        picks.append({"outer_fold": k, "choice": None if choice is None else choice._asdict()})
        outer_results.append((outer, th))
    pooled: dict[str, list[tuple[float, float]]] = {"high": [], "medium": [], "low": []}
    for outer, th in outer_results:
        cov = level_coverage([outer], th)
        for lvl in pooled:
            c, w = cov[lvl], cov[f"{lvl}_expected"]
            if c is not None and isinstance(w, float) and w > 0:
                pooled[lvl].append((c, w))
    outer_cov = {lvl: (sum(c * w for c, w in v) / sum(w for _, w in v) if v else None) for lvl, v in pooled.items()}
    outer_exp = {lvl: float(sum(w for _, w in v)) for lvl, v in pooled.items()}
    # The promotion gate (promote.evaluate_gate, g4_nested_confidence) reads this verdict: a counted level
    # whose honest, outer-fold coverage falls outside LEVEL_COVERAGE blocks promotion. A level under
    # MIN_LEVEL_EXPECTED expected incidents is too thin to judge and is skipped, as in select_conf.
    failures = [
        f"{lvl}: outer-fold coverage {outer_cov[lvl]:.3f} outside {LEVEL_COVERAGE[0]}-{LEVEL_COVERAGE[1]} "
        f"({outer_exp[lvl]:.0f} expected incidents)"
        for lvl in ("high", "medium", "low")
        if outer_cov[lvl] is not None and outer_exp[lvl] >= MIN_LEVEL_EXPECTED
        and not LEVEL_COVERAGE[0] <= outer_cov[lvl] <= LEVEL_COVERAGE[1]]  # type: ignore[operator]
    skipped = [lvl for lvl in ("high", "medium", "low") if outer_exp[lvl] < MIN_LEVEL_EXPECTED]
    return {"outer_coverage": outer_cov, "outer_expected": outer_exp, "passed": not failures,
            "failures": failures, "skipped_levels": skipped, "range": list(LEVEL_COVERAGE), "picks": picks}


def _score(fold_data: list[FoldData], params: ModelParams,
           cache: dict[str, Fitted]) -> tuple[float, list[FoldResult]]:
    res = [run_fold(fd, params, NEUTRAL, stage1_cache=cache) for fd in fold_data]
    R = _cat(res)
    return mean_log_score(R.obs, R.shape, R.rate, R.scale), res


def tune(fold_data: list[FoldData]) -> TuneResult:
    # One stage-1 cache for this one fold_data list: every sweep below changes stage 2 only.
    cache: dict[str, Fitted] = {}
    base = ModelParams()
    scored = {k: _score(fold_data, replace(base, k_arch=k), cache) for k in K_GRID}
    k_best = max(K_GRID, key=lambda k: (scored[k][0], -k))
    params = replace(base, k_arch=k_best)
    best, res = scored[k_best]
    weights = list(params.arch_weights)
    for j in range(len(weights)):
        for w in WEIGHT_GRID:
            trial = weights.copy()
            trial[j] = w
            if w == weights[j] or sum(trial) == 0:
                continue
            sc, r = _score(fold_data, replace(params, arch_weights=tuple(trial)), cache)
            if sc > best + WEIGHT_GAIN_MIN:
                best, res, weights = sc, r, trial
    params = replace(params, arch_weights=tuple(weights))
    cov = phi_coverage(res)
    phi = select_phi(res)
    geo = [run_fold(fd, replace(params, blend=False), NEUTRAL, stage1_cache=cache) for fd in fold_data]
    d_star = select_d_star(res, geo, _cat(res).evidence_dist)
    conf = select_conf(res, phi, d_star=d_star)
    th = thresholds_from(d_star=d_star, conf=conf, phi=phi)
    nested = nested_conf_coverage(res, phi, d_star=d_star)
    # With no selection, the diagnostic uses the candidate pooled coverage alone would have picked, so the
    # report shows which borrowed-evidence levels failed.
    diag_conf = conf if conf is not None else select_conf(res, phi, d_star=d_star, borrowed_check=False)
    borrowed = {"thresholds": "selected" if conf is not None else ("pooled-only pick" if diag_conf else "none"),
                **borrowed_coverage(res, thresholds_from(d_star=d_star, conf=diag_conf, phi=phi))}
    report = {"k_arch": k_best, "k_scores": {str(k): scored[k][0] for k in K_GRID}, "arch_weights": weights,
              "phi": phi, "phi_coverage": {str(f): c for f, c in cov.items()}, "d_star": d_star,
              "conf_high": th.conf_high, "conf_medium": th.conf_medium, "conf_selected": conf is not None,
              "n_high": th.n_high, "n_geo": th.n_geo, "n_own": th.n_own,
              "conf_nested_cv": nested, "conf_borrowed_coverage": borrowed,
              "cv_log_score": best}
    return TuneResult(params, th, report)


def _band(p: F64) -> NDArray[np.int64]:
    return np.digitize(p, RISK_BAND_THRESHOLDS).astype(np.int64)  # lower-inclusive, as color_code_for


def _rerank(rr: F64, cells: CellData, sel: NDArray[np.bool_]) -> F64:
    """Route-weighted within-(type group, month) percentiles among the sel cells only."""
    out = np.full(cells.n, np.nan)
    for gi in np.unique(cells.g[sel]):
        for m in range(1, 13):
            s = sel & (cells.g == gi) & (cells.month == m)
            if s.any():
                out[s] = percentile_in(rr[s], rr[s], cells.n_routes[s])
    return out


def stability(raw: RawData, params: ModelParams, thresholds: Thresholds, *, cutoff: date | None,
              n_subsamples: int = 20, seed: int = 0) -> dict[str, Any]:
    """Random state-group subsample (P3:276), not a bootstrap: each draw takes the eight groups with
    replacement and keeps only which groups were drawn, ignoring multiplicity, then refits on those
    groups' states. Undrawn groups are held out of training, as in a spatial fold, rather than kept
    with zero incident weight: zero weight on cells that keep their exposure would read whole states
    as accident-free, and zero local accidents never means safe. Multiplicity is ignored because
    multiplying incident weights by m without multiplying exposure would raise those states' O/E
    m-fold. A subsample's universe is its drawn cells, so both fits are re-ranked into within-(group,
    month) percentiles among the cells sufficient in both, and the stats are their Spearman and the
    route-weighted share changing 25/50/75 band. A subsample whose fit fails or leaves no comparable
    cells counts as unstable (Spearman -1, churn 1) in n_failed, never dropped."""
    fit, cells, _ = fit_full(raw, params, cutoff=cutoff)
    base = fit.summarize(cells, fit.y_train, thresholds, fit.evidence_train)
    groups = list(STATE_GROUPS)
    cell_state = np.asarray(cells.states)[cells.state_idx[cells.area_idx]]
    rng = np.random.default_rng(seed)
    rhos: list[float] = []
    churn: list[float] = []
    failed = 0
    for _ in range(n_subsamples):
        draw = rng.choice(len(groups), size=len(groups), replace=True)
        states = frozenset(s for i in np.unique(draw) for s in STATE_GROUPS[groups[int(i)]])
        drawn = np.isin(cell_state, sorted(states))
        try:
            if not drawn.any():
                raise ModelFitError("subsample draws no state holding a cell")
            f, c, _ = fit_full(raw, params, cutoff=cutoff, states=states)
        except ModelFitError:
            failed += 1
            rhos.append(-1.0)
            churn.append(1.0)
            continue
        s = f.summarize(c, f.y_train, thresholds, f.evidence_train)
        ok = drawn & ~base.insufficient & ~s.insufficient
        pb, ps = _rerank(base.rr_mean, cells, ok), _rerank(s.rr_mean, cells, ok)
        rho = spearman(pb[ok], ps[ok])
        w = cells.n_routes[ok]
        if rho is None or not w.sum() > 0:
            failed += 1  # an undefined correlation counts as unstable, never as 0
            rhos.append(-1.0)
            churn.append(1.0)
            continue
        rhos.append(rho)
        churn.append(float(np.average(_band(pb[ok]) != _band(ps[ok]), weights=w)))
    med_rho, med_churn = float(np.median(rhos)), float(np.median(churn))
    return {"method": "state_group_subsample", "median_spearman": med_rho, "median_band_churn": med_churn,
            "n_subsamples": n_subsamples, "n_failed": failed, "spearman": rhos, "band_churn": churn,
            "passed": bool(med_rho >= STABLE_SPEARMAN and med_churn <= STABLE_CHURN)}
