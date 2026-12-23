"""Monthly climate normals and day-of-year climatology per 0.1° bucket (amendment §3.1, D6/D7)
from the trailing 10 complete ERA5 years, recomputed in every January Professional window. The
period moves with the run date; a year is complete once ERA5's ~5-day lag past 31 December has
passed. Every value is on the series' local calendar days (the request's or the stored series'
IANA zone), the same days cell_daily_conditions holds.

Missing is never 0. Monthly: a year's value for one variable needs >= 90% of that month's days
observed for it; a few missing days scale a total to the full month (sum x days / observed),
more drop that year for that variable; a normal needs >= 8 usable years per variable, else it
is NULL. Temperatures and freeze-thaw count only days with both tmax and tmin. Day of year: each
row pools its calendar day +-7 days in every year; a year is usable for a variable when >= 90%
of its in-period window days are observed, and a statistic needs >= 8 usable years, else NULL.

OQ6 and the weather archive (owner ruling 2026-12-22): every year a bucket's normals use is kept in
internal.weather_archive (app.pipelines.weather_archive). A year the stored series holds whole as era5 rows
(stopgap and forecast rows never count) is copied there from cell_daily_conditions for free; only the years
neither holds are bought, one request per run of consecutive missing years, and written to the archive, never
as conditions rows. The normals are then computed from the archive alone, so a January top-up buys at most the
one year that entered the window. A normal whose years were all stored as conditions rows is
'derived_cell_daily_conditions'; one that needed any archived-only (bought) year is 'open_meteo_era5_seamless'.

The window length is YEARS, the one setting (owner-decided 2026-12-22: 10 years); min_years() follows it at 80%.
Changing it moves period_start_year, which makes every bucket due again.
"""

from __future__ import annotations

import calendar
import statistics
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.pipelines import weather_archive
from app.pipelines.cell_conditions import day_rows
from app.pipelines.era5_fill import MAX_QUARANTINE_SHARE
from app.pipelines.grid import bucket_center
from app.pipelines.ingest_log import RunStatus, finish_run, sha256_rows, start_run, write_quarantine
from app.pipelines.open_meteo import ARCHIVE_MODEL, DAILY_VARS, ArchiveClient, Location, LocationResponse, cost_units
from app.pipelines.pro_window import (
    Budget,
    Clock,
    PaidFetch,
    ProWindow,
    paid_fetch,
    record_spend,
    units_spent,
    window_closed,
    window_lock,
)
from app.pipelines.validate import ValidationReport, batch_gate

NORMALS_VERSION = "n-v2"
CLIMATOLOGY_VERSION = "c-v1"
SOURCE = "era5_normals"
BOUGHT_SOURCE = "open_meteo_era5_seamless"
DERIVED_SOURCE = "derived_cell_daily_conditions"
YEARS = 10
MIN_DAY_SHARE = 0.9
ERA5_LAG_DAYS = 5
DOY_HALF_WINDOW = 7

_VALUE_FIELDS = ("tmax_mean", "tmin_mean", "precip_mm", "snowfall_cm", "freeze_thaw_days")


@dataclass(frozen=True)
class MonthNormal:
    month: int
    tmax_mean: float | None
    tmin_mean: float | None
    precip_mm: float | None
    snowfall_cm: float | None
    freeze_thaw_days: float | None
    n_years: int


