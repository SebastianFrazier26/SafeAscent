"""Stored-score reads (P3 Task 22, MVP-1 serving): the active model.registry version's
model.route_scores row for a route and month, never a live computation. A route without a row,
or no active version, is unavailable (None), never 0 and never gray: gray means the model has a
row and it holds no evidence at all."""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import date
from typing import Any, Literal, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.config import settings
from app.ml.bundle import ModelBundle
from app.ml.daily import combined_confidence, forecast_confidence, weather_confidence
from app.ml.conditions_model import fired
from app.ml.registry import load_bundle
from app.services.risk_bands import INSUFFICIENT_DATA_COLOR, DataStatus, SafetyColorCode, color_code_for
from app.utils.cache import SAFETY_SCORE_TTL, build_day_score_key, build_stored_score_key, cache_get, cache_set

logger = logging.getLogger(__name__)

Confidence = Literal["high", "medium", "low"]
CONFIDENCE_LEVELS: frozenset[str] = frozenset({"high", "medium", "low"})
# Bound on one ANY(...) array so the bulk map read never ships one 170K-element parameter.
BATCH_IDS = 20_000

_SCORE_COLUMNS = ("route_id", "month", "model_version", "type_group", "insufficient", "insufficient_reason",
                  "rr_mean", "rr_q05", "rr_q95", "percentile", "pct_q05", "pct_q95", "conf_level", "n_eff_geo",
                  "n_eff_feature", "per10k_mean", "per10k_q05", "per10k_q95", "per10k_reason")
_SELECT = ", ".join(f"s.{c}" for c in _SCORE_COLUMNS)
ACTIVE_SQL = text("SELECT version FROM model.registry WHERE status = 'active'")
ONE_SQL = text(f"SELECT {_SELECT} FROM model.route_scores s "
               "WHERE s.model_version = :version AND s.route_id = :route_id AND s.month = :month")
PROFILE_SQL = text(f"SELECT {_SELECT} FROM model.route_scores s "
                   "WHERE s.model_version = :version AND s.route_id = :route_id ORDER BY s.month")
# The join on status = 'active' reads the version and its rows in one statement, so a promotion
# between two statements can never pair one version's id with another's rows.
MANY_SQL = text(f"SELECT {_SELECT} FROM model.route_scores s "
                "JOIN model.registry r ON r.version = s.model_version AND r.status = 'active' "
                "WHERE s.route_id = ANY(CAST(:ids AS bigint[])) AND s.month = :month")


@dataclass(frozen=True)
class StoredScore:
    route_id: int
    month: int
    model_version: str
    type_group: str
    insufficient: bool
    insufficient_reason: str | None
    rr_mean: float | None
    rr_q05: float | None
    rr_q95: float | None
    percentile: float | None
    pct_q05: float | None
    pct_q95: float | None
    conf_level: str
    n_eff_geo: float | None
    n_eff_feature: float | None
    per10k_mean: float | None
    per10k_q05: float | None
    per10k_q95: float | None
    per10k_reason: str | None
    # Daily scores (spec 2026-12-22). "monthly" is the month's row as it is (no published run covers the
    # date, or the run has no row for the route); "daily" means percentile and range are the day's.
    score_basis: str = "monthly"
    score_date: str | None = None
    lead_day: int | None = None
    cm: float | None = None
    cm_source: str | None = None
    rule_mask: int | None = None
    cm_lo: float | None = None
    cm_hi: float | None = None
    # The weather side's confidence word (daily.weather_confidence), only on a day row whose CM came from
    # fitted factors and whose conditions model has calibrated weather cut-points; None otherwise.
    weather_conf: str | None = None
    weather_calibrated: bool | None = None


_FLOATS = ("rr_mean", "rr_q05", "rr_q95", "percentile", "pct_q05", "pct_q95", "n_eff_geo", "n_eff_feature",
           "per10k_mean", "per10k_q05", "per10k_q95", "cm", "cm_lo", "cm_hi")
_FIELD_NAMES = tuple(f.name for f in fields(StoredScore))


def stored_row_month(target_date: date) -> int:
    """The month row a date reads: the RR, confidence and evidence of a day score, and the whole score
    when no published daily run covers the date. Endpoints resolve a date through get_day_score(s),
    which call this; nothing else maps a date to a stored row."""
    return target_date.month


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _rate_triple_ok(mean: float | None, lo: float | None, hi: float | None) -> bool:
    if mean is None and lo is None and hi is None:
        return True
    if not (_finite(mean) and _finite(lo) and _finite(hi)):
        return False
    assert mean is not None and lo is not None and hi is not None
    return 0.0 <= lo <= mean <= hi


