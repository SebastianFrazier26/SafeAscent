import asyncio
import json
import importlib.util
import math
from pathlib import Path
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.pipelines import localday
from app.pipelines.grid import grid_bucket
from app.pipelines.localday import (
    INCIDENT_START,
    US_ZONES,
    assign_accident_tz,
    local_date,
    register_all,
    register_logged,
    register_series,
    registrable,
    tz_for_point,
)
from app.pipelines.validate import ValidationReport, in_us
from tests.pgtest import fetch, migrated_db, requires_pg, sa_url


@pytest.mark.parametrize(
    "lat,lon,zone",
    [
        (40.0, -105.3, "America/Denver"),
        (21.3, -157.8, "Pacific/Honolulu"),
        (61.2, -149.9, "America/Anchorage"),
        (51.88, -176.65, "America/Adak"),
        (36.58, -118.29, "America/Los_Angeles"),
        (44.27, -71.3, "America/New_York"),
    ],
)
def test_known_zones(lat, lon, zone):
    assert tz_for_point(lat, lon) == zone


def test_open_ocean_has_no_civil_zone():
    assert tz_for_point(35.0, -140.0) is None


@pytest.mark.parametrize(
    "lat,lon,zone",
    [
        (48.38, -92.41, "America/Chicago"),  # Minnesota border; the finder says America/Winnipeg
        (59.63, -135.16, "America/Juneau"),  # Skagway; the finder says America/Vancouver
        (29.2, -102.89, "America/Chicago"),  # Big Bend, Texas; the finder says America/Matamoros
        (32.43, -118.62, "America/Los_Angeles"),  # offshore California, no land zone
        (43.11, -69.91, "America/New_York"),  # coastal Maine, no land zone
    ],
)
def test_a_us_record_in_the_us_boxes_with_no_us_zone_takes_the_nearest_us_zone(lat, lon, zone):
    # Owner ruling 2026-12-20 (s-border): up to an hour off is accepted over no weather at all.
    assert in_us(lat, lon)
    assert localday._finder().timezone_at_land(lng=lon, lat=lat) not in US_ZONES
    assert tz_for_point(lat, lon, us_record=True) == zone
    assert localday._zone(lat, lon, us_record=True) == (zone, None)
    assert registrable(lat, lon, us_record=True)


@pytest.mark.parametrize(
    "lat,lon,reason",
    [
        (49.25, -123.1, "non_us_timezone"),  # Vancouver
        (48.43, -123.37, "non_us_timezone"),  # Victoria
        (43.65, -79.38, "non_us_timezone"),  # Toronto
        (45.5, -73.57, "non_us_timezone"),  # Montreal
        (49.3, -105.25, "non_us_timezone"),  # the Saskatchewan strip (Regina's zone, no summer time)
        (32.53, -117.04, "non_us_timezone"),  # Tijuana, on the line
        (28.64, -106.09, "non_us_timezone"),  # Chihuahua, interior northern Mexico
        (32.43, -118.62, "no_timezone"),  # offshore California, but not a US record
    ],
)
def test_a_point_that_is_not_a_us_record_never_takes_a_us_zone(lat, lon, reason):
    # Review of PR #49: v1 gave every point in the boxes a US zone. Canadian accidents are recorded
    # but left out for now (owner, 2026-12-21), so no foreign or unknown record gets a US day.
    assert in_us(lat, lon)
    assert tz_for_point(lat, lon) is None
    assert localday._zone(lat, lon) == (None, reason)
    assert not registrable(lat, lon)


@pytest.mark.parametrize("state,us", [("Minnesota", True), ("MN", True), ("British Columbia", False),
                                      ("Canada", False), ("", False), (None, False)])
def test_an_accident_is_a_us_record_only_when_its_state_is_a_us_state(state, us):
    assert localday.us_state_record(state) is us


