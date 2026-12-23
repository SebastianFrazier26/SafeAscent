"""The yearly Open-Meteo Professional window: the only code path that calls the ERA5 archive.

Standard excludes the archive API, so every ERA5 call happens inside a declared 30-day
Professional window (January, on or after the 10th; the first window may start any day).
One run, under the window lock for its whole length: register new points, prune stopgap and
forecast rows older than 3 years and move non-incident ERA5 years older than that into the weather
archive (deleted only once verified there), fill every series' ERA5 gaps (the prior year's days replace stopgap
rows, plus a 90-day re-fetch behind each span's end; new series get 3 years; incident series
reach back to --incident-start), then rebuild normals for buckets that are pending or out of
period, buying only the years the weather archive and the stored series lack. --max-units caps the window's
cumulative spend across runs. `topup` is the yearly entry point: `--dry-run` prints what it would buy.

Data jobs run from the CLI in the pipelines env (runbooks start them with bg_start), never
from Celery.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.pipelines import era5_fill, normals, weather_archive
from app.pipelines.era5_fill import (
    Chunk,
    Gap,
    SeriesCoverage,
    history_start,
    last_era5_day,
    load_coverage,
    plan_chunks,
    series_gaps,
)
from app.pipelines.grid import grid_bucket_sql
from app.pipelines.localday import (
    INCIDENT_FROM_WHERE_SQL,
    ROUTE_POINTS_SQL,
    register_logged,
    registrable,
    us_state_record,
)
from app.pipelines.open_meteo import DAILY_VARS, ArchiveClient, cost_units
from app.pipelines.pro_window import (
    PLAN_STOP_UNITS,
    Budget,
    Clock,
    ProWindow,
    require_initial_allowed,
    require_open,
    units_spent,
    window_lock,
)

# R7 (unverified): the archive's latest months are preliminary ERA5T, replaced later by final
# ERA5. Cheap to re-buy; unchanged values are not rewritten, and a NULL never erases a stored value
# (cell_conditions' equal-rank guards).
REFRESH_DAYS = 90
# M3: consecutive failed or rejected chunks/batches before the window stops. Each failed request
# may already have been billed for every retry, so a long outage must not run down the budget.
FAILURE_BREAKER = 3

_TZ_CONDITION = "AND t.tz IS NOT NULL "
if _TZ_CONDITION not in INCIDENT_FROM_WHERE_SQL:
    raise RuntimeError("localday's incident filter changed; update the unregistered-point estimate")
_INCIDENT_POINTS_ANY_TZ_SQL = (
    f"SELECT DISTINCT a.latitude, a.longitude, a.state {INCIDENT_FROM_WHERE_SQL.replace(_TZ_CONDITION, '')}"
)


def _with_refresh(coverage: Sequence[SeriesCoverage], gaps: Sequence[Gap], window: ProWindow | None) -> list[Gap]:
    """Start each forward gap that continues a span REFRESH_DAYS back inside it (never before its
    first day), once per window (I2): only a span that ends before the window's first lag edge was
    last filled in an earlier window. A later-day rerun inside this window buys just its new days.
    No window (a plan without --window-start) refreshes every continued span, an upper bound."""
    spans = {(s.grid_bucket, s.tz): s for s in coverage}
    fresh_from = last_era5_day(window.start) if window is not None else None
    out: list[Gap] = []
    for g in gaps:
        s = spans[(g.grid_bucket, g.tz)]
        if (g.direction == "forward" and s.first is not None and s.last is not None
                and g.start == s.last + timedelta(days=1) and (fresh_from is None or s.last < fresh_from)):
            g = dataclasses.replace(g, start=max(s.first, s.last - timedelta(days=REFRESH_DAYS - 1)))
        out.append(g)
    return out


def plan_fill(
    coverage: Sequence[SeriesCoverage],
    *,
    today: date,
    incident_start: date,
    batch: int,
    years_per_chunk: int,
    window: ProWindow | None,
    refresh: bool = True,
) -> list[Chunk]:
    gaps = series_gaps(coverage, today=today, incident_start=incident_start)
    if refresh:
        gaps = _with_refresh(coverage, gaps, window)
    return plan_chunks(gaps, batch=batch, years_per_chunk=years_per_chunk)


async def plan(
    conn: AsyncConnection,
    *,
    today: date,
    incident_start: date,
    batch: int,
    years_per_chunk: int,
    window: ProWindow | None,
) -> tuple[list[Chunk], list[tuple[int, str]]]:
    chunks = plan_fill(await load_coverage(conn), today=today, incident_start=incident_start, batch=batch,
                       years_per_chunk=years_per_chunk, window=window)
    return chunks, await normals.normals_due(conn, today=today)


def _normals_units(n_buckets: int, today: date) -> int:
    # An upper bound: buckets whose stored ERA5 already covers a year derive it for free.
    start_year, end_year = normals.window(today)
    return cost_units(n_buckets, len(DAILY_VARS), (date(end_year, 12, 31) - date(start_year, 1, 1)).days + 1)


def projected_complete_years(
    coverage: Sequence[SeriesCoverage], *, today: date, incident_start: date, start_year: int, end_year: int,
) -> dict[tuple[int, str], set[int]]:
    """The years of [start_year, end_year] each series will hold whole once the planned fill succeeds: the
    fill makes every span reach from min(first, its needed start) to the lag edge."""
    end, base = last_era5_day(today), history_start(today)
    out: dict[tuple[int, str], set[int]] = {}
    for s in coverage:
        need = min(incident_start, base) if s.incident else base
        lo = need if s.first is None else min(s.first, need)
        out[(s.grid_bucket, s.tz)] = {y for y in range(start_year, end_year + 1)
                                      if date(y, 1, 1) >= lo and date(y, 12, 31) <= end}
    return out


async def normals_after_fill(
    conn: AsyncConnection, coverage: Sequence[SeriesCoverage], due: Sequence[tuple[int, str]], *, today: date,
    incident_start: date,
) -> list[normals.BucketPlan]:
    """What normals.run will buy after this window's fill: years already archived or stored are free, and so
    are the years the fill completes. Assumes the fill succeeds; a failed chunk's years are bought by normals."""
    start_year, end_year = normals.window(today)
    stored = await normals.stored_complete_years(conn, due, start_year, end_year)
    projected = projected_complete_years(coverage, today=today, incident_start=incident_start,
                                         start_year=start_year, end_year=end_year)
    for b, tz in due:
        stored.setdefault(b, set()).update(projected.get((b, tz), set()))
    archived = await weather_archive.archived_years(conn, due, start_year, end_year)
    return normals.plan_buckets(due, stored, archived, start_year, end_year)


