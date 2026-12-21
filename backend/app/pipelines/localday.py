"""Local calendar days (owner decision 2026-09-28: a weather day is the crag's local day).

Every conditions series is keyed by (grid_bucket, IANA timezone) and requested with that
timezone, so a 19:30 thunderstorm lands on the day the accident report gives, not on the
next UTC day. Points are registered here; each new bucket's normals start 'pending' and are
filled in the next Professional window (missing until then, never 0).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections.abc import Iterable
from datetime import date, datetime
from functools import lru_cache
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, available_timezones

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.pipelines.grid import grid_bucket
from app.pipelines.ingest_log import finish_run, start_run, write_quarantine
from app.pipelines.validate import ValidationReport, in_us

if TYPE_CHECKING:
    from timezonefinder import TimezoneFinder

SOURCE = "series_register"
# Owner decision OQ2 (2026-10-01): incident ERA5 starts 1990; earlier incidents are reported
# conditions_missing, so a point whose only incidents predate this buys no incident series.
# era5_fill's incident keys must use the same date.
INCIDENT_START = date(1990, 1, 1)
# validate.US_BOXES take in strips of Canada and Mexico, and the finder puts some border points
# across the line (America/Winnipeg on the Minnesota border, Vancouver at Skagway) or in the sea
# (offshore California, coastal Maine). Such a point takes the nearest US zone (BORDER_RULE)
# only when its record names a US state; Vancouver, Toronto or Tijuana never get a US day.
# These are the tz database's US rows (zone.tab); test_localday pins the set to tzdata.
US_ZONES = frozenset({
    "America/Adak", "America/Anchorage", "America/Boise", "America/Chicago", "America/Denver",
    "America/Detroit", "America/Indiana/Indianapolis", "America/Indiana/Knox",
    "America/Indiana/Marengo", "America/Indiana/Petersburg", "America/Indiana/Tell_City",
    "America/Indiana/Vevay", "America/Indiana/Vincennes", "America/Indiana/Winamac",
    "America/Juneau", "America/Kentucky/Louisville", "America/Kentucky/Monticello",
    "America/Los_Angeles", "America/Menominee", "America/Metlakatla", "America/New_York",
    "America/Nome", "America/North_Dakota/Beulah", "America/North_Dakota/Center",
    "America/North_Dakota/New_Salem", "America/Phoenix", "America/Sitka", "America/Yakutat",
    "Pacific/Honolulu",
})

# Owner ruling 2026-12-20 (s-border), replacing the 2026-11-23 quarantine (PR #38): a point inside
# the US boxes with no US zone takes the nearest one, accepting that a border zone can be an hour
# off. Nearest = the first ring, 1 km apart out to 100 km, on which any of 72 evenly spaced
# bearings lands in a US zone; several zones on that ring -> alphabetically first, as normals pick
# min(tz). v2 (review of PR #49, 2026-12-21): only for a US record (a route under a US state root,
# an accident whose state is a US state). v1 gave every point in the boxes a US zone, Canadian and
# Mexican ones too, against the owner's "record canadian accidents but leave out for now". A
# distance-to-border test was rejected: Tijuana sits on the line and the finder puts points MP
# files under US states (Big Bend, the Minnesota border) across it. On the 2026-12 rehearsal every such point is a US
# record: 15 route points (12 scorable, 1-62 km from a US zone) and 1 trusted accident.
BORDER_RULE = "nearest-us-zone-v2"
BORDER_STEP_KM = 1.0
BORDER_MAX_KM = 100.0
BORDER_BEARINGS = 72
_KM_PER_DEG_LAT = 111.32

# accidents.tz is the zone the incident series was registered under (the view joins on it), so
# only incidents that got a zone register one. A year range (R1) is not a known day: no window.
# era5_fill's incident keys use this same FROM/WHERE, so registration and the paid back-fill and
# prune can never disagree on which series are incident series.
INCIDENT_FROM_WHERE_SQL = (
    "FROM accidents_clean_daily a JOIN accidents t ON t.accident_id = a.accident_id "
    "WHERE a.point_trusted AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL AND t.tz IS NOT NULL "
    "AND a.year_lo IS NOT DISTINCT FROM a.year_hi "
    f"AND a.date >= DATE '{INCIDENT_START.isoformat()}'"
)
INCIDENT_POINTS_SQL = f"SELECT DISTINCT a.latitude, a.longitude {INCIDENT_FROM_WHERE_SQL}"
# Every route point (owner OQ4), falling back to its area's point. The pair is taken whole from
# one side (per-column COALESCE would mix a route's latitude with its area's longitude). Only
# mp_locations' mp_id, latitude and longitude: ingest's grant on that table is exactly those columns.
_ROUTE_HAS_POINT = "r.latitude IS NOT NULL AND r.longitude IS NOT NULL"
# (lat, lon, us_record): us_record when any route on the point sits under a US state root in the
# catalog (canonical_areas.state_code), BORDER_RULE's test for a route.
ROUTE_POINTS_SQL = (
    "SELECT p.lat, p.lon, bool_or(p.us_record) FROM ("
    f"SELECT CASE WHEN {_ROUTE_HAS_POINT} THEN r.latitude ELSE l.latitude END AS lat, "
    f"CASE WHEN {_ROUTE_HAS_POINT} THEN r.longitude ELSE l.longitude END AS lon, "
    "a.state_code IS NOT NULL AS us_record "
    "FROM mp_routes r LEFT JOIN mp_locations l ON l.mp_id = r.location_id "
    "LEFT JOIN canonical_areas a ON a.area_id = r.location_id) p "
    "WHERE p.lat IS NOT NULL AND p.lon IS NOT NULL GROUP BY p.lat, p.lon"
)
_TRUSTED_POINTS_SQL = (
    "SELECT c.accident_id, c.latitude, c.longitude, t.tz, c.state FROM accidents_clean c "
    "JOIN accidents t ON t.accident_id = c.accident_id "
    "WHERE c.point_trusted AND c.latitude IS NOT NULL AND c.longitude IS NOT NULL"
)


@lru_cache(maxsize=1)
def _finder() -> TimezoneFinder:
    # Imported here: the API image is built without the pipelines group.
    from timezonefinder import TimezoneFinder

    return TimezoneFinder()


@lru_cache(maxsize=1)
def _known_zones() -> frozenset[str]:
    return frozenset(available_timezones())


def nearest_us_zone(lat: float, lon: float) -> str | None:
    """BORDER_RULE's zone for a point, or None when no US zone lies within BORDER_MAX_KM."""
    finder = _finder()
    km_per_deg_lon = _KM_PER_DEG_LAT * math.cos(math.radians(lat))
    for ring in range(1, int(BORDER_MAX_KM / BORDER_STEP_KM) + 1):
        d = ring * BORDER_STEP_KM
        found: set[str] = set()
        for k in range(BORDER_BEARINGS):
            b = 2 * math.pi * k / BORDER_BEARINGS
            probe_lat = lat + d * math.cos(b) / _KM_PER_DEG_LAT
            if abs(probe_lat) > 90.0:
                continue
            # The Aleutian box touches the antimeridian; timezonefinder raises outside [-180, 180].
            probe_lon = (lon + d * math.sin(b) / km_per_deg_lon + 180.0) % 360.0 - 180.0
            name = finder.timezone_at_land(lng=probe_lon, lat=probe_lat)
            if name in US_ZONES:
                found.add(str(name))
        if found:
            return min(found)
    return None