def min_years() -> int:
    # Integer ceil of 80%: 8 of 10 years, as before the window length became a setting.
    return -(-YEARS * 4 // 5)


def window(today: date) -> tuple[int, int]:
    last_complete = today.year - 1 if today - timedelta(days=ERA5_LAG_DAYS) >= date(today.year, 1, 1) else today.year - 2
    return last_complete - YEARS + 1, last_complete


def calendar_doy(day: date) -> int:
    """Day of year on a leap-year calendar: 1 March is 61 in every year, so a cell_climatology
    row is always the same calendar date and doy 60 (29 February) pools leap years' own day.
    Phase 3 must look rows up with this function, not timetuple().tm_yday."""
    return date(2000, day.month, day.day).timetuple().tm_yday


Dense = tuple[list[date], dict[str, list[float | None]]]


def _dense(response: LocationResponse) -> Dense:
    """Every day from the first to the last returned, None where the response skipped a day:
    an absent day must count against the 90% rule, not shrink what is expected."""
    d = response.daily
    if not d.time:
        return [], {var: [] for var in DAILY_VARS}
    first = d.time[0]
    days = [first + timedelta(i) for i in range((d.time[-1] - first).days + 1)]
    values: dict[str, list[float | None]] = {var: [None] * len(days) for var in DAILY_VARS}
    for i, day in enumerate(d.time):
        for var in DAILY_VARS:
            values[var][(day - first).days] = getattr(d, var)[i]
    return days, values


def _scaled_total(values: list[float | None], days_in_month: int) -> float | None:
    present = [v for v in values if v is not None]
    if len(present) < MIN_DAY_SHARE * days_in_month:
        return None
    return sum(present) * days_in_month / len(present)


def _normal(per_year: list[float]) -> float | None:
    return statistics.fmean(per_year) if len(per_year) >= min_years() else None


def monthly_normals(response: LocationResponse) -> list[MonthNormal]:
    days, v = _dense(response)
    per: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, day in enumerate(days):
        per[(day.year, day.month)].append(i)
    tmax_v, tmin_v = v["temperature_2m_max"], v["temperature_2m_min"]
    out: list[MonthNormal] = []
    for month in range(1, 13):
        tmax_y: list[float] = []
        tmin_y: list[float] = []
        ft_y: list[float] = []
        precip_y: list[float] = []
        snow_y: list[float] = []
        for (year, m), idx in sorted(per.items()):
            if m != month:
                continue
            days_in_month = calendar.monthrange(year, month)[1]
            # A month cut by the period's edge is not a usable year.
            if len(idx) != days_in_month:
                continue
            pairs = [(a, b) for i in idx if (a := tmax_v[i]) is not None and (b := tmin_v[i]) is not None]
            if len(pairs) >= MIN_DAY_SHARE * days_in_month:
                tmax_y.append(statistics.fmean(a for a, _ in pairs))
                tmin_y.append(statistics.fmean(b for _, b in pairs))
                ft_y.append(sum(1 for a, b in pairs if a > 0 and b < 0) * days_in_month / len(pairs))
            if (p := _scaled_total([v["precipitation_sum"][i] for i in idx], days_in_month)) is not None:
                precip_y.append(p)
            if (s := _scaled_total([v["snowfall_sum"][i] for i in idx], days_in_month)) is not None:
                snow_y.append(s)
        out.append(MonthNormal(month, _normal(tmax_y), _normal(tmin_y), _normal(precip_y), _normal(snow_y),
                               _normal(ft_y), len(tmax_y)))
    return out


def bucket_status(normals: Sequence[MonthNormal]) -> str:
    complete = all(None not in tuple(getattr(n, f) for f in _VALUE_FIELDS) for n in normals)
    return "complete" if complete and len(normals) == 12 else "insufficient"


_CLIM_SPEC: tuple[tuple[str, str | None, tuple[str, ...]], ...] = (
    ("tmax", "temperature_2m_max", ("mean", "p10", "p90")),
    ("tmin", "temperature_2m_min", ("mean", "p10", "p90")),
    ("precip", "precipitation_sum", ("mean", "p90")),
    ("snowfall", "snowfall_sum", ("mean",)),
    ("gust", "wind_gusts_10m_max", ("p90",)),
    ("freeze_thaw", None, ("freq",)),
)


def _stat(sample: NDArray[np.float64], kind: str) -> float:
    if kind in ("mean", "freq"):
        return float(sample.mean())
    # numpy's default linear interpolation (Hyndman-Fan type 7).
    return float(np.percentile(sample, 10 if kind == "p10" else 90))


def _empty_clim_row(doy: int) -> dict[str, float | int | None]:
    row: dict[str, float | int | None] = {"doy": doy, "lightning_day_freq": None, "n_years": 0}
    for key, _, kinds in _CLIM_SPEC:
        row.update({f"{key}_{kind}": None for kind in kinds})
    return row


def doy_climatology(response: LocationResponse) -> list[dict[str, float | int | None]]:
    """Per calendar day (calendar_doy), pool that day +-7 days in every year (~150 samples for 10
    years) so the 10th/90th percentiles are stable. Missing days are NaN and excluded, never 0.
    Rows near the new year pool across it; an edge year contributes the window days inside the
    period. Statistics: arithmetic mean; p10/p90 by linear interpolation; freeze_thaw_freq is the
    share of pooled days with tmax > 0 and tmin < 0. n_years counts tmax's usable years."""
    days, v = _dense(response)
    if not days:
        return [_empty_clim_row(doy) for doy in range(1, 367)]
    first_year = days[0].year
    span = days[-1].year - first_year + 1
    cdoy = np.array([calendar_doy(t) for t in days])
    years = np.array([t.year for t in days])
    series = {key: np.array([np.nan if x is None else x for x in v[var]], dtype=np.float64)
              for key, var, _ in _CLIM_SPEC if var is not None}
    tmax, tmin = series["tmax"], series["tmin"]
    series["freeze_thaw"] = np.where(np.isnan(tmax) | np.isnan(tmin), np.nan,
                                     ((tmax > 0) & (tmin < 0)).astype(np.float64))
    rows: list[dict[str, float | int | None]] = []
    for doy in range(1, 367):
        delta = cdoy - doy
        in_window = np.abs((delta + 183) % 366 - 183) <= DOY_HALF_WINDOW
        # 28 December in a 3 January window belongs to the next year's instance of that window.
        slot = years + np.where(delta > 183, 1, np.where(delta < -183, -1, 0)) - first_year
        selected = in_window & (slot >= 0) & (slot < span)
        safe_slot = np.clip(slot, 0, span - 1)
        expected = np.bincount(slot[selected], minlength=span)
        row = _empty_clim_row(doy)
        for key, _, kinds in _CLIM_SPEC:
            values = series[key]
            observed = selected & ~np.isnan(values)
            present = np.bincount(slot[observed], minlength=span)
            usable = (expected > 0) & (present >= MIN_DAY_SHARE * expected)
            if key == "tmax":
                row["n_years"] = int(usable.sum())
            if usable.sum() < min_years():
                continue
            sample = values[observed & usable[safe_slot]]
            for kind in kinds:
                row[f"{key}_{kind}"] = _stat(sample, kind)
        rows.append(row)
    return rows




@dataclass(frozen=True)
class BucketPlan:
    grid_bucket: int
    tz: str
    buy: tuple[tuple[int, int], ...]
    stored_only: bool


def plan_buckets(
    due: Sequence[tuple[int, str]], complete_years: dict[int, set[int]], archived: dict[int, set[int]],
    start_year: int, end_year: int,
) -> list[BucketPlan]:
    """Per bucket, the runs of consecutive years neither stored whole as era5 rows nor archived. Each run is
    bought exactly; a year held either way is never bought again."""
    plans: list[BucketPlan] = []
    for b, tz in due:
        stored = complete_years.get(b, set())
        held = stored | archived.get(b, set())
        missing = [y for y in range(start_year, end_year + 1) if y not in held]
        plans.append(BucketPlan(b, tz, weather_archive.year_ranges(missing),
                                all(y in stored for y in range(start_year, end_year + 1))))
    return plans


def purchase_units(plans: Sequence[BucketPlan]) -> int:
    # cost_units is linear in locations, so batching does not change the total.
    return sum(cost_units(1, len(DAILY_VARS), (date(y1, 12, 31) - date(y0, 1, 1)).days + 1)
               for p in plans for y0, y1 in p.buy)


async def stored_complete_years(
    conn: AsyncConnection, due: Sequence[tuple[int, str]], start_year: int, end_year: int
) -> dict[int, set[int]]:
    if not due:
        return {}
    rows = (await conn.execute(text(
        "SELECT c.grid_bucket, extract(year FROM c.date)::int AS y, count(*) FROM cell_daily_conditions c "
        "JOIN unnest(CAST(:bs AS int[]), CAST(:tzs AS text[])) AS d(b, tz) ON c.grid_bucket = d.b AND c.tz = d.tz "
        "WHERE c.record_kind = 'era5' AND c.date BETWEEN :s AND :e GROUP BY c.grid_bucket, c.tz, 2"
    ), {"bs": [b for b, _ in due], "tzs": [tz for _, tz in due],
        "s": date(start_year, 1, 1), "e": date(end_year, 12, 31)})).all()
    out: dict[int, set[int]] = defaultdict(set)
    for b, y, n in rows:
        if n == weather_archive.days_in_year(int(y)):
            out[int(b)].add(int(y))
    return out


DayValues = weather_archive.DayValues


def _series(b: int, tz: str, start: date, end: date, by_day: dict[date, DayValues], elevation: float | None) -> LocationResponse:
    days = [start + timedelta(i) for i in range((end - start).days + 1)]
    daily: dict[str, object] = {"time": days}
    for k, var in enumerate(DAILY_VARS):
        daily[var] = [by_day[d][k] if d in by_day else None for d in days]
    lat, lon = bucket_center(b)
    return LocationResponse.model_validate({"latitude": lat, "longitude": lon, "elevation": elevation,
                                            "timezone": tz, "daily": daily})


CLIM_UPSERT = text(
    "INSERT INTO cell_climatology (grid_bucket, doy, tmax_mean, tmax_p10, tmax_p90, tmin_mean, tmin_p10, tmin_p90, "
    "precip_mean, precip_p90, snowfall_mean, gust_p90, freeze_thaw_freq, n_years, period_start_year, period_end_year, "
    "climatology_version, run_id) VALUES (:b, :doy, :tmax_mean, :tmax_p10, :tmax_p90, :tmin_mean, :tmin_p10, :tmin_p90, "
    ":precip_mean, :precip_p90, :snowfall_mean, :gust_p90, :freeze_thaw_freq, :n_years, :ps, :pe, :cv, :run) "
    "ON CONFLICT (grid_bucket, doy) DO UPDATE SET tmax_mean = EXCLUDED.tmax_mean, tmax_p10 = EXCLUDED.tmax_p10, "
    "tmax_p90 = EXCLUDED.tmax_p90, tmin_mean = EXCLUDED.tmin_mean, tmin_p10 = EXCLUDED.tmin_p10, tmin_p90 = EXCLUDED.tmin_p90, "
    "precip_mean = EXCLUDED.precip_mean, precip_p90 = EXCLUDED.precip_p90, snowfall_mean = EXCLUDED.snowfall_mean, "
    "gust_p90 = EXCLUDED.gust_p90, freeze_thaw_freq = EXCLUDED.freeze_thaw_freq, n_years = EXCLUDED.n_years, "
    "period_start_year = EXCLUDED.period_start_year, period_end_year = EXCLUDED.period_end_year, "
    "climatology_version = EXCLUDED.climatology_version, run_id = EXCLUDED.run_id"
)
# lightning_day_freq is deliberately absent from the upsert: plan 7 owns that column.

# ref_elevation_m is Open-Meteo's DEM height at the bucket centre, the height its series is downscaled to; it
# comes from the newest bought archive year, and a bucket with none keeps the last one known.
UPSERT = text(
    "INSERT INTO cell_climate_normals (grid_bucket, month, tmax_mean, tmin_mean, precip_mm, snowfall_cm, "
    "freeze_thaw_days, n_years, period_start_year, period_end_year, ref_elevation_m, source, normals_version, run_id) "
    "VALUES (:b, :month, :tmax_mean, :tmin_mean, :precip_mm, :snowfall_cm, :freeze_thaw_days, :n_years, :ps, :pe, "
    ":elev, :source, :v, :run) ON CONFLICT (grid_bucket, month) DO UPDATE SET "
    "tmax_mean = EXCLUDED.tmax_mean, tmin_mean = EXCLUDED.tmin_mean, precip_mm = EXCLUDED.precip_mm, "
    "snowfall_cm = EXCLUDED.snowfall_cm, freeze_thaw_days = EXCLUDED.freeze_thaw_days, n_years = EXCLUDED.n_years, "
    "period_start_year = EXCLUDED.period_start_year, period_end_year = EXCLUDED.period_end_year, "
    "ref_elevation_m = COALESCE(EXCLUDED.ref_elevation_m, cell_climate_normals.ref_elevation_m), "
    "source = EXCLUDED.source, normals_version = EXCLUDED.normals_version, run_id = EXCLUDED.run_id"
)

STATUS_UPSERT = text(
    "INSERT INTO cell_normals_status (grid_bucket, status, computed_at, n_years, run_id) "
    "VALUES (:b, :status, now(), :n, :run) ON CONFLICT (grid_bucket) DO UPDATE SET status = EXCLUDED.status, "
    "computed_at = EXCLUDED.computed_at, n_years = EXCLUDED.n_years, run_id = EXCLUDED.run_id"
)


async def normals_due(conn: AsyncConnection, *, today: date) -> list[tuple[int, str]]:
    """Buckets that are pending, or whose normals or climatology predate this period (either end: a new
    YEARS moves the start) or their version (either version bump alone recomputes both). A bucket on a
    timezone line takes its alphabetically first zone (owner rule 5): a stable choice that never flips
    between runs as first_era5_date moves; month-scale values barely move with a one-hour day boundary."""
    start_year, end_year = window(today)
    rows = (await conn.execute(text(
        "SELECT st.grid_bucket, min(s.tz) "
        "FROM cell_normals_status st JOIN grid_bucket_series s ON s.grid_bucket = st.grid_bucket "
        "WHERE st.status = 'pending' OR NOT EXISTS (SELECT 1 FROM cell_climate_normals n "
        "WHERE n.grid_bucket = st.grid_bucket AND n.period_start_year = :ps AND n.period_end_year = :pe "
        "AND n.normals_version = :v) "
        "OR NOT EXISTS (SELECT 1 FROM cell_climatology c WHERE c.grid_bucket = st.grid_bucket "
        "AND c.period_start_year = :ps AND c.period_end_year = :pe AND c.climatology_version = :cv) "
        "GROUP BY st.grid_bucket ORDER BY st.grid_bucket"
    ), {"ps": start_year, "pe": end_year, "v": NORMALS_VERSION, "cv": CLIMATOLOGY_VERSION})).all()
    return [(int(b), str(tz)) for b, tz in rows]


async def _archive_batch(
    engine: AsyncEngine,
    group: Sequence[BucketPlan],
    *,
    run_id: uuid.UUID,
    fetched: PaidFetch,
    years: tuple[int, int],
    today: date,
) -> RunStatus:
    """Validate one paid response and archive its years, its quarantine rows and its final log status in
    one transaction. A failed or rejected batch archives nothing, so its years stay missing."""
    start, end = date(years[0], 1, 1), date(years[1], 12, 31)
    report = ValidationReport(SOURCE)
    problems: list[str] = []
    failed = False
    bought: dict[int, tuple[dict[date, DayValues], float | None]] = {}
    if fetched.problem is not None:
        failed, problems = True, [fetched.problem]
    else:
        want = (end - start).days + 1
        for plan, response in zip(group, fetched.responses):
            if len(response.daily.time) != want:
                failed = True
                problems.append(f"bucket {plan.grid_bucket}: response does not cover every day of {start}..{end}")
                continue
            location = ValidationReport(SOURCE)
            rows = day_rows(plan.grid_bucket, plan.tz, response, today=today, origin="archive",
                            model=ARCHIVE_MODEL, source="open_meteo_archive", report=location)
            if location.quarantined.get("timezone_mismatch"):
                failed = True
                problems.append(f"bucket {plan.grid_bucket}: response timezone differs from the series timezone")
            else:
                problems.extend(f"bucket {plan.grid_bucket}: {p}" for p in batch_gate(
                    location, previous_rows_in=None, count_tolerance=0.0, max_quarantine_share=MAX_QUARANTINE_SHARE))
            report.rows_in += location.rows_in
            report.accepted += location.accepted
            report.quarantined.update(location.quarantined)
            report.issues.extend(location.issues)
            bought[plan.grid_bucket] = ({r.date: (r.tmax, r.tmin, r.precip_mm, r.snowfall_cm, r.wind_max_ms,
                                                  r.gust_max_ms) for r in rows}, response.elevation)
    status: RunStatus = "failed" if failed else "rejected" if problems else "ok"
    async with engine.begin() as conn:
        n = 0
        if status == "ok":
            for plan in group:
                days, elevation = bought[plan.grid_bucket]
                n += await weather_archive.write_bought(conn, (plan.grid_bucket, plan.tz), days,
                                                        range(years[0], years[1] + 1), elevation, run_id)
        await write_quarantine(conn, run_id, report)
        await finish_run(conn, run_id, status=status, report=report, rows_upserted=n,
                         problems=problems or None, cost_units=fetched.billed)
    return status


async def _compute_batch(engine: AsyncEngine, plans: Sequence[BucketPlan], *, period: tuple[int, int]) -> RunStatus:
    """Copy the stored years into the archive, then compute and write the normals from the archive alone,
    in one free, logged transaction. Every plan here has every period year stored or archived."""
    start_year, end_year = period
    p_start, p_end = date(start_year, 1, 1), date(end_year, 12, 31)
    report = ValidationReport(SOURCE)
    keys = [(p.grid_bucket, p.tz) for p in plans]
    async with engine.begin() as conn:
        run_id = await start_run(conn, source=SOURCE, window_start=p_start, window_end=p_end,
                                 content_sha256=sha256_rows([*keys, ("v", NORMALS_VERSION, start_year, end_year)]))
        await weather_archive.derive_from_conditions(conn, keys, start_year, end_year, run_id)
        normal_rows: list[dict[str, object]] = []
        clim_rows: list[dict[str, object]] = []
        statuses: list[dict[str, object]] = []
        for plan in plans:
            by_day, elevation = await weather_archive.load(conn, (plan.grid_bucket, plan.tz), start_year, end_year)
            series = _series(plan.grid_bucket, plan.tz, p_start, p_end, by_day, elevation)
            normals = monthly_normals(series)
            source = DERIVED_SOURCE if plan.stored_only else BOUGHT_SOURCE
            for m in normals:
                missing = [f for f in _VALUE_FIELDS if getattr(m, f) is None]
                if missing:
                    report.quarantine(f"{plan.grid_bucket}:{m.month}", "too_few_years", missing=missing,
                                      n_years=m.n_years)
                else:
                    report.accept()
                normal_rows.append({"b": plan.grid_bucket, "month": m.month, "tmax_mean": m.tmax_mean,
                                    "tmin_mean": m.tmin_mean, "precip_mm": m.precip_mm,
                                    "snowfall_cm": m.snowfall_cm, "freeze_thaw_days": m.freeze_thaw_days,
                                    "n_years": m.n_years, "ps": start_year, "pe": end_year, "elev": elevation,
                                    "source": source, "v": NORMALS_VERSION, "run": run_id})
            clim_rows += [{k: c[k] for k in c if k != "lightning_day_freq"}
                          | {"b": plan.grid_bucket, "ps": start_year, "pe": end_year, "cv": CLIMATOLOGY_VERSION,
                             "run": run_id} for c in doy_climatology(series)]
            statuses.append({"b": plan.grid_bucket, "status": bucket_status(normals),
                             "n": min(m.n_years for m in normals), "run": run_id})
        await conn.execute(UPSERT, normal_rows)
        await conn.execute(CLIM_UPSERT, clim_rows)
        await conn.execute(STATUS_UPSERT, statuses)
        await write_quarantine(conn, run_id, report)
        await finish_run(conn, run_id, status="ok", report=report, rows_upserted=len(normal_rows), cost_units=0)
    return "ok"


async def run(
    engine_factory: Callable[[], AsyncEngine],
    client: ArchiveClient,
    due: Sequence[tuple[int, str]],
    *,
    today: date,
    batch: int,
    budget: Budget,
    pro_window: ProWindow,
    clock: Clock | None = None,
    breaker: int | None = None,
) -> dict[str, object]:
    """Under the window lock: buy the missing year runs into the archive, batch by batch in order until the
    cap would be passed, then compute every due bucket whose period is now whole (stored or archived) for
    free. Each paid request's units are recorded before it is sent and re-read from the log before every
    batch, exactly as era5_fill does; batches run one after another, never gathered. A failed or rejected
    batch archives nothing, so its buckets stay due for the next run. `breaker` stops the buying after that
    many consecutive failed or rejected paid batches, as in era5_fill; buckets already whole are still
    computed."""
    if batch < 1:
        raise ValueError(f"batch must be at least 1, got {batch}")
    buckets = [b for b, _ in due]
    if len(buckets) != len(set(buckets)):
        raise ValueError("due repeats a bucket; normals take exactly one series per bucket")
    period = window(today)
    engine = engine_factory()
    derived = bought = failed = rejected = batches = consecutive = years_bought = 0
    billed_total = 0.0
    stopped = tripped = closed = key_refused = False
    try:
        async with window_lock(engine):
            async with engine.connect() as conn:
                budget.spent = max(budget.spent, await units_spent(conn, pro_window))
                complete = await stored_complete_years(conn, due, *period)
                archived = await weather_archive.archived_years(conn, due, *period)
            plans = plan_buckets(due, complete, archived, *period)
            unbought: dict[int, set[tuple[int, int]]] = {p.grid_bucket: set(p.buy) for p in plans}
            paid: dict[tuple[str, tuple[int, int]], list[BucketPlan]] = defaultdict(list)
            for p in plans:
                for run_years in p.buy:
                    paid[(p.tz, run_years)].append(p)
            for (tz, (y0, y1)), members in sorted(paid.items()):
                members.sort(key=lambda p: p.grid_bucket)
                for i in range(0, len(members), batch):
                    group = members[i : i + batch]
                    # As in era5_fill: a silently dropped lock session lets another job in.
                    async with engine.connect() as conn:
                        budget.spent = max(budget.spent, await units_spent(conn, pro_window))
                    start, end = date(y0, 1, 1), date(y1, 12, 31)
                    units = cost_units(len(group), len(DAILY_VARS), (end - start).days + 1)
                    if not budget.fits(units):
                        stopped = True
                        break
                    at = clock() if clock else None
                    if window_closed(pro_window, at):
                        closed = True
                        break
                    batches += 1
                    # Deliberately committed before the request, apart from finish_run (D5).
                    async with engine.begin() as conn:
                        run_id = await start_run(
                            conn, source=SOURCE, window_start=date(period[0], 1, 1), window_end=date(period[1], 12, 31),
                            content_sha256=sha256_rows([(tz, y0, y1)] + [(p.grid_bucket,) for p in group]
                                                       + [("v", NORMALS_VERSION)]))
                        await record_spend(conn, run_id, units, at=at)
                    budget.spend(units)
                    fetched = await paid_fetch(engine, client, [Location(p.grid_bucket, *bucket_center(p.grid_bucket), tz)
                                                                for p in group],
                                               start, end, run_id=run_id, units=units, budget=budget, at=at)
                    billed_total += fetched.billed
                    status = await _archive_batch(engine, group, run_id=run_id, fetched=fetched, years=(y0, y1),
                                                  today=today)
                    if status == "ok":
                        consecutive = 0
                        years_bought += len(group) * (y1 - y0 + 1)
                        for p in group:
                            unbought[p.grid_bucket].discard((y0, y1))
                    else:
                        consecutive += 1
                        if status == "failed":
                            failed += 1
                        else:
                            rejected += 1
                    if fetched.key_refused:
                        key_refused = True
                        break
                    if breaker is not None and consecutive >= breaker:
                        tripped = True
                        break
                    if fetched.budget_exhausted:
                        stopped = True
                        break
                if stopped or tripped or closed or key_refused:
                    break
            ready = [p for p in plans if not unbought[p.grid_bucket]]
            for i in range(0, len(ready), batch):
                group = ready[i : i + batch]
                batches += 1
                await _compute_batch(engine, group, period=period)
                derived += sum(1 for p in group if not p.buy)
                bought += sum(1 for p in group if p.buy)
    finally:
        await engine.dispose()
    return {"period": list(period), "due": len(due), "batches": batches, "derived_buckets": derived,
            "bought_buckets": bought, "done": derived + bought, "years_bought": years_bought, "failed": failed,
            "rejected": rejected, "units_billed": billed_total, "stopped_for_budget": stopped,
            "stopped_after_failures": tripped, "stopped_window_closed": closed,
            "stopped_key_refused": key_refused}