async def topup_dry_run(
    conn: AsyncConnection,
    *,
    today: date,
    incident_start: date,
    batch: int,
    years_per_chunk: int,
    window: ProWindow,
    max_units: int,
) -> dict[str, object]:
    """Read-only: the unit cost of `topup` (= run) now, with the prune's span changes applied as plan_report
    does. Unregistered points are not counted (run registers them first; `plan` estimates them)."""
    _check_incident_start(incident_start)
    coverage = era5_fill.coverage_after_move(await load_coverage(conn), await era5_fill.old_years(conn, today=today))
    chunks = plan_fill(coverage, today=today, incident_start=incident_start, batch=batch,
                       years_per_chunk=years_per_chunk, window=window)
    due = await normals.normals_due(conn, today=today)
    plans = await normals_after_fill(conn, coverage, due, today=today, incident_start=incident_start)
    spent = await units_spent(conn, window)
    fill_units = sum(c.units() for c in chunks)
    normals_units = normals.purchase_units(plans)
    start_year, end_year = normals.window(today)
    return {
        "mode": "topup-dry-run", "period": [start_year, end_year], "chunks": len(chunks), "fill_units": fill_units,
        "normals_buckets_due": len(due), "normals_buckets_buying": sum(1 for p in plans if p.buy),
        "normals_years_to_buy": sum(y1 - y0 + 1 for p in plans for y0, y1 in p.buy),
        "normals_units": normals_units, "total_units": fill_units + normals_units,
        "window_units_spent": spent, "max_units": max_units,
        "fits_max_units": spent + fill_units + normals_units <= max_units,
    }


