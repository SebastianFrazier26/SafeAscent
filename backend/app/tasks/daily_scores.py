"""Nightly daily scores (spec 2026-12-22 rev 2 §5): fetch the 7-day forecast per weather cell, compute CM
from the active fitted conditions model (app.ml.conditions_model; CM = 1 when none is active, when it
adopted nothing, or while DAILY_CM_RULES_ENABLED is off), rank per type group per day, publish one
model.daily_runs run, and compress each finished week into model.route_weekly_scores. Readers serve only
a published run, so a half-written run is never seen.

It runs as the scorer role (SCORER_DATABASE_URL), never the API's read-only DATABASE_URL, and is a
no-op with a WARNING until both flags and that URL are set."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.celery_app import celery_app
from app.config import settings
from app.db.ssl import connect_args_for
from app.healthchecks import ping
from app.ml.conditions_model import (CM_MAX, FAMILY_OF, Adopted, DayValues, Family, calendar_doy, cm_for, factors_for,
                                     indicators)
from app.ml.conditions_store import load_active
from app.ml.daily import CM_SOURCE_CODES, N_DAYS, DayInputs, score_day
from app.pipelines.cell_conditions import DayRow, upsert_rows
from app.pipelines.forecast import (ExtraRow, ForecastClient, Tier, UnitBucket, choose_tier, fetch_all, units_for,
                                    upsert_extras)
from app.pipelines.grid import bucket_center
from app.pipelines.open_meteo import Location
from app.pipelines.validate import ValidationReport
from app.utils.time_utils import utc_today

logger = logging.getLogger(__name__)

# Arbitrary but fixed: every daily-scores run in every process contends for this one key.
LOCK_KEY = 7_202_612_220_001
MIN_CELL_SHARE = 0.8
KEEP_WHOLE_RUNS = 2
EXTRAS_KEEP_DAYS = 14
INSERT_CHUNK = 50_000
_CODE_NAMES = {v: k for k, v in CM_SOURCE_CODES.items()}

ACTIVE_SQL = text("SELECT version FROM model.registry WHERE status = 'active'")
STALE_SQL = text("UPDATE model.daily_runs SET status = 'failed', finished_at = now(), note = 'stale running run' "
                 "WHERE status = 'running'")
SPENT_SQL = text(
    "SELECT tier, sum(units_spent) FILTER (WHERE run_date = :d0), sum(units_spent) FROM model.daily_runs "
    "WHERE run_date >= CAST(date_trunc('month', CAST(:d0 AS date)) AS date) AND tier IS NOT NULL GROUP BY tier")
START_SQL = text("INSERT INTO model.daily_runs (run_date, model_version, rules_version, cm_enabled, status, tier) "
                 "VALUES (:d0, :v, :rv, :cm, 'running', :tier) RETURNING run_id")
FAIL_EARLY_SQL = text(
    "INSERT INTO model.daily_runs (run_date, model_version, rules_version, cm_enabled, status, finished_at, "
    "cells_total, note) VALUES (:d0, :v, :rv, :cm, 'failed', now(), :cells, :note) RETURNING run_id")
ROUTES_SQL = text(
    "SELECT s.route_id, s.type_group, s.month, s.rr_mean, s.rr_q05, s.rr_q95, f.grid_bucket, p.tz, f.lithology, "
    "f.elevation_m "
    "FROM model.route_scores s "
    "LEFT JOIN route_static_features f ON f.route_id = s.route_id "
    "LEFT JOIN feature_points p ON p.point_key = f.point_key "
    "WHERE s.model_version = :v AND s.month = ANY(CAST(:months AS smallint[])) AND NOT s.insufficient "
    "ORDER BY s.route_id, s.month")
WEATHER_SQL = text(
    "SELECT c.grid_bucket, c.tz, c.date, c.tmax, c.tmin, c.precip_mm, c.snowfall_cm, c.gust_max_ms "
    "FROM cell_daily_conditions c "
    "JOIN unnest(CAST(:b AS integer[]), CAST(:t AS text[])) AS k(b, t) ON k.b = c.grid_bucket AND k.t = c.tz "
    "WHERE c.date BETWEEN :s AND :e")
# The same cell elevation training uses (cell_climate_normals.ref_elevation_m), so the lapse correction is
# the same at fit and at serve time; the forecast response's own elevation is kept only for the comparison.
ELEV_SQL = text("SELECT grid_bucket, month, ref_elevation_m FROM cell_climate_normals "
                "WHERE grid_bucket = ANY(CAST(:b AS integer[])) AND month = ANY(CAST(:m AS smallint[]))")
CLIM_SQL = text(
    "SELECT grid_bucket, doy, tmax_p90, tmin_p10, precip_p90, gust_p90 FROM cell_climatology "
    "WHERE grid_bucket = ANY(CAST(:b AS integer[])) AND doy = ANY(CAST(:doys AS smallint[]))")
# One weekly row per route and model version from the lead-0 rows of published runs: the as-of score of each
# day. Means keep pct_q05 <= percentile <= pct_q95. Re-running a week inserts nothing (owner Q6).
WEEKLY_SQL = text(
    "INSERT INTO model.route_weekly_scores (week_start, route_id, model_version, n_days, percentile, pct_q05, pct_q95, "
    "cm_mean, cm_max, rule_mask) "
    "SELECT CAST(:ws AS date), d.route_id, r.model_version, count(*), avg(d.percentile), avg(d.pct_q05), "
    "avg(d.pct_q95), avg(d.cm), max(d.cm), bit_or(d.rule_mask) "
    "FROM model.route_daily_scores d JOIN model.daily_runs r ON r.run_id = d.run_id AND r.status = 'published' "
    "WHERE d.lead_day = 0 AND d.score_date BETWEEN CAST(:ws AS date) AND CAST(:ws AS date) + 6 "
    "GROUP BY d.route_id, r.model_version ON CONFLICT DO NOTHING")
_ROW_COLS = ("score_date", "route_id", "lead_day", "cm", "cm_lo", "cm_hi", "cm_source", "rule_mask", "percentile",
             "pct_q05", "pct_q95")
_ROW_CASTS = {"score_date": "date[]", "route_id": "bigint[]", "lead_day": "smallint[]", "cm_source": "text[]",
              "rule_mask": "smallint[]", **{c: "real[]" for c in ("cm", "cm_lo", "cm_hi", "percentile", "pct_q05",
                                                                    "pct_q95")}}
INSERT_SQL = text(
    f"INSERT INTO model.route_daily_scores (run_id, {', '.join(_ROW_COLS)}) SELECT :run_id, * FROM unnest("
    + ", ".join(f"CAST(:{c} AS {_ROW_CASTS[c]})" for c in _ROW_COLS) + ")")
FINISH_SQL = text("UPDATE model.daily_runs SET status = :status, finished_at = now(), cells_total = :total, "
                  "cells_ok = :ok, cells_failed = :failed, rows_written = :rows, units_spent = :units, note = :note "
                  "WHERE run_id = :run_id")
SUPERSEDE_SQL = text("UPDATE model.daily_runs SET status = 'superseded' WHERE status = 'published' "
                     "AND model_version = :v AND run_date = :d0 AND run_id <> :run_id")
PRUNE_SQL = (
    text("DELETE FROM model.route_daily_scores WHERE run_id IN "
         "(SELECT run_id FROM model.daily_runs WHERE status IN ('failed', 'superseded'))"),
    text("DELETE FROM model.route_daily_scores d USING (SELECT run_id FROM model.daily_runs WHERE status = 'published' "
         "ORDER BY run_id DESC OFFSET :keep) old WHERE d.run_id = old.run_id AND d.lead_day > 0"),
    # Run rows stay (a few hundred a year): they are the unit-spend ledger the monthly caps sum.
    text("DELETE FROM model.route_daily_scores d USING model.daily_runs r WHERE d.run_id = r.run_id "
         "AND r.run_date < CAST(:d0 AS date) - CAST(:archive AS integer)"),
    text("DELETE FROM forecast_cell_extras WHERE date < CAST(:d0 AS date) - CAST(:extras AS integer)"),
)


@dataclass(frozen=True)
class RouteRow:
    route_id: int
    group: str
    month: int
    rr: tuple[float, float, float]
    cell: tuple[int, str] | None
    sandstone: bool
    elevation_m: float | None


def days_for(d0: date) -> list[date]:
    return [d0 + timedelta(days=i) for i in range(N_DAYS)]


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


async def read_routes(conn: AsyncConnection, version: str, d0: date) -> list[RouteRow]:
    months = sorted({d.month for d in days_for(d0)})
    out = []
    for rid, g, m, mean, lo, hi, bucket, tz, lith, elev in (await conn.execute(
            ROUTES_SQL, {"v": version, "months": months})).all():
        cell = (int(bucket), str(tz)) if bucket is not None and tz is not None else None
        out.append(RouteRow(int(rid), str(g), int(m), (float(mean), float(lo), float(hi)), cell,
                            lith is not None and "sandstone" in str(lith).lower(),
                            None if elev is None else float(elev)))
    return out


def cells_of(routes: Sequence[RouteRow]) -> list[Location]:
    keys = sorted({r.cell for r in routes if r.cell is not None})
    return [Location(b, *bucket_center(b), tz) for b, tz in keys]


Weather = dict[tuple[int, str, date], tuple[float | None, ...]]
Clim = dict[tuple[int, int], tuple[float | None, ...]]
Elev = dict[tuple[int, int], float]


async def read_weather(conn: AsyncConnection, cells: Sequence[Location], d0: date) -> tuple[Weather, Clim, Elev]:
    rows = (await conn.execute(WEATHER_SQL, {
        "b": [c.grid_bucket for c in cells], "t": [c.tz for c in cells],
        "s": d0 - timedelta(days=1), "e": d0 + timedelta(days=N_DAYS - 1)})).all()
    weather = {(int(r[0]), str(r[1]), r[2]): tuple(None if v is None else float(v) for v in r[3:]) for r in rows}
    span = [d0 + timedelta(days=i) for i in range(-1, N_DAYS)]
    buckets = sorted({c.grid_bucket for c in cells})
    clim = {(int(r[0]), int(r[1])): tuple(None if v is None else float(v) for v in r[2:])
            for r in (await conn.execute(CLIM_SQL, {"b": buckets,
                                                    "doys": sorted({calendar_doy(d) for d in span})})).all()}
    elev = {(int(b), int(m)): float(e) for b, m, e in (await conn.execute(
        ELEV_SQL, {"b": buckets, "m": sorted({d.month for d in span})})).all() if e is not None}
    return weather, clim, elev


def day_values(weather: Weather, clim: Clim, cell: tuple[int, str], day: date) -> DayValues | None:
    """The cell's forecast day against its own climatology, looked up by calendar_doy as in training."""
    today = weather.get((*cell, day))
    if today is None:
        return None
    prev = weather.get((*cell, day - timedelta(days=1)))
    cl = clim.get((cell[0], calendar_doy(day)), (None, None, None, None))
    return DayValues(tmax=today[0], tmin=today[1], precip=today[2], snow=today[3], gust=today[4],
                     precip_prev=None if prev is None else prev[2], snow_prev=None if prev is None else prev[3],
                     tmax_p90=cl[0], tmin_p10=cl[1], precip_p90=cl[2], gust_p90=cl[3])