def us_state_record(state: str | None) -> bool:
    """BORDER_RULE's test for an accident: its state field is a US state."""
    # Imported here: gnis pulls app.config in through app.pipelines.db.
    from app.pipelines.gnis import state_code

    return state_code(state) is not None


def _judge(lat: float, lon: float, us_record: bool) -> tuple[str | None, str | None, bool]:
    """(zone, None, by BORDER_RULE) or (None, quarantine reason, False)."""
    name = _finder().timezone_at_land(lng=lon, lat=lat)
    # timezone_at_land already drops the Etc/GMT±N ocean zones; any other Etc/* zone has no
    # civil calendar day either.
    if name is None or name.startswith("Etc/"):
        problem = "no_timezone"
    # The DB only checks tz <> '': a name the tz database cannot resolve (finder data newer than
    # tzdata, say) would make Open-Meteo requests and local_date fail later, so it stops here.
    elif name not in _known_zones():
        return None, "unknown_timezone", False
    elif name not in US_ZONES:
        problem = "non_us_timezone"
    else:
        return str(name), None, False
    # Outside the US boxes a point is never given a US day; callers quarantine it as outside_us.
    if us_record and in_us(lat, lon) and (zone := nearest_us_zone(lat, lon)) is not None:
        return zone, None, True
    return None, problem, False


def _zone(lat: float, lon: float, *, us_record: bool = False) -> tuple[str | None, str | None]:
    """(zone, None) or (None, quarantine reason)."""
    zone, problem, _ = _judge(lat, lon, us_record)
    return zone, problem


def tz_for_point(lat: float, lon: float, *, us_record: bool = False) -> str | None:
    return _zone(lat, lon, us_record=us_record)[0]


def registrable(lat: float, lon: float, *, us_record: bool = False) -> bool:
    """Whether register_series would accept the point; era5_window's plan uses it so a point
    register quarantines is never counted as a bucket still to register."""
    return in_us(lat, lon) and _zone(lat, lon, us_record=us_record)[0] is not None


def local_date(ts_utc: datetime, tz: str) -> date:
    if ts_utc.tzinfo is None:
        raise ValueError("local_date needs a timezone-aware UTC timestamp")
    return ts_utc.astimezone(ZoneInfo(tz)).date()