def servable(s: StoredScore) -> bool:
    """Whether a row can be shown as it is. The 0012 CHECKs hold finiteness and all-or-none, but
    not everything RateInterval demands: n_eff may be NULL on any row, and neither the per-10K
    nor the RR triple is checked for sign or order there. A row failing either would raise inside
    a response model (one bad row would 500 the whole map), so it is unservable instead."""
    if s.insufficient:
        return (s.insufficient_reason == "no_evidence" and s.percentile is None and s.pct_q05 is None
                and s.pct_q95 is None)
    nums = (s.percentile, s.pct_q05, s.pct_q95, s.rr_mean, s.rr_q05, s.rr_q95, s.n_eff_geo, s.n_eff_feature)
    if s.conf_level not in CONFIDENCE_LEVELS or not all(_finite(v) for v in nums):
        return False
    if not (_rate_triple_ok(s.rr_mean, s.rr_q05, s.rr_q95)
            and _rate_triple_ok(s.per10k_mean, s.per10k_q05, s.per10k_q95)):
        return False
    assert s.percentile is not None and s.pct_q05 is not None and s.pct_q95 is not None
    return 0.0 <= s.pct_q05 <= s.percentile <= s.pct_q95 <= 100.0


def _from_row(row: Sequence[Any]) -> StoredScore:
    raw = {**dict(zip(_SCORE_COLUMNS, row)), **{n: None for n in _DAY_FIELDS}, "score_basis": "monthly"}
    for name in _FLOATS:
        if raw[name] is not None:
            raw[name] = float(raw[name])
    raw["route_id"], raw["month"], raw["insufficient"] = int(raw["route_id"]), int(raw["month"]), bool(raw["insufficient"])
    return StoredScore(**{n: raw[n] for n in _FIELD_NAMES})


def _from_cache(entry: object) -> StoredScore | None:
    """A cached entry is a whole StoredScore dict; anything else is a miss, never a default."""
    if not isinstance(entry, dict) or set(entry) != set(_FIELD_NAMES):
        return None
    try:
        s = StoredScore(**entry)
    except TypeError:
        return None
    if not isinstance(s.insufficient, bool) or any(
            getattr(s, n) is not None and not _finite(getattr(s, n)) for n in _FLOATS):
        return None
    return s if servable(s) else None


async def active_version(db: AsyncSession | AsyncConnection) -> str | None:
    v = (await db.execute(ACTIVE_SQL)).scalar_one_or_none()
    return None if v is None else str(v)


async def get_score(db: AsyncSession | AsyncConnection, route_id: int, month: int) -> StoredScore | None:
    """The active version's row for (route, month), through Redis under a version-keyed key, so a
    promotion or rollback misses the cache by construction. None when there is no active version,
    no row, or a row that cannot be served."""
    version = await active_version(db)
    if version is None:
        return None
    key = build_stored_score_key(version, route_id, month)
    cached = _from_cache(cache_get(key))
    if cached is not None and cached.model_version == version:
        return cached
    row = (await db.execute(ONE_SQL, {"version": version, "route_id": route_id, "month": month})).one_or_none()
    if row is None:
        return None
    s = _from_row(row)
    if not servable(s):
        logger.error("stored score not servable: version %s route %s month %s", version, route_id, month)
        return None
    cache_set(key, asdict(s), ttl_seconds=SAFETY_SCORE_TTL)
    return s


async def get_scores(db: AsyncSession | AsyncConnection, route_ids: Sequence[int], month: int) -> dict[int, StoredScore]:
    """The active version's rows for many routes in one month; a route without a servable row is
    absent from the result (the caller shows it as unavailable)."""
    out: dict[int, StoredScore] = {}
    ids = list(dict.fromkeys(int(r) for r in route_ids))
    for start in range(0, len(ids), BATCH_IDS):
        rows = (await db.execute(MANY_SQL, {"ids": ids[start:start + BATCH_IDS], "month": month})).all()
        for row in rows:
            s = _from_row(row)
            if servable(s):
                out[s.route_id] = s
            else:
                logger.error("stored score not servable: version %s route %s month %s", s.model_version,
                             s.route_id, month)
    return out