def day_inputs(routes: Sequence[RouteRow], weather: Weather, clim: Clim, elev: Elev, ok: set[tuple[int, str]],
               day: date, lead: int, *, rules_enabled: bool, adopted: dict[tuple[str, Family], Adopted] | None,
               miss_rate_max: float = 0.01, caps: dict[Family, float] | None = None) -> DayInputs:
    todays = [r for r in routes if r.month == day.month]
    n = len(todays)
    cm, lo, hi = np.ones(n), np.ones(n), np.ones(n)
    mask = np.zeros(n, dtype=np.int16)
    source = np.full(n, CM_SOURCE_CODES["disabled"], dtype=np.int8)
    facs: dict[Family, list[Any]] = {"rock_family": factors_for("rock_family"), "mountain": factors_for("mountain")}
    for i, r in enumerate(todays):
        if not rules_enabled:
            continue
        if adopted is None:
            source[i] = CM_SOURCE_CODES["no_model"]
            continue
        # Only cells fetched tonight count as forecast: a stale row from an earlier night is not tonight's.
        v = day_values(weather, clim, r.cell, day) if r.cell is not None and r.cell in ok else None
        if v is None or r.cell is None:
            source[i] = CM_SOURCE_CODES["no_forecast"]
            continue
        cell_elev = elev.get((r.cell[0], day.month))
        delta = r.elevation_m - cell_elev if r.elevation_m is not None and cell_elev is not None else 0.0
        fam = FAMILY_OF[r.group]
        fl = facs[fam]
        cm[i], lo[i], hi[i], mask[i] = cm_for(adopted, r.group, indicators(v, r.group, delta, r.sandstone, fl), fl,
                                              lead=lead, miss_rate_max=miss_rate_max,
                                              cap=(caps or {}).get(fam, CM_MAX))
        source[i] = CM_SOURCE_CODES["rules"]
    return DayInputs(
        route_id=np.array([r.route_id for r in todays], dtype=np.int64),
        group=np.array([r.group for r in todays], dtype=np.str_),
        rr_mean=np.array([r.rr[0] for r in todays], dtype=np.float64),
        rr_q05=np.array([r.rr[1] for r in todays], dtype=np.float64),
        rr_q95=np.array([r.rr[2] for r in todays], dtype=np.float64),
        cm=cm, cm_lo=lo, cm_hi=hi, mask=mask, source=source)