async def register_series(
    conn: AsyncConnection, points: Iterable[tuple[float, float, bool]], *, report: ValidationReport,
    border: set[tuple[int, str]] | None = None,
) -> set[tuple[int, str]]:
    """points are (lat, lon, us_record). Series a BORDER_RULE zone produced are added to border."""
    series: set[tuple[int, str]] = set()
    for lat, lon, us_record in points:
        ref = f"{lat:.5f}:{lon:.5f}"
        if not in_us(lat, lon):
            report.quarantine(ref, "outside_us")
            continue
        tz, problem, by_rule = _judge(lat, lon, us_record)
        if tz is None:
            report.quarantine(ref, problem or "no_timezone")
            continue
        report.accept()
        series.add((grid_bucket(lat, lon), tz))
        if by_rule and border is not None:
            border.add((grid_bucket(lat, lon), tz))
    if series:
        await conn.execute(
            text("INSERT INTO grid_bucket_series (grid_bucket, tz) VALUES (:b, :tz) ON CONFLICT DO NOTHING"),
            [{"b": b, "tz": tz} for b, tz in sorted(series)],
        )
        await conn.execute(
            text("INSERT INTO cell_normals_status (grid_bucket, status) VALUES (:b, 'pending') ON CONFLICT DO NOTHING"),
            [{"b": b} for b in sorted({b for b, _ in series})],
        )
    return series


async def assign_accident_tz(conn: AsyncConnection, *, report: ValidationReport,
                             border: set[int] | None = None) -> int:
    """Recompute every clean trusted point's zone and clear it everywhere else (D2: a reviewed
    point may have moved across a zone, or stopped being trusted). Returns rows changed; ids
    whose zone BORDER_RULE gave are added to border."""
    rows = (await conn.execute(text(_TRUSTED_POINTS_SQL))).all()
    updates: list[dict[str, object]] = []
    for accident_id, lat, lon, current, state in rows:
        ref = f"accident:{accident_id}"
        zone: str | None = None
        if not in_us(float(lat), float(lon)):
            report.quarantine(ref, "outside_us")
        else:
            zone, problem, by_rule = _judge(float(lat), float(lon), us_state_record(state))
            if zone is None:
                report.quarantine(ref, problem or "no_timezone")
            else:
                report.accept()
                if by_rule and border is not None:
                    border.add(int(accident_id))
        if zone != current:
            updates.append({"id": accident_id, "tz": zone})
    if updates:
        await conn.execute(
            text("UPDATE accidents SET tz = :tz WHERE accident_id = :id AND tz IS DISTINCT FROM :tz"), updates
        )
    cleared = await conn.execute(
        text(
            "UPDATE accidents t SET tz = NULL WHERE t.tz IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM accidents_clean c WHERE c.accident_id = t.accident_id AND c.point_trusted "
            "AND c.latitude IS NOT NULL AND c.longitude IS NOT NULL)"
        )
    )
    return len(updates) + cleared.rowcount


async def register_all(conn: AsyncConnection, *, report: ValidationReport) -> dict[str, int]:
    border_accidents: set[int] = set()
    border_series: set[tuple[int, str]] = set()
    changed = await assign_accident_tz(conn, report=report, border=border_accidents)
    assigned = (await conn.execute(text("SELECT count(*) FROM accidents WHERE tz IS NOT NULL"))).scalar_one()
    # Incident points come only from accidents assign_accident_tz just gave a zone, so each has
    # already passed BORDER_RULE's record test; re-judging the bare point gives the same zone.
    incident = [(float(a), float(b), True) for a, b in (await conn.execute(text(INCIDENT_POINTS_SQL))).all()]
    routes = [(float(a), float(b), bool(u)) for a, b, u in (await conn.execute(text(ROUTE_POINTS_SQL))).all()]
    incident_series = await register_series(conn, incident, report=report, border=border_series)
    route_series = await register_series(conn, routes, report=report, border=border_series)
    return {
        "accident_tz_changed": changed,
        "accident_tz_assigned": int(assigned),
        "incident_series": len(incident_series),
        "route_series": len(route_series),
        "series_total": len(incident_series | route_series),
        "border_rule_accidents": len(border_accidents),
        "border_rule_series": len(border_series),
    }


async def register_logged(engine: AsyncEngine) -> dict[str, object]:
    """register_all plus its ingest-log run and quarantine rows, in one transaction (D12: the
    localday and era5_window CLIs share this)."""
    report = ValidationReport(SOURCE)
    async with engine.begin() as conn:
        counts = await register_all(conn, report=report)
        run_id = await start_run(conn, source=SOURCE, window_start=None, window_end=None, content_sha256=None)
        await write_quarantine(conn, run_id, report)
        # Run-level only: accidents.tz and grid_bucket_series carry no rule column (adding one is a
        # migration). The rule is deterministic, so _judge re-derives which rows it zoned.
        await finish_run(conn, run_id, status="ok", report=report, rows_upserted=counts["series_total"],
                         rule_version=BORDER_RULE,
                         metrics={k: counts[k] for k in ("border_rule_accidents", "border_rule_series")})
    return {**counts, "report": report.summary()}


async def _main() -> dict[str, object]:
    from app.pipelines.db import ingest_engine

    engine = ingest_engine()
    try:
        return await register_logged(engine)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["register"])
    parser.parse_args()
    print(json.dumps(asyncio.run(_main()), sort_keys=True, default=str))