async def get_profile(db: AsyncSession | AsyncConnection, route_id: int) -> tuple[str | None, dict[int, StoredScore]]:
    """The active version and its servable rows for every month of one route."""
    version = await active_version(db)
    if version is None:
        return None, {}
    out: dict[int, StoredScore] = {}
    for row in (await db.execute(PROFILE_SQL, {"version": version, "route_id": route_id})).all():
        s = _from_row(row)
        if servable(s):
            out[s.month] = s
        else:
            logger.error("stored score not servable: version %s route %s month %s", version, route_id, s.month)
    return version, out


_DAY_FIELDS = ("score_date", "lead_day", "cm", "cm_source", "rule_mask", "cm_lo", "cm_hi", "weather_conf",
               "weather_calibrated")
_DAY_COLUMNS = ("lead_day", "cm", "cm_source", "rule_mask", "cm_lo", "cm_hi", "d_percentile", "d_pct_q05",
                "d_pct_q95")
_DAY_SELECT = ("ds.lead_day, ds.cm, ds.cm_source, ds.rule_mask, ds.cm_lo, ds.cm_hi, ds.percentile AS d_percentile, "
               "ds.pct_q05 AS d_pct_q05, ds.pct_q95 AS d_pct_q95")
# The newest published run of the active version whose 7-day window covers the date. A failed night
# leaves yesterday's run serving (its day 1 is today); past its window the month's row is served.
_RUN = ("SELECT d.run_id FROM model.daily_runs d WHERE d.model_version = r.version AND d.status = 'published' "
        "AND d.run_date <= :day AND :day <= d.run_date + 6 ORDER BY d.run_id DESC LIMIT 1")
RUN_SQL = text(f"SELECT r.version, run.run_id FROM model.registry r LEFT JOIN LATERAL ({_RUN}) run ON true "
               "WHERE r.status = 'active'")
DAY_ONE_SQL = text(
    f"SELECT {_SELECT}, {_DAY_SELECT} FROM model.route_scores s "
    "LEFT JOIN model.route_daily_scores ds ON ds.run_id = :run_id AND ds.score_date = :day AND ds.route_id = s.route_id "
    "WHERE s.model_version = :version AND s.route_id = :route_id AND s.month = :month")
# One statement: the active version, its covering run and both rows, so a promotion or a new run between
# statements can never pair one version's month row with another's day row.
DAY_MANY_SQL = text(
    f"SELECT {_SELECT}, {_DAY_SELECT}, run.run_id FROM model.route_scores s "
    "JOIN model.registry r ON r.version = s.model_version AND r.status = 'active' "
    f"LEFT JOIN LATERAL ({_RUN}) run ON true "
    "LEFT JOIN model.route_daily_scores ds ON ds.run_id = run.run_id AND ds.score_date = :day AND ds.route_id = s.route_id "
    "WHERE s.route_id = ANY(CAST(:ids AS bigint[])) AND s.month = :month")


# The weather word's cut-points come from the conditions model the run scored with (daily_runs.rules_version).
WEATHER_CUTS_SQL = text(
    "SELECT m.weather_conf_high, m.weather_conf_medium FROM model.daily_runs d "
    "JOIN model.condition_models m ON m.version = d.rules_version WHERE d.run_id = :run_id")
async def weather_cuts(db: AsyncSession | AsyncConnection,
                       run_id: int | None) -> tuple[float | None, float | None] | None:
    """The run's conditions model's calibrated weather cut-points, or None when it has none (not calibrated, or
    no conditions model). Read once per request (per batch for the map), not cached across requests: run ids
    are per database."""
    if run_id is None:
        return None
    row = (await db.execute(WEATHER_CUTS_SQL, {"run_id": run_id})).one_or_none()
    cuts = None if row is None else (None if row[0] is None else float(row[0]),
                                     None if row[1] is None else float(row[1]))
    return None if cuts is None or cuts == (None, None) else cuts


def _from_day_row(row: Sequence[Any], day: date, cuts: tuple[float | None, float | None] | None) -> StoredScore:
    n = len(_SCORE_COLUMNS)
    month = _from_row(row[:n])
    d = dict(zip(_DAY_COLUMNS, row[n:]))
    if d["d_percentile"] is None or month.insufficient:
        return replace(month, score_date=day.isoformat())
    lo, hi = float(d["cm_lo"]), float(d["cm_hi"])
    rules = d["cm_source"] == "rules"
    weather = weather_confidence(lo, hi, cuts) if rules else None
    return replace(month, score_basis="daily", score_date=day.isoformat(), lead_day=int(d["lead_day"]),
                   cm=float(d["cm"]), cm_source=str(d["cm_source"]), rule_mask=int(d["rule_mask"]), cm_lo=lo,
                   cm_hi=hi, weather_conf=weather, weather_calibrated=(cuts is not None) if rules else None, percentile=float(d["d_percentile"]),
                   pct_q05=float(d["d_pct_q05"]), pct_q95=float(d["d_pct_q95"]))