async def insert_day(conn: AsyncConnection, run_id: int, day: date, lead: int, d: DayInputs) -> int:
    if d.route_id.shape[0] == 0:
        return 0
    s = score_day(d)
    n = s.route_id.shape[0]
    cols: dict[str, list[Any]] = {
        "score_date": [day] * n, "route_id": [int(v) for v in s.route_id], "lead_day": [lead] * n,
        "cm_source": [_CODE_NAMES[int(c)] for c in s.cm_source], "rule_mask": [int(v) for v in s.rule_mask],
        **{c: [float(v) for v in getattr(s, c)] for c in ("cm", "cm_lo", "cm_hi", "percentile", "pct_q05", "pct_q95")}}
    for start in range(0, n, INSERT_CHUNK):
        await conn.execute(INSERT_SQL, {"run_id": run_id, **{c: v[start:start + INSERT_CHUNK] for c, v in cols.items()}})
    return n


@dataclass(frozen=True)
class Clients:
    free: ForecastClient | None
    paid: ForecastClient | None


@dataclass(frozen=True)
class Caps:
    night: int
    paid_month: int
    free_day: int
    free_month: int


async def compress_weeks(conn: AsyncConnection, d0: date) -> int:
    """The two finished weeks before d0 (the second covers a Monday run that failed); idempotent."""
    n = 0
    for ws in (monday(d0) - timedelta(days=14), monday(d0) - timedelta(days=7)):
        n += (await conn.execute(WEEKLY_SQL, {"ws": ws})).rowcount
    return n