async def plan_report(
    conn: AsyncConnection,
    *,
    today: date,
    incident_start: date,
    batch: int,
    years_per_chunk: int,
    window: ProWindow | None,
) -> dict[str, object]:
    """Read-only, so run register first. run prunes before planning: stopgap/forecast rows go, and a route
    series' complete ERA5 years older than 3 years move to the weather archive, which moves its span start (or
    clears a span with nothing left, so the fill buys its 3 years again). This report applies the same span
    changes to the coverage (era5_fill.coverage_after_move, assuming every old year verifies), so the fill
    planned here is the fill run buys. normals_units is the old upper bound (every due bucket buys its whole
    window); normals_units_expected counts only the years neither the weather archive nor the stored series
    will hold once this fill has succeeded."""
    _check_incident_start(incident_start)
    if window is not None and window.initial:
        await require_initial_allowed(conn, window)
    coverage = era5_fill.coverage_after_move(await load_coverage(conn), await era5_fill.old_years(conn, today=today))
    chunks, plain = (plan_fill(coverage, today=today, incident_start=incident_start, batch=batch,
                               years_per_chunk=years_per_chunk, window=window, refresh=r) for r in (True, False))
    due = await normals.normals_due(conn, today=today)
    spent = await units_spent(conn, window) if window is not None else None
    fill_units = sum(c.units() for c in chunks)
    normals_units = _normals_units(len(due), today)
    normals_plans = await normals_after_fill(conn, coverage, due, today=today, incident_start=incident_start)
    incident_new, route_new = await _unregistered_buckets(conn)
    end = last_era5_day(today)
    unregistered_units = (
        cost_units(incident_new, len(DAILY_VARS), max(0, (end - min(incident_start, history_start(today))).days + 1))
        + cost_units(route_new, len(DAILY_VARS), max(0, (end - history_start(today)).days + 1))
        + _normals_units(incident_new + route_new, today)
    )
    total = fill_units + normals_units + unregistered_units + (spent or 0)
    report: dict[str, object] = {
        "mode": "plan", "chunks": len(chunks), "fill_units": fill_units,
        "refresh_units": fill_units - sum(c.units() for c in plain), "normals_buckets": len(due),
        "normals_units": normals_units, "normals_units_expected": normals.purchase_units(normals_plans),
        "normals_years_to_buy": sum(y1 - y0 + 1 for p in normals_plans for y0, y1 in p.buy),
        "unregistered_incident_buckets": incident_new,
        "unregistered_route_buckets": route_new, "unregistered_units_estimate": unregistered_units,
        "window_units_spent": spent, "total_units": total, "plan_stop_units": PLAN_STOP_UNITS,
        "over_plan_stop": total > PLAN_STOP_UNITS,
    }
    if incident_new or route_new:
        report["warning"] = (f"{incident_new + route_new} point buckets are not registered. "
                             "total_units includes an estimate for them "
                             "(run `register` first for an exact plan)")
    return report


async def _unregistered_buckets(conn: AsyncConnection) -> tuple[int, int]:
    """(incident, route-only) buckets with no series yet that hold a point register would accept.
    Counted before register has assigned accident zones, so the incident side drops the tz
    condition. Points register quarantines (outside the US, no US zone) are left out: they never
    get a series, so counting them left a warning no register run could clear. This is an
    estimate (run `register` first for an exact plan), not a bound: a new incident in a
    route-only bucket, or a bucket that straddles a timezone, is undercounted."""
    grid = grid_bucket_sql("p.lat", "p.lon")
    rows = (await conn.execute(text(
        f"WITH inc AS (SELECT DISTINCT p.lat, p.lon, p.state, {grid} AS b "
        f"FROM ({_INCIDENT_POINTS_ANY_TZ_SQL}) p(lat, lon, state)), "
        f"rte AS (SELECT DISTINCT p.lat, p.lon, p.us_record, {grid} AS b FROM ({ROUTE_POINTS_SQL}) p(lat, lon, us_record)), "
        "reg AS (SELECT DISTINCT grid_bucket AS b FROM grid_bucket_series) "
        "SELECT true AS incident, lat, lon, state, false, b FROM inc WHERE b NOT IN (SELECT b FROM reg) "
        "UNION ALL SELECT false, lat, lon, NULL, us_record, b FROM rte WHERE b NOT IN (SELECT b FROM reg)"
    ))).all()
    incident: set[int] = set()
    route: set[int] = set()
    for is_incident, lat, lon, state, us_record, bucket in rows:
        us = us_state_record(state) if is_incident else bool(us_record)
        if registrable(float(lat), float(lon), us_record=us):
            (incident if is_incident else route).add(int(bucket))
    return len(incident), len(route - incident)


