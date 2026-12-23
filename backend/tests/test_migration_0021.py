import asyncpg
import pytest
from alembic import command

from tests.pgtest import migrated_db, requires_pg, run_sql
from tests.test_migrations import _alembic_cfg

pytestmark = requires_pg
PIN = "0021_weather_archive"


def _row(year: int = 2024, days: int = 366, **over: str) -> str:
    arr = f"array_fill(1.5::real, ARRAY[{days}])"
    cols = {"grid_bucket": "1", "tz": "'America/Denver'", "year": str(year), "tmax": arr, "tmin": arr,
            "precip_mm": arr, "snowfall_cm": arr, "wind_max_ms": arr, "gust_max_ms": arr, "origin": "'bought'",
            "model": "'era5_seamless'"}
    cols.update(over)
    return f"INSERT INTO internal.weather_archive ({', '.join(cols)}) VALUES ({', '.join(cols.values())})"


def test_0021_checks():
    with migrated_db(revision=PIN) as name:
        run_sql(name, _row())
        run_sql(name, _row(year=2025, days=365))
        run_sql(name, _row(year=2023, days=365, tmax="ARRAY[NULL]::real[] || array_fill(2::real, ARRAY[364])"))
        for bad in ({"year": "2026", "days": 366}, {"year": "2028", "days": 365}, {"origin": "'forecast'"},
                    {"tz": "''"}, {"year": "1939", "days": 365},
                    {"tmin": "array_fill(1::real, ARRAY[2, 183])"}, {"gust_max_ms": "array_fill(1::real, ARRAY[365])"}):
            year = int(bad.pop("year", 2020))
            days = int(bad.pop("days", 366))
            with pytest.raises(asyncpg.CheckViolationError):
                run_sql(name, _row(year=year, days=days, **bad))


def test_0021_one_row_per_series_year():
    with migrated_db(revision=PIN) as name:
        run_sql(name, _row())
        with pytest.raises(asyncpg.UniqueViolationError):
            run_sql(name, _row(origin="'derived'"))


def test_0021_models_match_at_head():
    with migrated_db() as name:
        command.check(_alembic_cfg(name))


def test_0021_downgrade_refuses_while_rows_exist():
    with migrated_db(revision=PIN) as name:
        run_sql(name, _row())
        with pytest.raises(RuntimeError, match="refusing to downgrade 0021"):
            command.downgrade(_alembic_cfg(name), "0020_accident_coord_source")
        run_sql(name, "DELETE FROM internal.weather_archive")
        command.downgrade(_alembic_cfg(name), "0020_accident_coord_source")
