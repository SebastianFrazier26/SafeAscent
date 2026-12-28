"""The weather archive (owner ruling 2026-12-22): bought and stored years are kept, normals are recomputed from
them, and a yearly top-up buys only the years missing from the window."""

import asyncio
from datetime import date, timedelta

import httpx
import numpy as np
import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.pipelines import era5_window, normals, weather_archive
from app.pipelines.grid import grid_bucket
from app.pipelines.era5_fill import INCIDENT_START_DEFAULT, SeriesCoverage
from sqlalchemy import text
from app.pipelines.normals import BucketPlan, doy_climatology, monthly_normals, normals_due, plan_buckets, run
from app.pipelines.open_meteo import DAILY_VARS, ArchiveClient, LocationResponse
from app.pipelines.pro_window import Budget, ProWindow, units_spent
from tests.pgtest import migrated_db, requires_pg, run_sql, sa_url
from tests.test_normals import B1, B2, TZ, WIN, _fetch, _no_requests, _registered


def test_year_ranges_are_maximal_runs_of_consecutive_years():
    assert weather_archive.year_ranges([]) == ()
    assert weather_archive.year_ranges(range(2016, 2023)) == ((2016, 2022),)
    assert weather_archive.year_ranges([2026, 2017, 2018]) == ((2017, 2018), (2026, 2026))


def test_year_arrays_index_by_day_of_year_with_none_for_absent_days():
    by_day = {date(2024, 1, 1): (1.0, 2.0, 3.0, 4.0, 5.0, 6.0), date(2024, 12, 31): (7.0, None, 0.0, 0.0, 0.0, 0.0)}
    arrays = weather_archive.year_arrays(by_day, 2024)
    assert {len(a) for a in arrays.values()} == {366}
    assert arrays["tmax"][0] == 1.0 and arrays["gust_max_ms"][0] == 6.0
    assert arrays["tmax"][365] == 7.0 and arrays["tmin"][365] is None and arrays["tmax"][1] is None
    assert len(weather_archive.year_arrays({}, 2025)["tmax"]) == 365


def test_plan_buys_only_years_neither_stored_nor_archived():
    due = [(1, "A"), (2, "A"), (3, "A"), (4, "A")]
    stored = {1: set(range(2016, 2026)), 2: set(range(2023, 2026)), 3: {2025}}
    archived = {2: set(range(2016, 2023)), 3: set(range(2016, 2025)), 4: {2016, 2019}}
    assert plan_buckets(due, stored, archived, 2016, 2025) == [
        BucketPlan(1, "A", (), True),
        BucketPlan(2, "A", (), False),
        BucketPlan(3, "A", (), False),
        BucketPlan(4, "A", ((2017, 2018), (2020, 2025)), False),
    ]


def test_purchase_units_are_per_run_of_years():
    plans = [BucketPlan(1, "A", ((2016, 2022),), False), BucketPlan(2, "A", ((2026, 2026),), False),
             BucketPlan(3, "A", (), True)]
    # 2016-2022: 2557 days -> 183; 2026: 365 days -> 27.
    assert normals.purchase_units(plans) == 183 + 27


def test_the_window_length_is_one_setting(monkeypatch):
    assert (normals.YEARS, normals.min_years()) == (10, 8)
    monkeypatch.setattr(normals, "YEARS", 30)
    assert normals.window(date(2027, 1, 20)) == (1997, 2026)
    assert normals.min_years() == 24
    plans = plan_buckets([(1, "A")], {1: set(range(2024, 2027))}, {1: set(range(1997, 2017))}, 1997, 2026)
    assert plans == [BucketPlan(1, "A", ((2017, 2023),), False)]


def test_projected_years_follow_the_span_the_fill_will_reach():
    today = date(2027, 1, 20)  # lag edge 2027-01-15; route history from 2024-01-01
    cov = [SeriesCoverage(1, "A", None, None, False), SeriesCoverage(2, "A", date(2021, 3, 1), date(2026, 9, 1), False),
           SeriesCoverage(3, "A", None, None, True)]
    got = era5_window.projected_complete_years(cov, today=today, incident_start=INCIDENT_START_DEFAULT,
                                               start_year=2017, end_year=2026)
    assert got == {(1, "A"): {2024, 2025, 2026}, (2, "A"): set(range(2022, 2027)), (3, "A"): set(range(2017, 2027))}