def _check_incident_start(incident_start: date) -> None:
    # Incident series exist only for incidents from localday.INCIDENT_START (owner DP1), so any
    # day before INCIDENT_START_DEFAULT is bought for no incident.
    if incident_start < era5_fill.INCIDENT_START_DEFAULT:
        raise SystemExit(f"--incident-start {incident_start} is before {era5_fill.INCIDENT_START_DEFAULT}, "
                         "the earliest day an incident series needs")


class _ExportedKey(BaseSettings):
    # No env_file, unlike app.config.Settings: only the process environment is read (B8).
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    OPEN_METEO_API_KEY: str = ""


def archive_client(environ: Mapping[str, str] | None = None) -> ArchiveClient:
    """Owner ruling B8 (fail closed): the paid key must be exported into the process environment
    for this run. app.config.settings would also read it from backend/.env, so a key left in that
    file could start a billed run unnoticed; settings is deliberately not consulted. ArchiveClient's
    own refusal is an OpenMeteoError; a paid CLI run must stop cleanly before touching the database."""
    api_key = _ExportedKey().OPEN_METEO_API_KEY if environ is None else environ.get("OPEN_METEO_API_KEY", "")
    if not api_key.strip():
        raise SystemExit("OPEN_METEO_API_KEY is not set in the process environment; the archive needs the "
                         "Professional key exported for this run (a value only in backend/.env is refused), "
                         "and the public host is non-commercial")
    return ArchiveClient(api_key)


async def _prune(engine: AsyncEngine, today: date) -> dict[str, object]:
    try:
        async with engine.begin() as conn:
            kept, deleted = await era5_fill.prune(conn, today=today)
            await era5_fill.log_prune(conn, status="ok", kept=kept, deleted=deleted, problem=None)
    except era5_fill.PruneRefused as exc:
        async with engine.begin() as conn:
            await era5_fill.log_prune(conn, status="rejected", kept=exc.kept, deleted=0, problem=str(exc))
        return {"refused": str(exc)}
    # After the incident guard passed: which series are incident series decides what may move.
    moved = await era5_fill.move_old_years_to_archive(engine, today=today)
    return {"incident_series_kept": kept, "deleted_rows": deleted, "archive": moved}


async def run_window(
    engine_factory: Callable[[], AsyncEngine],
    client: ArchiveClient,
    *,
    window: ProWindow,
    today: date,
    max_units: int,
    batch: int,
    years_per_chunk: int,
    incident_start: date,
    clock: Clock | None = None,
) -> dict[str, object]:
    require_open(window, today)
    _check_incident_start(incident_start)
    engine = engine_factory()
    result: dict[str, object] = {"window": [window.start.isoformat(), window.end.isoformat()], "max_units": max_units}
    try:
        async with window_lock(engine):
            async with engine.connect() as conn:
                if window.initial:
                    await require_initial_allowed(conn, window)
                spent_before = await units_spent(conn, window)
            budget = Budget(max_units=max_units, spent=spent_before)
            result |= {"units_spent_before": spent_before, "register": await register_logged(engine)}
            # Before planning, as always: the prune moves old ERA5 years into the archive and moves those series'
            # span starts, so the plan must read the spans it leaves.
            result["prune"] = pruned = await _prune(engine, today)
            if "refused" in pruned:
                # The incident set looks broken; buying against it could skip or misplace paid history.
                result |= {"fill": {"skipped": "prune refused"}, "normals": {"skipped": "prune refused"},
                           "units_spent_window": budget.spent}
                return result
            async with engine.connect() as conn:
                chunks, due = await plan(conn, today=today, incident_start=incident_start, batch=batch,
                                         years_per_chunk=years_per_chunk, window=window)
            # Awaited here, never gathered: window_lock re-enters only for this task, and a child's
            # SystemExit would escape gather. Fill first, so normals derive from fresh ERA5.
            fill = await era5_fill.run(engine_factory, client, chunks, today=today, budget=budget, window=window,
                                       clock=clock, breaker=FAILURE_BREAKER)
            result["fill"] = fill
            if fill["stopped_key_refused"]:
                result["normals"] = {"skipped": "fill stopped: the archive refused the key"}
            elif fill["stopped_after_failures"]:
                result["normals"] = {"skipped": "fill stopped after consecutive failures"}
            else:
                result["normals"] = await normals.run(engine_factory, client, due, today=today, batch=batch,
                                                      budget=budget, pro_window=window, clock=clock,
                                                      breaker=FAILURE_BREAKER)
            result["units_spent_window"] = budget.spent
    finally:
        await engine.dispose()
    return result