def test_a_point_outside_the_us_boxes_never_takes_a_us_zone():
    assert not in_us(50.0, -115.5)
    assert localday._zone(50.0, -115.5) == (None, "non_us_timezone")


class _RingFinder:
    """Non-US inside `near_km` of the origin, then `zones` by bearing sector beyond it."""

    def __init__(self, near_km, zones):
        self.near_km, self.zones = near_km, zones

    def timezone_at_land(self, *, lng, lat):
        dy, dx = (lat - 40.0) * 111.32, (lng + 100.0) * 111.32 * math.cos(math.radians(40.0))
        if math.hypot(dx, dy) < self.near_km - 1e-6:
            return "America/Winnipeg"
        return self.zones[0 if dx >= 0 else 1]


def test_nearest_rule_takes_the_first_ring_and_breaks_ties_alphabetically(monkeypatch):
    monkeypatch.setattr(localday, "_finder", lambda: _RingFinder(7.0, ("America/New_York", "America/Chicago")))
    assert localday.nearest_us_zone(40.0, -100.0) == "America/Chicago"
    monkeypatch.setattr(localday, "_finder", lambda: _RingFinder(7.0, ("America/Denver", "America/Regina")))
    assert localday.nearest_us_zone(40.0, -100.0) == "America/Denver"


@pytest.mark.parametrize("lat,lon", [(51.5, 179.95), (51.2, -179.95)])
def test_a_ring_that_crosses_the_antimeridian_wraps_its_longitude(lat, lon):
    # Aleutian sea points inside the US boxes: an unwrapped ring probe reached |lon| > 180, which
    # timezonefinder rejects with ValueError, aborting register mid-run.
    assert in_us(lat, lon)
    zone, problem = localday._zone(lat, lon, us_record=True)
    assert zone in US_ZONES and problem is None


def test_nearest_rule_gives_up_beyond_the_radius(monkeypatch):
    monkeypatch.setattr(localday, "_finder", lambda: _RingFinder(localday.BORDER_MAX_KM + 5, ("America/Denver",) * 2))
    assert localday.nearest_us_zone(40.0, -100.0) is None
    assert localday._zone(40.0, -100.0, us_record=True) == (None, "non_us_timezone")


def test_registrable_is_registers_own_rule():
    assert registrable(40.0, -105.3)
    assert not registrable(50.0, -115.5)  # outside the US boxes
    assert not registrable(35.0, -140.0)  # open ocean


def test_us_zones_are_the_tz_database_us_rows():
    from importlib import resources

    tab = resources.files("tzdata.zoneinfo").joinpath("zone.tab").read_text(encoding="utf-8")
    us = {line.split("\t")[2] for line in tab.splitlines() if line.startswith("US\t")}
    assert US_ZONES == us


def test_evening_storm_is_the_previous_local_day():
    storm = datetime(2020, 7, 11, 1, 30, tzinfo=timezone.utc)
    assert storm.date() == date(2020, 7, 11)
    assert local_date(storm, "America/Denver") == date(2020, 7, 10)
    assert local_date(storm, "Pacific/Honolulu") == date(2020, 7, 10)


def test_naive_timestamp_is_rejected():
    with pytest.raises(ValueError, match="aware"):
        local_date(datetime(2020, 7, 11, 1, 30), "America/Denver")


class _FakeFinder:
    def __init__(self, name):
        self.name = name

    def timezone_at_land(self, *, lng, lat):
        return self.name


class _NoConn:
    async def execute(self, *a, **k):
        raise AssertionError("nothing may be written")


@pytest.mark.parametrize("name,reason", [("Mars/Olympus_Mons", "unknown_timezone"), ("Etc/UTC", "no_timezone"),
                                         ("", "unknown_timezone"), (None, "no_timezone"),
                                         ("America/Vancouver", "non_us_timezone"),
                                         ("America/Matamoros", "non_us_timezone"),
                                         ("America/Winnipeg", "non_us_timezone")])