async def run_daily(engine: AsyncEngine, clients: Clients, *, d0: date, rules_enabled: bool, bucket: UnitBucket,
                    caps: Caps, archive_days: int) -> dict[str, Any]:
    async with engine.connect() as lock_conn:
        got = (await lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY})).scalar_one()
        await lock_conn.commit()
        if not got:
            return {"ok": True, "skipped": "another run holds the lock"}
        try:
            return await _run_locked(engine, clients, d0=d0, rules_enabled=rules_enabled, bucket=bucket, caps=caps,
                                     archive_days=archive_days)
        finally:
            await lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            await lock_conn.commit()


async def _run_locked(engine: AsyncEngine, clients: Clients, *, d0: date, rules_enabled: bool, bucket: UnitBucket,
                      caps: Caps, archive_days: int) -> dict[str, Any]:
    async with engine.begin() as conn:
        await conn.execute(STALE_SQL)
        version = (await conn.execute(ACTIVE_SQL)).scalar_one_or_none()
        if version is None:
            return {"ok": False, "reason": "no_active_version"}
        cm_version, adopted_map, cm_caps = await load_active(conn)
        adopted = adopted_map if cm_version is not None else None
        routes = await read_routes(conn, str(version), d0)
        cells = cells_of(routes)
        spent = {str(t): (0.0 if day is None else float(day), 0.0 if month is None else float(month))
                 for t, day, month in (await conn.execute(SPENT_SQL, {"d0": d0})).all()}
        planned = units_for(len(cells))
        base = {"d0": d0, "v": str(version), "rv": cm_version or "none", "cm": rules_enabled}
        try:
            tier: Tier = choose_tier(planned, spent, has_free=clients.free is not None,
                                     has_paid=clients.paid is not None, night_cap=caps.night,
                                     paid_month_cap=caps.paid_month, free_day_cap=caps.free_day,
                                     free_month_cap=caps.free_month)
        except Exception as exc:
            run_id = (await conn.execute(FAIL_EARLY_SQL, {**base, "cells": len(cells), "note": str(exc)})).scalar_one()
            return {"ok": False, "reason": "budget", "detail": str(exc), "run_id": run_id}
        run_id = int((await conn.execute(START_SQL, {**base, "tier": tier})).scalar_one())
    client = clients.free if tier == "free" else clients.paid
    assert client is not None

    fetch_run = uuid.uuid4()

    async def write(days: Sequence[DayRow], extras: Sequence[ExtraRow]) -> int:
        async with engine.begin() as c:
            n = await upsert_rows(c, days, run_id=fetch_run)
            await upsert_extras(c, extras, run_id=fetch_run)
            return n

    report = ValidationReport(source="open_meteo_forecast")
    outcome = await fetch_all(client, cells, d0, bucket=bucket, write=write, report=report)
    share = len(outcome.ok) / len(cells) if cells else 0.0

    rows = 0
    async with engine.begin() as conn:
        weather, clim, elev = await read_weather(conn, cells, d0) if cells else ({}, {}, {})
        for lead, day in enumerate(days_for(d0)):
            rows += await insert_day(conn, run_id, day, lead, day_inputs(
                routes, weather, clim, elev, outcome.ok, day, lead, rules_enabled=rules_enabled, adopted=adopted,
                miss_rate_max=settings.CM_MISS_RATE_MAX, caps=cm_caps))

    publish = rows > 0 and (share >= MIN_CELL_SHARE or not rules_enabled or not adopted)
    reasons: defaultdict[str, int] = defaultdict(int)
    for why in outcome.failed.values():
        reasons[why] += 1
    note = None if publish else f"cells ok {share:.2%} (min {MIN_CELL_SHARE:.0%}) or no rows"
    weekly = 0
    async with engine.begin() as conn:
        if publish:
            await conn.execute(SUPERSEDE_SQL, {"v": str(version), "d0": d0, "run_id": run_id})
        await conn.execute(FINISH_SQL, {
            "status": "published" if publish else "failed", "total": len(cells), "ok": len(outcome.ok),
            "failed": len(outcome.failed), "rows": rows, "units": float(outcome.units), "note": note, "run_id": run_id})
        # Before the prune: the week's lead-0 rows are what it compresses.
        weekly = await compress_weeks(conn, d0)
        params = {"keep": KEEP_WHOLE_RUNS, "d0": d0, "archive": archive_days, "extras": EXTRAS_KEEP_DAYS}
        for stmt in PRUNE_SQL:
            await conn.execute(stmt, {k: params[k] for k in params if f":{k}" in str(stmt)})
    return {"ok": publish, "run_id": run_id, "version": str(version), "cm_version": cm_version, "tier": tier,
            "cells": len(cells), "cells_ok": len(outcome.ok), "rows": rows, "units": outcome.units,
            "rules": rules_enabled, "factors_adopted": len(adopted or {}), "weekly_rows": weekly,
            "failures": dict(reasons), "quarantined": report.quarantined_total()}