async def covering_run(db: AsyncSession | AsyncConnection, day: date) -> tuple[str | None, int | None]:
    """(active version, the published daily run serving the date or None). Cache keys carry both, so a
    promotion or a new nightly run misses by construction."""
    run = (await db.execute(RUN_SQL, {"day": day})).one_or_none()
    if run is None:
        return None, None
    return str(run[0]), None if run[1] is None else int(run[1])


async def get_day_score(db: AsyncSession | AsyncConnection, route_id: int, day: date) -> StoredScore | None:
    """The served score for (route, date): the day row of the covering published run when there is one,
    else the month's row labelled monthly. None exactly when the month row is missing or unservable."""
    version, run_id = await covering_run(db, day)
    if version is None:
        return None
    key = build_day_score_key(version, run_id, route_id, day.isoformat())
    cached = _from_cache(cache_get(key))
    if cached is not None and cached.model_version == version:
        return cached
    row = (await db.execute(DAY_ONE_SQL, {"version": version, "route_id": route_id, "month": stored_row_month(day),
                                          "run_id": run_id, "day": day})).one_or_none()
    if row is None:
        return None
    s = _from_day_row(row, day, await weather_cuts(db, run_id))
    if not servable(s):
        logger.error("day score not servable: version %s run %s route %s day %s", version, run_id, route_id, day)
        return None
    cache_set(key, asdict(s), ttl_seconds=SAFETY_SCORE_TTL)
    return s


async def get_day_scores(db: AsyncSession | AsyncConnection, route_ids: Sequence[int], day: date) -> dict[int, StoredScore]:
    out: dict[int, StoredScore] = {}
    ids = list(dict.fromkeys(int(r) for r in route_ids))
    for start in range(0, len(ids), BATCH_IDS):
        rows = (await db.execute(DAY_MANY_SQL, {"ids": ids[start:start + BATCH_IDS], "month": stored_row_month(day),
                                                "day": day})).all()
        run_ids = {row[-1] for row in rows}
        cuts = {r: await weather_cuts(db, None if r is None else int(r)) for r in run_ids}
        for row in rows:
            s = _from_day_row(row[:-1], day, cuts[row[-1]])
            if servable(s):
                out[s.route_id] = s
            else:
                logger.error("day score not servable: version %s route %s day %s", s.model_version, s.route_id, day)
    return out


_bundle_cache: dict[str, ModelBundle] = {}


async def get_bundle(db: AsyncSession | AsyncConnection, version: str) -> ModelBundle:
    """The version's bundle (for /risk-breakdown's explain), loaded and sha-checked once per
    process: a version's bundle never changes, so a promotion is the only thing that loads a new one."""
    bundle = _bundle_cache.get(version)
    if bundle is None:
        # load_bundle only calls execute(), which an AsyncSession has with the same signature.
        bundle = await load_bundle(cast(AsyncConnection, db), version)
        _bundle_cache.clear()
        _bundle_cache[version] = bundle
    return bundle


def to_risk(s: StoredScore) -> tuple[float | None, SafetyColorCode, DataStatus]:
    """The displayed (score, colour, status). The kernel-era MIN_ESTIMABLE_SCORE floor does not
    apply: a percentile of 0.0 is a real rank, and only an insufficient row lacks a number."""
    if s.insufficient or s.percentile is None:
        return (None, INSUFFICIENT_DATA_COLOR, "insufficient_data")
    shown = round(s.percentile, 1)
    return (shown, color_code_for(shown), "ok")


def _sig(x: float, digits: int = 4) -> float:
    # Significant digits, not decimals: a per-10K figure or a multiplier can be ~1e-4, and fixed
    # decimals would round a real value to 0.
    return float(f"{x:.{digits}g}")


def _sig_interval(mean: float | None, lo: float | None, hi: float | None) -> dict[str, float] | None:
    if mean is None or lo is None or hi is None:
        return None
    return {"mean": _sig(mean), "lo": _sig(lo), "hi": _sig(hi)}


