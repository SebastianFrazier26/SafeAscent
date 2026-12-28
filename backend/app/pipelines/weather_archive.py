"""The weather archive (owner ruling 2026-12-22): every complete ERA5 year a normals run uses is kept in
internal.weather_archive, so the normals are recomputed from stored data and each yearly top-up buys only the
year(s) the archive and cell_daily_conditions do not already hold. Nothing here deletes a row; ingest has no
DELETE on the table.

One row per (bucket, series zone, year), one REAL array per daily variable indexed by day of year (1 January is
element 1), NULL where the day has no value. REAL is what cell_daily_conditions and the normals tables store, so a
year read back from the archive is the same number a derived year read from cell_daily_conditions is.
"""

from __future__ import annotations

import calendar
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.pipelines.open_meteo import ARCHIVE_MODEL

# The order is cell_daily_conditions' and normals.DayValues' (DAILY_VARS' order, in our column names).
COLUMNS = ("tmax", "tmin", "precip_mm", "snowfall_cm", "wind_max_ms", "gust_max_ms")
DayValues = tuple[float | None, float | None, float | None, float | None, float | None, float | None]
Key = tuple[int, str]


def days_in_year(year: int) -> int:
    return 366 if calendar.isleap(year) else 365


def year_arrays(by_day: Mapping[date, DayValues], year: int) -> dict[str, list[float | None]]:
    first = date(year, 1, 1)
    days = [by_day.get(first + timedelta(i)) for i in range(days_in_year(year))]
    return {col: [None if d is None else d[k] for d in days] for k, col in enumerate(COLUMNS)}


def year_ranges(years: Sequence[int]) -> tuple[tuple[int, int], ...]:
    """Maximal runs of consecutive years: one request per run buys exactly the missing years."""
    runs: list[tuple[int, int]] = []
    for y in sorted(set(years)):
        if runs and y == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], y)
        else:
            runs.append((y, y))
    return tuple(runs)


_SET_ARRAYS = ", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS)
_CHANGED = (f"({', '.join(f'a.{c}' for c in COLUMNS)}) IS DISTINCT FROM "
            f"({', '.join(f'EXCLUDED.{c}' for c in COLUMNS)})")

# origin is kept from the first write: it records how the year first reached the archive. A later write replaces the
# values only when they differ (an ERA5T -> final ERA5 refresh in cell_daily_conditions), so a rerun rewrites nothing.
UPSERT = text(
    f"INSERT INTO internal.weather_archive AS a (grid_bucket, tz, year, {', '.join(COLUMNS)}, ref_elevation_m, origin, "
    f"model, run_id) VALUES (:b, :tz, :year, {', '.join(f'CAST(:{c} AS real[])' for c in COLUMNS)}, :elev, :origin, "
    f":model, :run) ON CONFLICT (grid_bucket, tz, year) DO UPDATE SET {_SET_ARRAYS}, "
    "ref_elevation_m = COALESCE(EXCLUDED.ref_elevation_m, a.ref_elevation_m), archived_at = now(), "
    f"run_id = EXCLUDED.run_id WHERE {_CHANGED} OR (EXCLUDED.ref_elevation_m IS NOT NULL "
    "AND EXCLUDED.ref_elevation_m IS DISTINCT FROM a.ref_elevation_m)"
)

