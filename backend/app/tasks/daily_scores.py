"""Nightly daily scores (spec 2026-12-22 §5): fetch the 7-day forecast per weather cell, compute CM with
app.ml.rules (or CM = 1 while DAILY_CM_RULES_ENABLED is off), rank per type group per day, and publish
one model.daily_runs run. Readers serve only a published run, so a half-written run is never seen.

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
from numpy.typing import NDArray
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.celery_app import celery_app
from app.config import settings
from app.db.ssl import connect_args_for
from app.healthchecks import ping
from app.ml.daily import CM_SOURCE_CODES, N_DAYS, DayInputs, score_day
from app.ml.rules import RULES_VERSION, DayWeather
from app.pipelines.cell_conditions import DayRow, upsert_rows
from app.pipelines.forecast import (ExtraRow, ForecastClient, UnitBucket, check_budget, fetch_all, units_for,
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
MONTH_SPENT_SQL = text("SELECT sum(units_spent) FROM model.daily_runs "
                       "WHERE run_date >= CAST(date_trunc('month', CAST(:d0 AS date)) AS date)")
START_SQL = text("INSERT INTO model.daily_runs (run_date, model_version, rules_version, cm_enabled, status) "
                 "VALUES (:d0, :v, :rv, :cm, 'running') RETURNING run_id")
FAIL_EARLY_SQL = text(
    "INSERT INTO model.daily_runs (run_date, model_version, rules_version, cm_enabled, status, finished_at, "
    "cells_total, note) VALUES (:d0, :v, :rv, :cm, 'failed', now(), :cells, :note) RETURNING run_id")
ROUTES_SQL = text(
    "SELECT s.route_id, s.type_group, s.month, s.rr_mean, s.rr_q05, s.rr_q95, f.grid_bucket, p.tz, f.lithology "
    "FROM model.route_scores s "
    "LEFT JOIN route_static_features f ON f.route_id = s.route_id "
    "LEFT JOIN feature_points p ON p.point_key = f.point_key "
    "WHERE s.model_version = :v AND s.month = ANY(CAST(:months AS smallint[])) AND NOT s.insufficient "
    "ORDER BY s.route_id, s.month")
WEATHER_SQL = text(
    "SELECT c.grid_bucket, c.tz, c.date, c.tmax, c.tmin, c.snowfall_cm, c.gust_max_ms, e.rain_mm, e.weather_code, "
    "e.precip_prob_max FROM cell_daily_conditions c "
    "LEFT JOIN forecast_cell_extras e ON e.grid_bucket = c.grid_bucket AND e.tz = c.tz AND e.date = c.date "
    "JOIN unnest(CAST(:b AS integer[]), CAST(:t AS text[])) AS k(b, t) ON k.b = c.grid_bucket AND k.t = c.tz "
    "WHERE c.date BETWEEN :s AND :e")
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
    text("DELETE FROM model.daily_runs WHERE run_date < CAST(:d0 AS date) - CAST(:archive AS integer)"),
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


def days_for(d0: date) -> list[date]:
    return [d0 + timedelta(days=i) for i in range(N_DAYS)]


async def read_routes(conn: AsyncConnection, version: str, d0: date) -> list[RouteRow]:
    months = sorted({d.month for d in days_for(d0)})
    out = []
    for rid, g, m, mean, lo, hi, bucket, tz, lith in (await conn.execute(
            ROUTES_SQL, {"v": version, "months": months})).all():
        cell = (int(bucket), str(tz)) if bucket is not None and tz is not None else None
        out.append(RouteRow(int(rid), str(g), int(m), (float(mean), float(lo), float(hi)), cell,
                            lith is not None and "sandstone" in str(lith).lower()))
    return out


def cells_of(routes: Sequence[RouteRow]) -> list[Location]:
    keys = sorted({r.cell for r in routes if r.cell is not None})
    return [Location(b, *bucket_center(b), tz) for b, tz in keys]


_WX_FIELDS = ("tmax", "tmin", "snow", "gust", "rain", "code", "prob")


async def read_weather(conn: AsyncConnection, cells: Sequence[Location], d0: date) -> dict[tuple[int, str, date],
                                                                                         tuple[float, ...]]:
    rows = (await conn.execute(WEATHER_SQL, {
        "b": [c.grid_bucket for c in cells], "t": [c.tz for c in cells],
        "s": d0 - timedelta(days=1), "e": d0 + timedelta(days=N_DAYS - 1)})).all()
    return {(int(r[0]), str(r[1]), r[2]): tuple(np.nan if v is None else float(v) for v in r[3:]) for r in rows}


def day_inputs(routes: Sequence[RouteRow], cells: Sequence[Location], weather: dict[tuple[int, str, date],
               tuple[float, ...]], ok: set[tuple[int, str]], day: date, lead: int) -> DayInputs:
    todays = [r for r in routes if r.month == day.month]
    index = {(c.grid_bucket, c.tz): i for i, c in enumerate(cells)}
    nan = (np.nan,) * len(_WX_FIELDS)

    def column(d: date, k: int) -> NDArray[np.float64]:
        return np.array([weather.get((c.grid_bucket, c.tz, d), nan)[k] for c in cells], dtype=np.float64)

    today = {f: column(day, k) for k, f in enumerate(_WX_FIELDS)}
    prev = day - timedelta(days=1)
    wx = DayWeather(tmax=today["tmax"], tmin=today["tmin"], rain=today["rain"], snow=today["snow"],
                    gust=today["gust"], code=today["code"], prob=today["prob"],
                    rain_prev=column(prev, _WX_FIELDS.index("rain")), snow_prev=column(prev, _WX_FIELDS.index("snow")))
    # Only cells fetched tonight count as forecast: a stale row from an earlier night is not tonight's forecast.
    has = np.array([(c.grid_bucket, c.tz) in ok and (c.grid_bucket, c.tz, day) in weather for c in cells], dtype=bool)
    return DayInputs(
        route_id=np.array([r.route_id for r in todays], dtype=np.int64),
        group=np.array([r.group for r in todays], dtype=np.str_),
        cell=np.array([index[r.cell] if r.cell is not None else -1 for r in todays], dtype=np.int64),
        sandstone=np.array([r.sandstone for r in todays], dtype=bool),
        rr_mean=np.array([r.rr[0] for r in todays], dtype=np.float64),
        rr_q05=np.array([r.rr[1] for r in todays], dtype=np.float64),
        rr_q95=np.array([r.rr[2] for r in todays], dtype=np.float64),
        weather=wx, has_forecast=has, lead=lead)


async def insert_day(conn: AsyncConnection, run_id: int, day: date, lead: int, d: DayInputs, *,
                     rules_enabled: bool) -> int:
    if d.route_id.shape[0] == 0:
        return 0
    s = score_day(d, rules_enabled=rules_enabled)
    n = s.route_id.shape[0]
    cols: dict[str, list[Any]] = {
        "score_date": [day] * n, "route_id": [int(v) for v in s.route_id], "lead_day": [lead] * n,
        "cm_source": [_CODE_NAMES[int(c)] for c in s.cm_source], "rule_mask": [int(v) for v in s.rule_mask],
        **{c: [float(v) for v in getattr(s, c)] for c in ("cm", "cm_lo", "cm_hi", "percentile", "pct_q05", "pct_q95")}}
    for start in range(0, n, INSERT_CHUNK):
        await conn.execute(INSERT_SQL, {"run_id": run_id, **{c: v[start:start + INSERT_CHUNK] for c, v in cols.items()}})
    return n


async def run_daily(engine: AsyncEngine, client: ForecastClient, *, d0: date, rules_enabled: bool,
                    bucket: UnitBucket, month_cap: int, night_cap: int, archive_days: int) -> dict[str, Any]:
    async with engine.connect() as lock_conn:
        got = (await lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY})).scalar_one()
        await lock_conn.commit()
        if not got:
            return {"ok": True, "skipped": "another run holds the lock"}
        try:
            return await _run_locked(engine, client, d0=d0, rules_enabled=rules_enabled, bucket=bucket,
                                     month_cap=month_cap, night_cap=night_cap, archive_days=archive_days)
        finally:
            await lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            await lock_conn.commit()


async def _run_locked(engine: AsyncEngine, client: ForecastClient, *, d0: date, rules_enabled: bool,
                      bucket: UnitBucket, month_cap: int, night_cap: int, archive_days: int) -> dict[str, Any]:
    async with engine.begin() as conn:
        await conn.execute(STALE_SQL)
        version = (await conn.execute(ACTIVE_SQL)).scalar_one_or_none()
        if version is None:
            return {"ok": False, "reason": "no_active_version"}
        routes = await read_routes(conn, str(version), d0)
        cells = cells_of(routes)
        spent_raw = (await conn.execute(MONTH_SPENT_SQL, {"d0": d0})).scalar_one()
        spent = 0.0 if spent_raw is None else float(spent_raw)
        planned = units_for(len(cells))
        base = {"d0": d0, "v": str(version), "rv": RULES_VERSION, "cm": rules_enabled}
        try:
            check_budget(planned, spent, month_cap=month_cap, night_cap=night_cap)
        except Exception as exc:
            run_id = (await conn.execute(FAIL_EARLY_SQL, {**base, "cells": len(cells), "note": str(exc)})).scalar_one()
            return {"ok": False, "reason": "budget", "detail": str(exc), "run_id": run_id}
        run_id = int((await conn.execute(START_SQL, base)).scalar_one())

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
        weather = await read_weather(conn, cells, d0) if cells else {}
        for lead, day in enumerate(days_for(d0)):
            rows += await insert_day(conn, run_id, day, lead, day_inputs(routes, cells, weather, outcome.ok, day, lead),
                                     rules_enabled=rules_enabled)

    publish = rows > 0 and (share >= MIN_CELL_SHARE or not rules_enabled)
    reasons: defaultdict[str, int] = defaultdict(int)
    for why in outcome.failed.values():
        reasons[why] += 1
    note = None if publish else f"cells ok {share:.2%} (min {MIN_CELL_SHARE:.0%}) or no rows"
    async with engine.begin() as conn:
        if publish:
            await conn.execute(SUPERSEDE_SQL, {"v": str(version), "d0": d0, "run_id": run_id})
        await conn.execute(FINISH_SQL, {
            "status": "published" if publish else "failed", "total": len(cells), "ok": len(outcome.ok),
            "failed": len(outcome.failed), "rows": rows, "units": float(outcome.units), "note": note, "run_id": run_id})
        params = {"keep": KEEP_WHOLE_RUNS, "d0": d0, "archive": archive_days, "extras": EXTRAS_KEEP_DAYS}
        for stmt in PRUNE_SQL:
            await conn.execute(stmt, {k: params[k] for k in params if f":{k}" in str(stmt)})
    return {"ok": publish, "run_id": run_id, "version": str(version), "cells": len(cells), "cells_ok": len(outcome.ok),
            "rows": rows, "units": outcome.units, "rules": rules_enabled, "failures": dict(reasons),
            "quarantined": report.quarantined_total()}


def run() -> dict[str, Any]:
    url = settings.SCORER_DATABASE_URL
    if not settings.DAILY_SCORES_ENABLED or not url:
        logger.warning("daily scores skipped: DAILY_SCORES_ENABLED is off or SCORER_DATABASE_URL is unset")
        return {"ok": True, "skipped": "disabled"}

    async def go() -> dict[str, Any]:
        engine = create_async_engine(url, poolclass=NullPool, connect_args=connect_args_for(url))
        client = ForecastClient(settings.OPEN_METEO_API_KEY, allow_public=settings.OPEN_METEO_FORECAST_ALLOW_PUBLIC)
        try:
            return await run_daily(engine, client, d0=utc_today(), rules_enabled=settings.DAILY_CM_RULES_ENABLED,
                                   bucket=UnitBucket(settings.DAILY_FORECAST_UNITS_PER_MINUTE),
                                   month_cap=settings.DAILY_FORECAST_MONTHLY_UNIT_CAP,
                                   night_cap=settings.DAILY_FORECAST_NIGHT_UNIT_CAP,
                                   archive_days=settings.DAILY_ARCHIVE_DAYS)
        finally:
            await client.aclose()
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