def score_fields(s: StoredScore) -> dict[str, Any]:
    """Every field the safety schemas take from a stored row (the existing three plus the additive
    stored-score fields). Rounding is monotonic, so the range still brackets the shown score.
    relative_rate is the stored RR as it is: posterior.summarize already divides by the national
    reference rate r_ref(g, m), so it is the "x the national rate" multiplier (DP13)."""
    risk_score, color_code, data_status = to_risk(s)
    ok = data_status == "ok"
    out: dict[str, Any] = {
        "risk_score": risk_score,
        "color_code": color_code,
        "data_status": data_status,
        "model_version": s.model_version,
        "confidence": s.conf_level if ok else None,
        "score_range": (round(s.pct_q05, 1), round(s.pct_q95, 1)) if ok and s.pct_q05 is not None
        and s.pct_q95 is not None else None,
        "evidence": {"geo": round(s.n_eff_geo, 2), "similar": round(s.n_eff_feature, 2)}
        if ok and s.n_eff_geo is not None and s.n_eff_feature is not None else None,
        "insufficient_reason": None if ok else s.insufficient_reason,
        "relative_rate": _sig_interval(s.rr_mean, s.rr_q05, s.rr_q95) if ok else None,
        "per_10k_logged_ascents": _sig_interval(s.per10k_mean, s.per10k_q05, s.per10k_q95) if ok else None,
        "per_10k_reason": s.per10k_reason if ok else None,
        "score_basis": s.score_basis,
        "score_basis_note": MONTHLY_NOTE if s.score_basis == "monthly" else DAILY_NOTE,
    }
    if ok and s.score_basis == "daily" and s.lead_day is not None:
        fc = forecast_confidence(s.lead_day, high_max=settings.FORECAST_CONFIDENCE_HIGH_MAX_LEAD,
                                 medium_max=settings.FORECAST_CONFIDENCE_MEDIUM_MAX_LEAD)
        out["confidence"] = combined_confidence(s.conf_level, s.weather_conf, fc)
        out["lead_day"] = s.lead_day
        out["forecast_confidence"] = fc
        out["conditions_multiplier"] = _sig(s.cm) if s.cm is not None else None
        out["conditions"] = fired(s.rule_mask) if s.rule_mask is not None else []
    return out

# Owner Q10: a date without a daily score shows the month's score, and says so in words, not only a code.
MONTHLY_NOTE = "Monthly average for this route type and month; no daily forecast score covers this date."
DAILY_NOTE = "Daily score: the monthly baseline adjusted by weather factors fitted to past accidents."


def risk_only(s: StoredScore | None) -> Mapping[str, Any]:
    """The three legacy fields for surfaces that only ever carried them (forecast days)."""
    if s is None:
        return {"risk_score": None, "color_code": None, "data_status": None}
    risk_score, color_code, data_status = to_risk(s)
    return {"risk_score": risk_score, "color_code": color_code, "data_status": data_status}


def confidence_components(s: StoredScore) -> dict[str, Any] | None:
    """The parts of the one confidence word, for the score breakdown (owner ruling 2026-12-22): only the word
    is shown elsewhere. None for an insufficient row (no word to explain)."""
    if s.insufficient or s.conf_level not in CONFIDENCE_LEVELS:
        return None
    out: dict[str, Any] = {
        "data": {"level": s.conf_level,
                 "evidence": None if s.n_eff_geo is None or s.n_eff_feature is None
                 else {"geo": round(s.n_eff_geo, 2), "similar": round(s.n_eff_feature, 2)}},
        "weather": None, "days_ahead": None}
    if s.score_basis == "daily" and s.lead_day is not None:
        out["days_ahead"] = {"lead_day": s.lead_day, "level": forecast_confidence(
            s.lead_day, high_max=settings.FORECAST_CONFIDENCE_HIGH_MAX_LEAD,
            medium_max=settings.FORECAST_CONFIDENCE_MEDIUM_MAX_LEAD)}
        out["weather"] = {"level": s.weather_conf, "source": s.cm_source, "calibrated": s.weather_calibrated,
                          "multiplier": None if s.cm is None else _sig(s.cm),
                          "range": None if s.cm_lo is None or s.cm_hi is None else [_sig(s.cm_lo), _sig(s.cm_hi)],
                          "factors": fired(s.rule_mask) if s.rule_mask is not None else []}
    return out