# Copies every year a series holds whole as era5 rows (stopgap and forecast rows never count, as in normals) from
# cell_daily_conditions. Free, and it makes the archive the one place the normals read from.
DERIVE = text(
    f"INSERT INTO internal.weather_archive AS a (grid_bucket, tz, year, {', '.join(COLUMNS)}, origin, model, run_id) "
    "SELECT c.grid_bucket, c.tz, extract(year FROM c.date)::int, "
    + ", ".join(f"array_agg(c.{col} ORDER BY c.date)" for col in COLUMNS)
    + ", 'derived', :model, :run FROM cell_daily_conditions c "
    "JOIN unnest(CAST(:bs AS int[]), CAST(:tzs AS text[])) AS d(b, tz) ON c.grid_bucket = d.b AND c.tz = d.tz "
    "WHERE c.record_kind = 'era5' AND c.date BETWEEN :s AND :e "
    "GROUP BY c.grid_bucket, c.tz, extract(year FROM c.date) "
    "HAVING count(*) = make_date(extract(year FROM c.date)::int + 1, 1, 1) - make_date(extract(year FROM c.date)::int, 1, 1) "
    f"ON CONFLICT (grid_bucket, tz, year) DO UPDATE SET {_SET_ARRAYS}, archived_at = now(), run_id = EXCLUDED.run_id "
    f"WHERE {_CHANGED}"
)


async def write_bought(
    conn: AsyncConnection, key: Key, by_day: Mapping[date, DayValues], years: Sequence[int],
    elevation: float | None, run_id: uuid.UUID,
) -> int:
    rows = [{"b": key[0], "tz": key[1], "year": y, **year_arrays(by_day, y), "elev": elevation, "origin": "bought",
             "model": ARCHIVE_MODEL, "run": run_id} for y in years]
    if rows:
        await conn.execute(UPSERT, rows)
    return len(rows)


async def derive_from_conditions(
    conn: AsyncConnection, keys: Sequence[Key], start_year: int, end_year: int, run_id: uuid.UUID | None,
) -> int:
    if not keys:
        return 0
    result = await conn.execute(DERIVE, {"bs": [b for b, _ in keys], "tzs": [tz for _, tz in keys],
                                         "s": date(start_year, 1, 1), "e": date(end_year, 12, 31),
                                         "model": ARCHIVE_MODEL, "run": run_id})
    return int(result.rowcount)


async def archived_years(
    conn: AsyncConnection, keys: Sequence[Key], start_year: int, end_year: int,
) -> dict[int, set[int]]:
    """Keyed by bucket, like normals.stored_complete_years: a due list holds one zone per bucket."""
    if not keys:
        return {}
    rows = (await conn.execute(text(
        "SELECT a.grid_bucket, a.year FROM internal.weather_archive a "
        "JOIN unnest(CAST(:bs AS int[]), CAST(:tzs AS text[])) AS d(b, tz) ON a.grid_bucket = d.b AND a.tz = d.tz "
        "WHERE a.year BETWEEN :s AND :e"
    ), {"bs": [b for b, _ in keys], "tzs": [tz for _, tz in keys], "s": start_year, "e": end_year})).all()
    out: dict[int, set[int]] = defaultdict(set)
    for b, y in rows:
        out[int(b)].add(int(y))
    return out


def _f(x: object) -> float | None:
    return None if x is None else float(x)  # type: ignore[arg-type]


async def load(
    conn: AsyncConnection, key: Key, start_year: int, end_year: int,
) -> tuple[dict[date, DayValues], float | None]:
    """The archived days of [start_year, end_year] and the newest known reference elevation."""
    rows = (await conn.execute(text(
        f"SELECT year, {', '.join(COLUMNS)}, ref_elevation_m FROM internal.weather_archive "
        "WHERE grid_bucket = :b AND tz = :tz AND year BETWEEN :s AND :e ORDER BY year"
    ), {"b": key[0], "tz": key[1], "s": start_year, "e": end_year})).all()
    by_day: dict[date, DayValues] = {}
    elevation: float | None = None
    for row in rows:
        first = date(int(row[0]), 1, 1)
        t, n, p, s, w, g = (list(a) for a in row[1:7])
        for i in range(days_in_year(int(row[0]))):
            by_day[first + timedelta(i)] = (_f(t[i]), _f(n[i]), _f(p[i]), _f(s[i]), _f(w[i]), _f(g[i]))
        if row[7] is not None:
            elevation = float(row[7])
    return by_day, elevation