def test_unusable_zone_names_are_quarantined_before_any_write(monkeypatch, name, reason):
    # The DB only checks tz <> '': a zone the tz database cannot resolve must never reach a row.
    monkeypatch.setattr(localday, "_finder", lambda: _FakeFinder(name))
    report = ValidationReport("t")
    assert asyncio.run(register_series(_NoConn(), [(40.0, -105.3, True)], report=report)) == set()
    assert dict(report.quarantined) == {reason: 1}


@requires_pg
def test_register_series_is_idempotent_and_marks_normals_pending():
    points = [(40.01, -105.27, True), (40.02, -105.28, True), (50.0, -115.5, True)]

    async def scenario(url: str):
        engine = create_async_engine(url)
        try:
            report = ValidationReport("t")
            async with engine.begin() as conn:
                first = await register_series(conn, points, report=report)
                await register_series(conn, points, report=ValidationReport("t"))
                series = (await conn.execute(text("SELECT grid_bucket, tz, first_era5_date FROM grid_bucket_series"))).all()
                status = (await conn.execute(text("SELECT grid_bucket, status FROM cell_normals_status"))).all()
            return first, dict(report.quarantined), [tuple(r) for r in series], [tuple(r) for r in status]
        finally:
            await engine.dispose()

    b = grid_bucket(40.01, -105.27)
    with migrated_db() as name:
        first, quarantined, series, status = asyncio.run(scenario(sa_url(name)))
    assert first == {(b, "America/Denver")}
    assert quarantined == {"outside_us": 1}
    assert series == [(b, "America/Denver", None)]
    assert status == [(b, "pending")]


_CLEAN = "true, 'climbing', 'US', 'day', 'crag'"
SEED = (
    "INSERT INTO accidents (accident_id, source, date, latitude, longitude, is_canonical, activity_class, country, "
    "date_precision, geocode_precision, tz, year_source, year_lo, year_hi) VALUES "
    f"(1, 'AAC', '2010-07-10', 40.01, -105.27, {_CLEAN}, NULL, NULL, NULL, NULL), "
    # Before the incident series start (owner OQ2): a timezone, but no paid incident series.
    f"(2, 'AAC', '1985-06-01', 37.73, -119.6, {_CLEAN}, NULL, NULL, NULL, NULL), "
    # A year range is not a known day (R1): a timezone, but no incident series.
    f"(3, 'AAC', '2005-01-01', 44.27, -71.3, {_CLEAN}, NULL, 'aac_source_id_neighbours', 2004, 2006), "
    # No longer a trusted point: a stale zone is cleared.
    "(4, 'AAC', '2010-07-10', 21.3, -157.8, true, 'climbing', 'US', 'day', 'region_fallback', 'America/Denver', "
    "NULL, NULL, NULL), "
    # NULL country stays in accidents_clean (O3); the coarse US boxes reject southern BC.
    "(5, 'AAC', '2010-07-10', 50.0, -115.5, true, 'climbing', NULL, 'day', 'crag', NULL, NULL, NULL, NULL), "
    # Merged duplicate (not canonical): out of accidents_clean, so its zone is cleared too.
    "(6, 'AAC', '2010-07-10', 40.01, -105.27, false, 'climbing', 'US', 'day', 'crag', 'America/Denver', "
    "NULL, NULL, NULL);"
    "INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES (900, 'Area', 61.2, -149.9);"
    "INSERT INTO mp_routes (mp_route_id, name, location_id, latitude, longitude) VALUES "
    "(1, 'R1', 900, NULL, NULL), (2, 'R2', 900, 40.02, -105.28), (3, 'R3', NULL, NULL, NULL);"
)
TZ_SQL = "SELECT accident_id, tz FROM accidents ORDER BY accident_id"