def _value(d: date) -> float:
    # Multiples of 1/4 are exact in REAL, so a round trip through the archive cannot move them.
    return float((d.toordinal() * 7) % 61) * 0.25 - 5.0


def _response_for(start: date, end: date, zone: str, lat: str, lon: str) -> dict[str, object]:
    days = [start + timedelta(i) for i in range((end - start).days + 1)]
    daily: dict[str, object] = {"time": [d.isoformat() for d in days]}
    for var in DAILY_VARS:
        daily[var] = [1.0] * len(days)
    daily["temperature_2m_max"] = [_value(d) for d in days]
    daily["temperature_2m_min"] = [_value(d) - 8.0 for d in days]
    daily["precipitation_sum"] = [float(d.day % 4) * 0.5 for d in days]
    daily["wind_gusts_10m_max"] = [float(d.month) + 0.5 for d in days]
    return {"latitude": float(lat), "longitude": float(lon), "elevation": 2400.0, "timezone": zone, "daily": daily}


def _varied(requests: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        p = request.url.params
        start, end = date.fromisoformat(p["start_date"]), date.fromisoformat(p["end_date"])
        return httpx.Response(200, json=[_response_for(start, end, p["timezone"], lat, lon)
                                         for lat, lon in zip(p["latitude"].split(","), p["longitude"].split(","))])

    return handler


def _stored_varied(b: int, start: str, end: str) -> str:
    """Stored era5 rows with the same values _varied would sell, so a stored year and a bought year agree."""
    return (
        "INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, tmin, precip_mm, snowfall_cm, wind_max_ms, "
        f"gust_max_ms, record_kind, is_forecast, source) SELECT {b}, '{TZ}', d::date, "
        "((((d::date - '0001-01-01'::date + 1) * 7) % 61) * 0.25 - 5.0), "
        "((((d::date - '0001-01-01'::date + 1) * 7) % 61) * 0.25 - 13.0), "
        "(extract(day FROM d)::int % 4) * 0.5, 1, 1, extract(month FROM d)::int + 0.5, 'era5', false, "
        f"'open_meteo_archive' FROM generate_series('{start}'::date, '{end}'::date, '1 day') d;"
    )


async def _run_at(url: str, handler, today: date, *, max_units: float = 100_000, batch: int = 50):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            due = await normals_due(conn, today=today)
    finally:
        await engine.dispose()
    client = ArchiveClient(None, transport=httpx.MockTransport(handler))
    return await run(lambda: create_async_engine(url), client, due, today=today, batch=batch,
                     budget=Budget(max_units=max_units, spent=0), pro_window=WIN)


async def _dry_run(url: str, today: date) -> dict[str, object]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await era5_window.topup_dry_run(conn, today=today, incident_start=INCIDENT_START_DEFAULT,
                                                   batch=50, years_per_chunk=5, window=WIN, max_units=10_000)
    finally:
        await engine.dispose()


async def _spent(url: str) -> float:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await units_spent(conn, WIN)
    finally:
        await engine.dispose()


TODAY = date(2026, 9, 28)
NEXT_JANUARY = date(2027, 1, 20)
ARCHIVE_SQL = "SELECT year, origin, cardinality(tmax), ref_elevation_m FROM internal.weather_archive ORDER BY year"
CLIM_SQL = ("SELECT doy, tmax_mean, tmax_p10, tmax_p90, tmin_mean, tmin_p10, tmin_p90, precip_mean, precip_p90, "
            "snowfall_mean, gust_p90, freeze_thaw_freq, n_years FROM cell_climatology ORDER BY doy")
NORMALS_SQL = ("SELECT month, tmax_mean, tmin_mean, precip_mm, snowfall_cm, freeze_thaw_days, n_years "
               "FROM cell_climate_normals ORDER BY month")


def _expected(start: date, end: date) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    """What the pre-archive code computes from the same days held in memory, stored as REAL."""
    response = LocationResponse.model_validate(_response_for(start, end, TZ, "40.0", "-105.3"))

    def real(x: object) -> object:
        return None if x is None else float(np.float32(x)) if isinstance(x, float) else x

    clim = [tuple(real(r[k]) for k in ("doy", "tmax_mean", "tmax_p10", "tmax_p90", "tmin_mean", "tmin_p10",
                                        "tmin_p90", "precip_mean", "precip_p90", "snowfall_mean", "gust_p90",
                                        "freeze_thaw_freq", "n_years")) for r in doy_climatology(response)]
    months = [tuple(real(x) for x in (m.month, m.tmax_mean, m.tmin_mean, m.precip_mm, m.snowfall_cm,
                                      m.freeze_thaw_days, m.n_years)) for m in monthly_normals(response)]
    return clim, months


@requires_pg
def test_bought_and_stored_years_are_archived_and_normals_equal_the_in_memory_computation():
    # Three stored years (a route series' history), seven bought: the first full run.
    seed = _registered(B1) + _stored_varied(B1, "2023-01-01", "2026-09-23")
    requests: list[httpx.Request] = []

    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        result = asyncio.run(_run_at(url, _varied(requests), TODAY))
        archive = asyncio.run(_fetch(url, ARCHIVE_SQL))
        clim = asyncio.run(_fetch(url, CLIM_SQL))
        months = asyncio.run(_fetch(url, NORMALS_SQL))
        source = asyncio.run(_fetch(url, "SELECT DISTINCT source, ref_elevation_m FROM cell_climate_normals"))
        conditions = asyncio.run(_fetch(url, "SELECT count(*) FROM cell_daily_conditions"))
    assert [(r.url.params["start_date"], r.url.params["end_date"]) for r in requests] == [("2016-01-01", "2022-12-31")]
    assert result["years_bought"] == 7 and result["units_billed"] == 183
    assert archive == ([(y, "bought", 366 if y % 4 == 0 else 365, 2400.0) for y in range(2016, 2023)]
                       + [(y, "derived", 366 if y % 4 == 0 else 365, None) for y in range(2023, 2026)])
    expected_clim, expected_months = _expected(date(2016, 1, 1), date(2025, 12, 31))
    assert clim == expected_clim
    assert months == expected_months
    assert source == [("open_meteo_era5_seamless", 2400.0)]
    # Bought years never become conditions rows.
    assert conditions == [(1362,)]


@requires_pg
def test_a_recompute_reads_the_archive_and_buys_nothing():
    seed = _registered(B1) + _stored_varied(B1, "2023-01-01", "2026-09-23")
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        asyncio.run(_run_at(url, _varied([]), TODAY))
        before = asyncio.run(_fetch(url, CLIM_SQL)), asyncio.run(_fetch(url, NORMALS_SQL))
        run_sql(name, "UPDATE cell_normals_status SET status = 'pending'")
        again = asyncio.run(_run_at(url, _no_requests, TODAY))
        after = asyncio.run(_fetch(url, CLIM_SQL)), asyncio.run(_fetch(url, NORMALS_SQL))
        rewritten = asyncio.run(_fetch(url, "SELECT count(DISTINCT run_id) FROM internal.weather_archive"))
    assert (again["done"], again["units_billed"], again["years_bought"]) == (1, 0, 0)
    assert after == before
    # Unchanged years are not rewritten: their run_id is still the first run's (one paid, one compute).
    assert rewritten == [(2,)]


@requires_pg
def test_the_yearly_top_up_buys_exactly_the_missing_year_and_is_idempotent():
    seed = _registered(B1) + _stored_varied(B1, "2023-01-01", "2026-09-23")
    requests: list[httpx.Request] = []
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        asyncio.run(_run_at(url, _varied([]), TODAY))
        # January: the window moves to 2017-2026. 2026 is stored only to 23 September (normals alone here, no
        # January fill), so 2026 alone is bought, 365 days -> 27 units.
        spent_before = asyncio.run(_spent(url))
        topup = asyncio.run(_run_at(url, _varied(requests), NEXT_JANUARY))
        spent_after = asyncio.run(_spent(url))
        again = asyncio.run(_run_at(url, _no_requests, NEXT_JANUARY))
        periods = asyncio.run(_fetch(url, "SELECT DISTINCT period_start_year, period_end_year FROM cell_climatology"))
        years = asyncio.run(_fetch(url, "SELECT year FROM internal.weather_archive ORDER BY year"))
    assert [(r.url.params["start_date"], r.url.params["end_date"]) for r in requests] == [("2026-01-01", "2026-12-31")]
    assert (topup["years_bought"], topup["units_billed"], topup["done"]) == (1, 27, 1)
    assert spent_after - spent_before == 27
    assert (again["due"], again["units_billed"]) == (0, 0)
    assert periods == [(2017, 2026)]
    # 2016 stays: the archive is never pruned.
    assert years == [(y,) for y in range(2016, 2027)]


@requires_pg
def test_a_year_the_stored_series_completes_is_copied_not_bought():
    seed = _registered(B1) + _stored_varied(B1, "2023-01-01", "2026-09-23")
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        asyncio.run(_run_at(url, _varied([]), TODAY))
        run_sql(name, "INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, record_kind, source) "
                      f"SELECT {B1}, '{TZ}', d::date, 1, 'era5', 'open_meteo_archive' "
                      "FROM generate_series('2026-09-24'::date, '2026-12-31'::date, '1 day') d")
        dry = asyncio.run(_dry_run(url, NEXT_JANUARY))
        topup = asyncio.run(_run_at(url, _no_requests, NEXT_JANUARY))
        y2026 = asyncio.run(_fetch(url, "SELECT origin, cardinality(tmax) FROM internal.weather_archive WHERE year = 2026"))
    assert (dry["normals_units"], topup["units_billed"], topup["done"]) == (0, 0, 1)
    assert y2026 == [("derived", 365)]


@requires_pg
def test_max_units_stops_the_top_up_before_it_buys_and_the_bucket_stays_due():
    seed = _registered(B1, B2) + _stored_varied(B1, "2016-01-01", "2025-12-31")
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        result = asyncio.run(_run_at(url, _no_requests, TODAY, max_units=260))
        archived = asyncio.run(_fetch(url, "SELECT grid_bucket, count(*) FROM internal.weather_archive GROUP BY 1"))
        status = dict(asyncio.run(_fetch(url, "SELECT grid_bucket, status FROM cell_normals_status")))
        spent = asyncio.run(_spent(url))
    # B2 needs 2016-2025 (261 units) and the cap is 260; B1 is wholly stored, so it is computed for free.
    assert (result["stopped_for_budget"], result["derived_buckets"], result["bought_buckets"]) == (True, 1, 0)
    assert archived == [(B1, 10)]
    assert status == {B1: "complete", B2: "pending"}
    assert spent == 0.0


@requires_pg
def test_a_longer_window_makes_every_bucket_due_and_buys_only_the_added_years(monkeypatch):
    seed = _registered(B1) + _stored_varied(B1, "2023-01-01", "2026-09-23")
    requests: list[httpx.Request] = []
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        asyncio.run(_run_at(url, _varied([]), TODAY))
        monkeypatch.setattr(normals, "YEARS", 12)
        result = asyncio.run(_run_at(url, _varied(requests), TODAY))
        periods = asyncio.run(_fetch(url, "SELECT DISTINCT period_start_year, n_years FROM cell_climatology "
                                          "WHERE doy = 100"))
    assert [(r.url.params["start_date"], r.url.params["end_date"]) for r in requests] == [("2014-01-01", "2015-12-31")]
    assert result["years_bought"] == 2
    assert periods == [(2014, 12)]


@requires_pg
def test_topup_dry_run_prices_the_january_window_exactly_and_buys_no_normals_year():
    from tests.test_era5_window import SEED, _clock, _Recorder

    first, first_day = ProWindow(date(2026, 12, 22), initial=True), date(2026, 12, 22)
    january, january_day = ProWindow(date(2027, 1, 10)), date(2027, 1, 15)
    common = dict(max_units=10_000, batch=50, years_per_chunk=5, incident_start=date(2025, 1, 1))

    async def dry(url: str) -> dict[str, object]:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return await era5_window.topup_dry_run(conn, today=january_day, incident_start=date(2025, 1, 1),
                                                       batch=50, years_per_chunk=5, window=january, max_units=10_000)
        finally:
            await engine.dispose()

    async def spent(url: str) -> float:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return await units_spent(conn, january)
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        url = sa_url(name)
        initial = asyncio.run(era5_window.run_window(lambda: create_async_engine(url), _Recorder().client(),
                                                     window=first, today=first_day, clock=_clock(first_day), **common))
        priced = asyncio.run(dry(url))
        before = asyncio.run(spent(url))
        rec = _Recorder()
        topup = asyncio.run(era5_window.run_window(lambda: create_async_engine(url), rec.client(), window=january,
                                                   today=january_day, clock=_clock(january_day), **common))
        after = asyncio.run(spent(url))
        years = asyncio.run(_fetch(url, "SELECT year, origin FROM internal.weather_archive ORDER BY year"))
        rerun = asyncio.run(dry(url))
    # The first window buys 2016-2022 for the normals (2023-2025 come from its fill).
    assert initial["normals"]["years_bought"] == 7  # type: ignore[index]
    # January: the fill completes 2026, so the normals buy nothing; the dry run's price is what was billed.
    assert topup["normals"]["years_bought"] == 0 and topup["normals"]["done"] == 1  # type: ignore[index]
    assert priced["normals_units"] == 0 and priced["normals_buckets_due"] == 1
    assert after - before == priced["total_units"] == priced["fill_units"] > 0
    assert years == [(y, "bought") for y in range(2016, 2023)] + [(y, "derived") for y in range(2023, 2027)]
    assert (rerun["total_units"], rerun["normals_buckets_due"]) == (0, 0)


# The archive prune (owner ruling 2026-12-22). prune_archived_year refuses any year inside the 3-year window of
# the database's own date, so these tests use years well before it.
PRUNE_TODAY = date(2026, 9, 28)  # window from 2023-01-01
OLD_SQL = ("SELECT extract(year FROM date)::int, count(*) FROM cell_daily_conditions WHERE grid_bucket = {b} "
           "AND record_kind = 'era5' GROUP BY 1 ORDER BY 1")


def _route_series(b: int, first: str, last: str) -> str:
    return (f"INSERT INTO grid_bucket_series (grid_bucket, tz, first_era5_date, last_era5_date) "
            f"VALUES ({b}, '{TZ}', '{first}', '{last}');" + _stored_varied(b, first, last))


async def _move(url: str) -> dict[str, object]:
    from app.pipelines.era5_fill import move_old_years_to_archive

    engine = create_async_engine(url)
    try:
        return await move_old_years_to_archive(engine, today=PRUNE_TODAY)
    finally:
        await engine.dispose()


@requires_pg
def test_old_route_years_move_into_the_archive_verified_then_leave_the_conditions_table():
    from tests.test_era5_fill import _accident

    incident_b = grid_bucket(40.05, -105.25)
    seed = (_route_series(B1, "2019-07-01", "2026-09-23")
            + _accident(1, "2020-06-01", 40.05, -105.25) + _route_series(incident_b, "2019-01-01", "2026-09-23"))
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        stored = asyncio.run(_fetch(url, "SELECT year, " + ", ".join(weather_archive.COLUMNS) + " FROM ("
                                    "SELECT extract(year FROM date)::int AS year, "
                                    + ", ".join(f"array_agg({c} ORDER BY date) AS {c}" for c in weather_archive.COLUMNS)
                                    + f" FROM cell_daily_conditions WHERE grid_bucket = {B1} AND date < '2023-01-01' "
                                    "GROUP BY 1) s WHERE year >= 2020 ORDER BY 1"))
        result = asyncio.run(_move(url))
        archived = asyncio.run(_fetch(url, "SELECT year, " + ", ".join(weather_archive.COLUMNS)
                                      + f" FROM internal.weather_archive WHERE grid_bucket = {B1} ORDER BY year"))
        left = asyncio.run(_fetch(url, OLD_SQL.format(b=B1)))
        incident_left = asyncio.run(_fetch(url, OLD_SQL.format(b=incident_b)))
        span = asyncio.run(_fetch(url, f"SELECT first_era5_date, last_era5_date FROM grid_bucket_series "
                                       f"WHERE grid_bucket = {B1}"))
        log = asyncio.run(_fetch(url, "SELECT status, rows_upserted FROM source_ingest_log "
                                      "WHERE source = 'era5_archive_prune'"))
        incident_view = asyncio.run(_fetch(url, "SELECT count(*) FROM accident_conditions WHERE accident_id = 1"))
        again = asyncio.run(_move(url))
        archived_again = asyncio.run(_fetch(url, f"SELECT count(*), count(DISTINCT run_id) FROM internal.weather_archive "
                                                 f"WHERE grid_bucket = {B1}"))
    # 2019 is partial (from 1 July): kept, never deleted. 2020-2022 moved; 1096 rows left the table.
    assert result == {"years_moved": 3, "rows_deleted": 366 + 365 + 365, "years_refused": 0, "partial_years_kept": 1}
    assert archived == stored
    assert left == [(2019, 184), (2023, 365), (2024, 366), (2025, 365), (2026, 266)]
    # The incident series is never moved: accident_conditions still reads its days in place.
    assert incident_left[0] == (2019, 365)
    assert incident_view and incident_view[0][0] > 0
    # The span starts at the first kept year, so the 3-year readers (exposure seasons) still find whole years.
    assert span == [(date(2023, 1, 1), date(2026, 9, 23))]
    from app.pipelines.exposure_components import season_window
    window = season_window(span[0][0], span[0][1], today=PRUNE_TODAY)
    assert window is not None and window[0] >= span[0][0]
    assert log == [("ok", 1096)]
    # Idempotent: nothing left to move, nothing rewritten.
    assert again == {"years_moved": 0, "rows_deleted": 0, "years_refused": 0, "partial_years_kept": 1}
    assert archived_again == [(3, 1)]


@requires_pg
def test_a_year_that_does_not_match_the_archive_is_refused_and_kept(monkeypatch):
    from app.pipelines import era5_fill

    seed = _route_series(B1, "2020-01-01", "2026-09-23") + (
        "INSERT INTO internal.weather_archive (grid_bucket, tz, year, tmax, tmin, precip_mm, snowfall_cm, wind_max_ms, "
        f"gust_max_ms, origin, model) SELECT {B1}, '{TZ}', 2021, a, a, a, a, a, a, 'bought', 'era5_seamless' "
        "FROM (SELECT array_fill(99::real, ARRAY[365]) AS a) s;")

    async def no_copy(*args, **kwargs):  # the copy step fails silently: the delete must still refuse
        return 0

    monkeypatch.setattr(era5_fill.weather_archive, "derive_from_conditions", no_copy)
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        result = asyncio.run(_move(url))
        left = asyncio.run(_fetch(url, OLD_SQL.format(b=B1)))
        log = asyncio.run(_fetch(url, "SELECT status FROM source_ingest_log WHERE source = 'era5_archive_prune'"))
        quarantined = asyncio.run(_fetch(url, "SELECT row_ref, reason FROM internal.ingest_quarantine"))
        span = asyncio.run(_fetch(url, f"SELECT first_era5_date FROM grid_bucket_series WHERE grid_bucket = {B1}"))
    # 2020 and 2022 have no archive row at all, 2021's differs: all three refused, every row kept.
    assert (result["years_moved"], result["years_refused"], result["rows_deleted"]) == (0, 3, 0)
    assert [y for y, _ in left][:3] == [2020, 2021, 2022]
    assert log == [("rejected",)]
    assert (f"{B1}:{TZ}:2021", "archive_not_verified") in quarantined
    assert span == [(date(2020, 1, 1),)]


def test_coverage_after_move_starts_spans_after_the_last_moved_year_or_clears_them():
    from app.pipelines.era5_fill import OldYear, coverage_after_move

    cov = [SeriesCoverage(1, "A", date(2019, 7, 1), date(2026, 9, 23), False),
           SeriesCoverage(2, "A", date(2015, 1, 1), date(2020, 12, 31), False),
           SeriesCoverage(3, "A", date(1989, 12, 26), date(2026, 9, 23), True)]
    years = [OldYear(1, "A", 2019, False), OldYear(1, "A", 2020, True), OldYear(1, "A", 2021, True),
             OldYear(2, "A", 2015, True), OldYear(2, "A", 2020, True)]
    assert coverage_after_move(cov, years) == [
        SeriesCoverage(1, "A", date(2022, 1, 1), date(2026, 9, 23), False),
        SeriesCoverage(2, "A", None, None, False),
        cov[2],
    ]


@requires_pg
def test_prune_stale_conditions_never_reaches_into_the_3_year_window():
    # Relative to the database's current year, which the clamp reads (current_date).
    y = date.today().year
    old, kept, recent = date(y - 6, 6, 1), date(y - 2, 6, 1), date(y, 6, 1)
    seed = (f"INSERT INTO cell_daily_conditions (grid_bucket, tz, date, record_kind, is_forecast, source) VALUES "
            f"({B1}, '{TZ}', '{old}', 'stopgap', false, 'open_meteo_forecast'), "
            f"({B1}, '{TZ}', '{kept}', 'stopgap', false, 'open_meteo_forecast'), "
            f"({B1}, '{TZ}', '{recent}', 'forecast', true, 'open_meteo_forecast');")
    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        async def call() -> list[tuple[object, ...]]:
            engine = create_async_engine(url)
            try:
                async with engine.begin() as conn:
                    return [tuple(r) for r in (await conn.execute(
                        text("SELECT internal.prune_stale_conditions('2099-01-01')"))).all()]
            finally:
                await engine.dispose()

        deleted = asyncio.run(call())
        left = asyncio.run(_fetch(url, "SELECT date FROM cell_daily_conditions ORDER BY date"))
    # A far-future cutoff is clamped to 1 January three years back: only the oldest row goes.
    assert deleted == [(1,)]
    assert left == [(kept,), (recent,)]


@requires_pg
def test_prune_archived_year_waits_for_a_writer_holding_the_year():
    seed = _route_series(B1, "2020-01-01", "2026-09-23")

    async def scenario(url: str) -> str:
        writer, pruner = create_async_engine(url), create_async_engine(url)
        try:
            async with writer.connect() as w:
                await w.execute(text(f"UPDATE cell_daily_conditions SET tmax = tmax WHERE grid_bucket = {B1} "
                                     "AND date = '2021-03-01'"))
                async with pruner.connect() as p:
                    await p.execute(text("SET lock_timeout = '300ms'"))
                    await weather_archive.derive_from_conditions(p, [(B1, TZ)], 2021, 2021, None)
                    try:
                        await p.execute(text(f"SELECT internal.prune_archived_year({B1}, '{TZ}', 2021)"))
                    except Exception as exc:  # noqa: BLE001
                        return str(exc)
                    return "no wait"
        finally:
            await writer.dispose()
            await pruner.dispose()

    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        outcome = asyncio.run(scenario(url))
        left = asyncio.run(_fetch(url, OLD_SQL.format(b=B1)))
    assert "lock timeout" in outcome
    assert left[1] == (2021, 365)


@requires_pg
def test_an_unexpected_error_marks_the_archive_prune_run_failed(monkeypatch):
    from app.pipelines import era5_fill

    async def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(era5_fill.weather_archive, "derive_from_conditions", boom)
    with migrated_db(seed_sql=_route_series(B1, "2020-01-01", "2026-09-23")) as name:
        url = sa_url(name)
        with pytest.raises(RuntimeError, match="disk on fire"):
            asyncio.run(_move(url))
        log = asyncio.run(_fetch(url, "SELECT status, validation_report->>'problems' FROM source_ingest_log "
                                      "WHERE source = 'era5_archive_prune'"))
        left = asyncio.run(_fetch(url, OLD_SQL.format(b=B1)))
    assert log[0][0] == "failed" and "RuntimeError" in log[0][1]
    assert left[0] == (2020, 366)


@requires_pg
def test_the_dry_run_prices_the_fill_after_the_prune_moves_a_stale_span():
    # A route series bought 2015-2020 and never since: run moves 2015-2020 to the archive, clears the span, and
    # the fill buys a fresh 3 years. The dry run must price that, not a forward gap from 2020.
    from tests.test_era5_window import _clock, _routes_seed, _Recorder

    january, january_day = ProWindow(date(2027, 1, 10)), date(2027, 1, 15)
    stale = grid_bucket(40.15, -105.25)
    seed = _routes_seed([40.15]) + _route_series(stale, "2015-01-01", "2020-12-31")

    async def dry(url: str) -> dict[str, object]:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return await era5_window.topup_dry_run(conn, today=january_day, incident_start=date(2025, 1, 1),
                                                       batch=50, years_per_chunk=5, window=january, max_units=10_000)
        finally:
            await engine.dispose()

    async def register(url: str) -> None:
        from app.pipelines.localday import register_logged

        engine = create_async_engine(url)
        try:
            await register_logged(engine)
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=seed) as name:
        url = sa_url(name)
        asyncio.run(register(url))  # as the runbook does: register, then the dry run
        priced = asyncio.run(dry(url))
        rec = _Recorder()
        result = asyncio.run(era5_window.run_window(
            lambda: create_async_engine(url), rec.client(), window=january, today=january_day,
            clock=_clock(january_day), max_units=10_000, batch=50, years_per_chunk=5, incident_start=date(2025, 1, 1)))
        fill_billed = asyncio.run(_fetch(url, "SELECT coalesce(sum(cost_units), 0) FROM source_ingest_log "
                                              "WHERE source = 'era5_fill'"))
    assert result["prune"]["archive"]["years_moved"] == 6  # type: ignore[index]
    assert ("40.1", "2020-10-03", "2020-12-31") not in rec.requests and any(s == "2024-01-01" for _, s, _ in rec.requests)
    assert priced["fill_units"] == fill_billed[0][0]