def run() -> dict[str, Any]:
    url = settings.SCORER_DATABASE_URL
    if not settings.DAILY_SCORES_ENABLED or not url:
        logger.warning("daily scores skipped: DAILY_SCORES_ENABLED is off or SCORER_DATABASE_URL is unset")
        return {"ok": True, "skipped": "disabled"}

    async def go() -> dict[str, Any]:
        engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args_for(url))
        mode = settings.OPEN_METEO_FORECAST_TIER
        free = ForecastClient(None, allow_public=True) if mode in ("free", "free_then_paid") else None
        key = settings.OPEN_METEO_API_KEY
        paid = ForecastClient(key) if mode in ("paid", "free_then_paid") and key else None
        try:
            return await run_daily(engine, Clients(free, paid), d0=utc_today(),
                                   rules_enabled=settings.DAILY_CM_RULES_ENABLED,
                                   bucket=UnitBucket(settings.DAILY_FORECAST_UNITS_PER_MINUTE),
                                   caps=Caps(night=settings.DAILY_FORECAST_NIGHT_UNIT_CAP,
                                             paid_month=settings.DAILY_FORECAST_MONTHLY_UNIT_CAP,
                                             free_day=settings.OPEN_METEO_FREE_DAY_CAP,
                                             free_month=settings.OPEN_METEO_FREE_MONTH_CAP),
                                   archive_days=settings.DAILY_ARCHIVE_DAYS)
        finally:
            for c in (free, paid):
                if c is not None:
                    await c.aclose()
            await engine.dispose()

    try:
        result = asyncio.run(go())
    except Exception as exc:
        logger.error("daily scores failed: %s", type(exc).__name__)
        ping(settings.HEALTHCHECKS_DAILY_URL, "/fail")
        raise
    if result.get("ok"):
        ping(settings.HEALTHCHECKS_DAILY_URL, "")
    else:
        logger.error("daily scores run not published: %s", result)
        ping(settings.HEALTHCHECKS_DAILY_URL, "/fail")
    return result


@celery_app.task(name="app.tasks.daily_scores.daily_scores")
def daily_scores() -> dict[str, Any]:
    return run()