async def _register_twice(url: str, move_sql: str | None = None):
    engine = create_async_engine(url)
    try:
        report = ValidationReport("t")
        async with engine.begin() as conn:
            first = await register_all(conn, report=report)
            tz_first = [tuple(r) for r in (await conn.execute(text(TZ_SQL))).all()]
            if move_sql:
                await conn.execute(text(move_sql))
            second = await register_all(conn, report=ValidationReport("t"))
            tz_second = [tuple(r) for r in (await conn.execute(text(TZ_SQL))).all()]
            series = [tuple(r) for r in (await conn.execute(
                text("SELECT grid_bucket, tz FROM grid_bucket_series ORDER BY grid_bucket, tz"))).all()]
        return first, dict(report.quarantined), tz_first, second, tz_second, series
    finally:
        await engine.dispose()


def test_incident_series_start_is_the_owner_1990_decision():
    assert INCIDENT_START == date(1990, 1, 1)


@requires_pg
def test_register_all_assigns_clears_and_registers_incident_and_route_series():
    boulder, anchorage = grid_bucket(40.01, -105.27), grid_bucket(61.2, -149.9)
    with migrated_db(seed_sql=SEED) as name:
        first, quarantined, tz_first, second, tz_second, series = asyncio.run(_register_twice(sa_url(name)))
    assert first == {"accident_tz_changed": 5, "accident_tz_assigned": 3, "incident_series": 1,
                     "route_series": 2, "series_total": 2, "border_rule_accidents": 0, "border_rule_series": 0}
    assert quarantined == {"outside_us": 1}
    assert tz_first == [(1, "America/Denver"), (2, "America/Los_Angeles"), (3, "America/New_York"),
                        (4, None), (5, None), (6, None)]
    # A rerun changes nothing and registers the same series.
    assert second == {**first, "accident_tz_changed": 0}
    assert tz_second == tz_first
    assert series == [(boulder, "America/Denver"), (anchorage, "America/Anchorage")]


@requires_pg
def test_a_half_null_route_point_takes_its_area_pair_never_a_mix():
    seed = (
        "INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES (900, 'Area', 61.2, -149.9), "
        "(901, 'Bare', NULL, NULL);"
        "INSERT INTO mp_routes (mp_route_id, name, location_id, latitude, longitude) VALUES "
        "(1, 'LatOnly', 900, 40.02, NULL), (2, 'LonOnly', 900, NULL, -105.28), (3, 'Own', 900, 40.02, -105.28), "
        "(4, 'HalfNoArea', 901, 40.5, NULL), (5, 'HalfOrphan', NULL, NULL, -105.0);"
    )

    async def scenario(url: str):
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return sorted((float(a), float(b)) for a, b, _ in (await conn.execute(text(localday.ROUTE_POINTS_SQL))).all())
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=seed) as name:
        assert asyncio.run(scenario(sa_url(name))) == [(40.02, -105.28), (61.2, -149.9)]


@requires_pg
def test_a_moved_point_gets_its_new_zone_on_the_next_register():
    # D2: a review that moves a point across a zone must not leave the old zone behind.
    move = "UPDATE accidents SET latitude = 21.3, longitude = -157.8 WHERE accident_id = 1"
    with migrated_db(seed_sql=SEED) as name:
        _, _, _, second, tz_second, series = asyncio.run(_register_twice(sa_url(name), move))
    assert second["accident_tz_changed"] == 1
    assert dict(tz_second)[1] == "Pacific/Honolulu"
    assert (grid_bucket(21.3, -157.8), "Pacific/Honolulu") in series


@requires_pg
def test_assign_accident_tz_alone_counts_only_changed_rows():
    async def scenario(url: str):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                return [await assign_accident_tz(conn, report=ValidationReport("t")) for _ in range(2)]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        assert asyncio.run(scenario(sa_url(name))) == [5, 0]