def exit_status(result: dict[str, object]) -> int:
    """1 when any chunk or batch failed or was rejected, a breaker stopped the window, the archive
    refused the key, the window closed mid-run, the prune refused, or an old year could not be verified in
    the archive (it was kept)."""
    for part in ("fill", "normals"):
        value = result.get(part)
        if isinstance(value, dict) and (value.get("failed") or value.get("rejected")
                                        or value.get("stopped_after_failures") or value.get("stopped_window_closed")
                                        or value.get("stopped_key_refused")):
            return 1
    pruned = result.get("prune")
    if isinstance(pruned, dict) and ("refused" in pruned or (isinstance(pruned.get("archive"), dict)
                                                             and pruned["archive"].get("years_refused"))):
        return 1
    return 0


async def _main(args: argparse.Namespace) -> tuple[dict[str, object], int]:
    from app.pipelines.db import ingest_engine
    from app.utils.time_utils import utc_today

    today = utc_today()
    try:
        incident_start = date.fromisoformat(args.incident_start)
        window = ProWindow(date.fromisoformat(args.window_start), initial=args.initial_window) if args.window_start else None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    # The flag accepts only the owner start. A later day leaves early-1990 incident windows
    # incomplete; an earlier one buys days for no incident. The library check below refuses only
    # earlier days, so tests can plan small later-start scenarios.
    if incident_start != era5_fill.INCIDENT_START_DEFAULT:
        raise SystemExit(f"--incident-start {incident_start} must be {era5_fill.INCIDENT_START_DEFAULT}, "
                         "the day an incident series needs to start")
    if args.dry_run and args.command != "topup":
        raise SystemExit("--dry-run applies to topup only (plan is already read-only)")
    if args.command == "register":
        engine = ingest_engine()
        try:
            return await register_logged(engine), 0
        finally:
            await engine.dispose()
    if args.command == "plan":
        engine = ingest_engine()
        try:
            async with engine.connect() as conn:
                report = await plan_report(conn, today=today, incident_start=incident_start, batch=args.batch,
                                           years_per_chunk=args.years_per_chunk, window=window)
        finally:
            await engine.dispose()
        return report, 1 if report["over_plan_stop"] else 0
    if window is None:
        raise SystemExit(f"{args.command} needs --window-start")
    if args.command == "topup" and args.dry_run:
        engine = ingest_engine()
        try:
            async with engine.connect() as conn:
                report = await topup_dry_run(conn, today=today, incident_start=incident_start, batch=args.batch,
                                             years_per_chunk=args.years_per_chunk, window=window,
                                             max_units=args.max_units)
        finally:
            await engine.dispose()
        return report, 0
    require_open(window, today)
    with archive_client() as client:
        result = await run_window(ingest_engine, client, window=window, today=today, max_units=args.max_units,
                                  batch=args.batch, years_per_chunk=args.years_per_chunk,
                                  incident_start=incident_start)
    return result, exit_status(result)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    # topup is run under its yearly name (owner ruling 2026-12-22): it buys only what is missing, so a rerun
    # buys nothing; only topup takes --dry-run.
    parser.add_argument("command", choices=["register", "plan", "run", "topup"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--window-start")
    parser.add_argument("--initial-window", action="store_true")
    parser.add_argument("--max-units", type=int, default=0)
    parser.add_argument("--batch", type=int, default=50)
    parser.add_argument("--years-per-chunk", type=int, default=5)
    parser.add_argument("--incident-start", default=era5_fill.INCIDENT_START_DEFAULT.isoformat())
    return parser


if __name__ == "__main__":
    output, status = asyncio.run(_main(build_parser().parse_args()))
    print(json.dumps(output, sort_keys=True, default=str))
    sys.exit(status)
