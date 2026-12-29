"""conditions_store on a throwaway migrated database (review of #71): the dataset reader's joins, the strata
it builds, writing an estimate, activation (and its refusal rolling back), and the forecast-vs-ERA5 check."""

from datetime import date, timedelta

import numpy as np
import pytest

from app.ml.conditions_model import ConditionsConfig, ConditionsEstimate, FactorResult
from app.ml.conditions_store import (ActivationRefused, activate, build_dataset, calibration, load_active, read_cases,
                                     write_estimate)
from tests.conftest import scores_seed_sql
from tests.pgtest import fetch, migrated_db, requires_pg, run_on_conn
from tests.test_daily_scores_db import BUCKET, CLIMATOLOGY, FEATURES
from tests.test_migration_0012 import SEED

pytestmark = requires_pg
TZ = "America/Denver"
CASE_DAYS = [date(2015, 7, 14), date(2016, 8, 9), date(2018, 3, 6)]  # 2018-03-06: a non-leap March day
ACCIDENTS = "INSERT INTO accidents (accident_id, source, source_id, date, date_precision, is_canonical, activity_class, " \
            "country, latitude, longitude, geocode_precision, tz, mp_route_id) VALUES " + ", ".join(
                f"({900000700 + i}, 'AAC', 'T-{i}', '{d}', 'day', true, 'climbing', 'US', 40.2, -105.3, 'exact', "
                f"'{TZ}', 900000001)" for i, d in enumerate(CASE_DAYS)) + ";"
NORMALS = "INSERT INTO cell_climate_normals (grid_bucket, month, n_years, period_start_year, period_end_year, " \
          "source, normals_version, ref_elevation_m) SELECT " + str(BUCKET) + \
          ", m, 10, 2016, 2025, 'open_meteo_era5_seamless', 'n', 2000 FROM generate_series(1, 12) AS m;"


def _era5(days, wet):
    rows = ", ".join(f"({BUCKET}, '{TZ}', '{d}', 20, 8, {12 if d in wet else 0}, 0, 5, 9, false, 'era5', false, "
                     f"'open_meteo_archive')" for d in sorted(days))
    return ("INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, tmin, precip_mm, snowfall_cm, wind_max_ms, "
            "gust_max_ms, freeze_thaw, record_kind, is_forecast, source) VALUES " + rows + ";")


def _all_days():
    out = set()
    for d in CASE_DAYS:
        start = date(d.year - 9, 1, 1)
        out.update(start + timedelta(days=i) for i in range((date(d.year + 9, 12, 31) - start).days + 1))
    return out


def _seed(wet):
    return (SEED + scores_seed_sql("active") + FEATURES + CLIMATOLOGY + NORMALS + ACCIDENTS
            + "UPDATE route_static_features SET elevation_m = 2650;" + _era5(_all_days(), wet))


def test_reader_builds_standard_strata_with_lapse_and_calendar_doy():
    with migrated_db(seed_sql=_seed(wet=set(CASE_DAYS))) as name:
        async def go(conn):
            cases, cell_of = await read_cases(conn, frozenset({900000702}))
            ds = await build_dataset(conn, frozenset({900000702}), ConditionsConfig())
            return cases, cell_of, ds

        cases, cell_of, ds = run_on_conn(name, go)
        assert [(c.case_id, c.group, c.family, c.likely) for c in cases] == [
            (900000700, "trad", "rock_family", False), (900000701, "trad", "rock_family", False),
            (900000702, "trad", "rock_family", True)]
        assert cases[0].delta_m == pytest.approx(650.0) and cell_of[900000700] == (BUCKET, TZ)
        strata = ds.primary["rock_family"]
        assert len(strata) == 3 and ds.n_cases == 3 and ds.n_likely == 1
        # Same weekday, same month and year: 3 or 4 referents; the case day is the only wet one.
        assert all(s.X.shape[0] in (4, 5) for s in strata)
        assert all(s.X[0, 0] == 1.0 and s.X[1:, 0].sum() == 0 for s in strata)
        assert [s.weight for s in strata] == [1.0, 1.0, 1.0]  # owner ruling 2026-12-23: likely dates count as 1
        assert all(s.X.shape[0] > 10 for s in ds.sensitivity["referents_cross_year"]["rock_family"])


def test_write_estimate_activate_and_refusal_rolls_back():
    est = ConditionsEstimate([
        FactorResult("wet_rock", "rock_family", float(np.log(1.6)), 0.1, 0.0001, 1400, 220, beta_exact_only=0.4,
                     p_holm=0.001, adopted=True, reason="adopted"),
        FactorResult("wind", "rock_family", 0.05, 0.1, 0.6, 1400, 180, p_holm=1.0, reason="not significant")],
        validation={"rock_family": {"holdout_passed": True}}, caps={"rock_family": 1.6, "mountain": 1.0})
    with migrated_db(seed_sql=SEED + scores_seed_sql("active")) as name:
        async def write(conn):
            for v in ("cm-a", "cm-b"):
                await write_estimate(conn, v, est, hash_="h", n=1500, n_likely=150, config=ConditionsConfig())
            await activate(conn, "cm-a")
            return await load_active(conn)

        version, adopted, caps = run_on_conn(name, write)
        assert version == "cm-a" and set(adopted) == {("wet_rock", "rock_family")}
        assert caps == {"rock_family": pytest.approx(1.6), "mountain": 1.0}
        assert adopted[("wet_rock", "rock_family")].multiplier == pytest.approx(1.6)

        async def refuse(conn):
            await activate(conn, "cm-nope")

        with pytest.raises(ActivationRefused):
            run_on_conn(name, refuse)
        # The failed activation rolled back: the live model is still active.
        assert fetch(name, "SELECT version, status FROM model.condition_models ORDER BY version") == \
            [("cm-a", "active"), ("cm-b", "candidate")]

        async def switch(conn):
            await activate(conn, "cm-b")

        run_on_conn(name, switch)
        assert fetch(name, "SELECT version, status FROM model.condition_models ORDER BY version") == \
            [("cm-a", "retired"), ("cm-b", "active")]
        assert fetch(name, "SELECT definitions->'config'->>'likely_weight' FROM model.condition_models "
                           "WHERE version = 'cm-b'") == [("1.0",)]


def test_calibration_compares_forecast_and_era5_frequencies():
    with migrated_db(seed_sql=_seed(wet=set(CASE_DAYS))) as name:
        fc = ", ".join(f"({BUCKET}, '{TZ}', '{date(2030, 7, d)}', 20, 8, {12 if d % 2 else 0}, 0, 5, 9, false, "
                       f"'forecast', true, 'open_meteo_forecast')" for d in range(1, 11))
        from tests.pgtest import run_sql
        run_sql(name, "INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, tmin, precip_mm, snowfall_cm, "
                      "wind_max_ms, gust_max_ms, freeze_thaw, record_kind, is_forecast, source) VALUES " + fc)

        async def go(conn):
            return await calibration(conn, date(2030, 7, 1))

        out = run_on_conn(name, go)
        assert out["wet_rock"]["forecast_share"] == pytest.approx(0.5) and out["wet_rock"]["n_forecast"] == 10
        assert out["wet_rock"]["era5_share"] < 0.05 and out["wet_rock"]["n_era5"] > 100