@requires_pg
def test_register_logged_writes_one_ok_run_with_its_quarantine():
    async def scenario(url: str):
        engine = create_async_engine(url)
        try:
            result = await register_logged(engine)
            async with engine.connect() as conn:
                log = (await conn.execute(text(
                    "SELECT source, status, rows_upserted, rows_quarantined FROM source_ingest_log"))).all()
                quarantine = (await conn.execute(text(
                    "SELECT source, reason FROM internal.ingest_quarantine"))).all()
            return result, [tuple(r) for r in log], [tuple(r) for r in quarantine]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        result, log, quarantine = asyncio.run(scenario(sa_url(name)))
        report = fetch(name, "SELECT validation_report FROM source_ingest_log")
    logged = json.loads(report[0][0]) if isinstance(report[0][0], str) else report[0][0]
    assert logged["rule_version"] == localday.BORDER_RULE
    assert (logged["border_rule_accidents"], logged["border_rule_series"]) == (0, 0)
    assert result["series_total"] == 2
    assert result["report"]["quarantined"] == {"outside_us": 1}
    assert log == [("series_register", "ok", 2, 1)]
    assert quarantine == [("series_register", "outside_us")]


# Review of PR #49: a US-state route or accident across the line takes the nearest US zone; a
# Canadian one at Vancouver, inside the boxes, gets none and registers no series.
BORDER_SEED = (
    "INSERT INTO accidents (accident_id, source, date, latitude, longitude, is_canonical, activity_class, country, "
    "date_precision, geocode_precision, tz, year_source, year_lo, year_hi, state) VALUES "
    f"(11, 'AAC', '2010-07-10', 48.38, -92.41, {_CLEAN}, NULL, NULL, NULL, NULL, 'Minnesota'), "
    # NULL country keeps a row in accidents_clean (O3): only its state says it is Canadian.
    "(12, 'AAC', '2010-07-10', 49.25, -123.1, true, 'climbing', NULL, 'day', 'crag', NULL, NULL, NULL, NULL, "
    "'British Columbia');"
    "INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES "
    "(900000910, 'Border', 48.38, -92.41), (900000911, 'Abroad', 49.25, -123.1);"
    "INSERT INTO canonical_areas (area_id, parent_id, path, depth, tree_status, state_code, coord_precision, "
    "catalog_version) VALUES (900000910, NULL, '900000910', 1, 'us', 'MN', 'none', 't'), "
    "(900000911, NULL, '900000911', 1, 'foreign_root', NULL, 'none', 't');"
    "INSERT INTO mp_routes (mp_route_id, name, location_id, latitude, longitude) VALUES "
    "(900000001, 'R1', 900000910, NULL, NULL), (900000002, 'R2', 900000911, NULL, NULL);"
)


@requires_pg
def test_the_border_rule_zones_us_records_only_and_counts_them():
    async def scenario(url: str):
        engine = create_async_engine(url)
        try:
            report = ValidationReport("t")
            async with engine.begin() as conn:
                counts = await register_all(conn, report=report)
                tz = [tuple(r) for r in (await conn.execute(text(TZ_SQL))).all()]
                series = [tuple(r) for r in (await conn.execute(
                    text("SELECT grid_bucket, tz FROM grid_bucket_series ORDER BY grid_bucket, tz"))).all()]
            return counts, dict(report.quarantined), tz, series
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=BORDER_SEED) as name:
        counts, quarantined, tz, series = asyncio.run(scenario(sa_url(name)))
    assert tz == [(11, "America/Chicago"), (12, None)]
    assert series == [(grid_bucket(48.38, -92.41), "America/Chicago")]
    assert (counts["border_rule_accidents"], counts["border_rule_series"]) == (1, 1)
    assert quarantined == {"non_us_timezone": 2}


def test_the_view_floor_in_migration_0007_matches_incident_start():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0007_cell_daily_conditions.py"
    spec = importlib.util.spec_from_file_location("m0007", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert date.fromisoformat(module.INCIDENT_START_SQL) == INCIDENT_START
