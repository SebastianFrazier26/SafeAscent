"""Daily scores end to end on a throwaway migrated database (spec 2026-12-22): migration 0018's checks,
the nightly run against an httpx.MockTransport (never Open-Meteo), publication and fallback, and the API
reading day rows."""

from datetime import date, timedelta

import asyncpg
import httpx
import pytest

from app.pipelines.forecast import ForecastClient, UnitBucket
from tests.conftest import scores_seed_sql
from tests.pgtest import fetch, migrated_db, requires_pg, run_on_engine, run_sql
from tests.test_migration_0012 import SEED

pytestmark = requires_pg
D0 = date(2026, 7, 4)
BUCKET = 4023947
FEATURES = f"""
INSERT INTO feature_points (point_key, lat, lon, grid_bucket, h3_r5, h3_r7, tz, feature_version) VALUES
  ('40.20000:-105.30000', 40.2, -105.3, {BUCKET}, 'h5', 'h7', 'America/Denver', 'fv');
INSERT INTO route_static_features (route_id, source, point_key, grid_bucket, coord_precision, feature_version)
SELECT route_id, 'mp', '40.20000:-105.30000', {BUCKET}, 'own', 'fv' FROM canonical_routes;
"""


def _seed():
    return SEED + scores_seed_sql("active") + FEATURES


# The cell's own climatology for every day of the year: a wet day is >= its p90 (5 mm here).
CLIMATOLOGY = f"""
INSERT INTO cell_climatology (grid_bucket, doy, tmax_p90, tmin_p10, precip_p90, gust_p90, n_years,
  period_start_year, period_end_year, climatology_version)
SELECT {BUCKET}, d, 30, -5, 5, 20, 30, 1991, 2020, 'test' FROM generate_series(1, 366) AS d;
"""
# A fitted, active conditions model that adopted wet rock (as the estimator would write it).
CONDITIONS = """
INSERT INTO model.condition_models (version, status, activated_at, data_hash, n_cases, n_cases_likely, likely_weight,
  alpha, min_exposed_cases, definitions, validation, cm_cap_rock_family, cm_cap_mountain)
VALUES ('cm-test', 'active', now(), 'h', 1500, 150, 0.75, 0.05, 100, '{}', '{}', 1.5, 1);
INSERT INTO model.condition_factors (version, factor, family, beta, se, rr, ci_lo, ci_hi, p_value, p_holm,
  beta_exact_only, n_strata, n_exposed_cases, adopted, multiplier, reason) VALUES
  ('cm-test', 'wet_rock', 'rock_family', 0.405, 0.1, 1.5, 1.2, 1.9, 0.0001, 0.001, 0.4, 1400, 220, true, 1.5,
   'adopted'),
  ('cm-test', 'wind', 'rock_family', 0.05, 0.1, 1.05, 0.86, 1.28, 0.6, 1.0, 0.04, 1400, 180, false, NULL,
   'not significant after Holm');
"""


def _body(params, wet_day=None):
    start, end = date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    n = len(days)
    return {"latitude": 40.2, "longitude": -105.3, "elevation": 2100.0, "timezone": params["timezone"], "daily": {
        "time": [d.isoformat() for d in days], "temperature_2m_max": [24.0] * n, "temperature_2m_min": [10.0] * n,
        "precipitation_sum": [12.0 if d == wet_day else 0.0 for d in days], "snowfall_sum": [0.0] * n,
        "wind_speed_10m_max": [3.0] * n, "wind_gusts_10m_max": [6.0] * n,
        "rain_sum": [12.0 if d == wet_day else 0.0 for d in days],
        "weather_code": [61 if d == wet_day else 1 for d in days], "precipitation_probability_max": [None] * n}}


def _client(fail=False, wet_day=None, log=None):
    def handler(request):
        if log is not None:
            log.append(request.url.host)
        if fail:
            return httpx.Response(500, json={})
        return httpx.Response(200, json=_body(dict(request.url.params), wet_day))

    async def nosleep(_):
        return None

    return ForecastClient("k", transport=httpx.MockTransport(handler), sleep=nosleep, max_retries=0)


def _run(name, client, *, rules=True, d0=D0, night_cap=30_000, paid=None, free_day=9_000, free_month=270_000):
    from app.tasks.daily_scores import Caps, Clients, run_daily

    async def go(engine):
        async def nosleep(_):
            return None
        try:
            return await run_daily(engine, Clients(free=client, paid=paid), d0=d0, rules_enabled=rules,
                                   bucket=UnitBucket(400, sleep=nosleep),
                                   caps=Caps(night=night_cap, paid_month=900_000, free_day=free_day,
                                             free_month=free_month), archive_days=14)
        finally:
            await client.aclose()
            if paid is not None:
                await paid.aclose()

    return run_on_engine(name, go)


def test_0018_checks_refuse_bad_rows():
    with migrated_db(seed_sql=_seed()) as name:
        run_sql(name, "INSERT INTO model.daily_runs (run_date, model_version, rules_version, cm_enabled, status) "
                      "VALUES ('2026-07-04', 'eb_v1-t22-fixture', 'r', true, 'running')")
        ok = ("INSERT INTO model.route_daily_scores (run_id, score_date, route_id, lead_day, cm, cm_lo, cm_hi, "
              "cm_source, rule_mask, percentile, pct_q05, pct_q95) VALUES (1, '2026-07-04', 900000001, {lead}, {cm}, "
              "'{src}', {mask}, {pct})")
        good = dict(lead=0, cm="1.2, 1.1, 1.3", src="rules", mask=1, pct="50, 40, 60")
        run_sql(name, ok.format(**good))
        bad = [{"lead": 7}, {"cm": "1.2, 0.9, 1.3"}, {"cm": "1.2, 1.3, 1.25"}, {"pct": "50, 55, 60"},
               {"src": "disabled"}, {"src": "nope"}, {"cm": "'NaN', 1.1, 1.3"}, {"pct": "50, 40, 101"}]
        for i, over in enumerate(bad):
            row = {**good, **over}
            with pytest.raises((asyncpg.CheckViolationError, asyncpg.InvalidTextRepresentationError)):
                run_sql(name, ok.format(**row).replace("'2026-07-04'", f"'2026-07-{5 + i:02d}'"))
        with pytest.raises(asyncpg.CheckViolationError):
            run_sql(name, "UPDATE model.daily_runs SET status = 'published'")  # finished_at must be set


def _seed_fitted():
    return _seed() + CLIMATOLOGY + CONDITIONS


def test_0018_conditions_and_weekly_checks():
    with migrated_db(seed_sql=_seed_fitted()) as name:
        bad_factor = ("INSERT INTO model.condition_factors (version, factor, family, rr, ci_lo, ci_hi, n_strata, "
                      "n_exposed_cases, adopted, multiplier, reason) VALUES ('cm-test', 'x{i}', 'rock_family', {rr}, "
                      "{lo}, 2, 1, 1, {adopted}, {mult}, 'r')")
        for i, (rr, lo, adopted, mult) in enumerate([(1.5, 0.9, "true", 1.5), (0.8, 0.7, "true", 1.2),
                                                     (1.5, 1.2, "true", "NULL"), (1.5, 1.2, "false", 1.5),
                                                     (4.0, 3.5, "true", 4.0)]):
            with pytest.raises(asyncpg.CheckViolationError):
                run_sql(name, bad_factor.format(i=i, rr=rr, lo=lo, adopted=adopted, mult=mult))
        with pytest.raises(asyncpg.UniqueViolationError):  # one active conditions model
            run_sql(name, "INSERT INTO model.condition_models (version, status, activated_at, data_hash, n_cases, "
                          "n_cases_likely, likely_weight, alpha, min_exposed_cases, definitions, validation) VALUES "
                          "('cm-2', 'active', now(), 'h', 1, 0, 0.5, 0.05, 100, '{}', '{}')")
        weekly = ("INSERT INTO model.route_weekly_scores (week_start, route_id, model_version, n_days, percentile, "
                  "pct_q05, pct_q95, cm_mean, cm_max, rule_mask) VALUES ('{ws}', 900000001, 'eb_v1-t22-fixture', 7, "
                  "50, 40, 60, 1, 1.2, 0)")
        run_sql(name, weekly.format(ws="2026-07-06"))
        with pytest.raises(asyncpg.CheckViolationError):  # weeks start on Monday
            run_sql(name, weekly.format(ws="2026-07-07"))


def test_fitted_factor_raises_the_wet_day_and_nothing_else():
    with migrated_db(seed_sql=_seed_fitted()) as name:
        wet = D0 + timedelta(days=2)
        out = _run(name, _client(wet_day=wet))
        assert out["ok"] and out["cm_version"] == "cm-test" and out["factors_adopted"] == 1 and out["tier"] == "free"
        assert out["rows"] == 2 * 7 and out["cells"] == 1 and out["units"] == 1
        assert fetch(name, "SELECT status, rules_version, tier, units_spent FROM model.daily_runs") == \
            [("published", "cm-test", "free", 1.0)]
        rows = fetch(name, "SELECT score_date, lead_day, cm, cm_lo, cm_hi, cm_source, rule_mask "
                           "FROM model.route_daily_scores WHERE route_id = 900000001 ORDER BY score_date")
        by_day = {r[0]: r for r in rows}
        assert by_day[wet][2:] == (pytest.approx(1.5), pytest.approx(1.2), pytest.approx(1.9), "rules", 1)
        assert by_day[D0][2:] == (1.0, 1.0, 1.0, "rules", 0)  # day 0, dry: nothing can be added
        # Later dry days: wet rock may still happen, so only the upper bound carries it (its fitted CI top).
        assert by_day[D0 + timedelta(days=1)][2:5] == (1.0, 1.0, pytest.approx(1.9))
        # The unadopted wind factor never enters anything.
        assert fetch(name, "SELECT count(*) FROM model.route_daily_scores WHERE rule_mask NOT IN (0, 1)") == [(0,)]
        assert fetch(name, "SELECT count(*), max(elevation_m) FROM forecast_cell_extras") == [(8, 2100.0)]


def test_lapse_uses_the_training_elevation_reference():
    # Freeze-thaw (mountain) needs the route-elevation temperature: a forecast of 4/1 °C at a 2000 m cell is
    # -0.55/-3.55 °C at a 2700 m route (no thaw) and 2.05/-0.95 °C at 2300 m (thaw). The cell elevation is
    # cell_climate_normals.ref_elevation_m, as in training, not the forecast response's 2100 m.
    seed = (_seed() + CLIMATOLOGY + """
INSERT INTO model.condition_models (version, status, activated_at, data_hash, n_cases, n_cases_likely, likely_weight,
  alpha, min_exposed_cases, definitions, validation, cm_cap_rock_family, cm_cap_mountain)
VALUES ('cm-m', 'active', now(), 'h', 1500, 150, 0.75, 0.05, 100, '{}', '{}', 1, 1.4);
INSERT INTO model.condition_factors (version, factor, family, rr, ci_lo, ci_hi, n_strata, n_exposed_cases, adopted,
  multiplier, reason) VALUES ('cm-m', 'freeze_thaw', 'mountain', 1.4, 1.2, 1.7, 900, 150, true, 1.4, 'adopted');
UPDATE canonical_routes SET type_group = 'alpine';
UPDATE model.route_scores SET type_group = 'alpine';
INSERT INTO cell_climate_normals (grid_bucket, month, n_years, period_start_year, period_end_year, source,
  normals_version, ref_elevation_m) VALUES (""" + str(BUCKET) + """, 7, 10, 2016, 2025, 'open_meteo_era5_seamless',
  'n', 2000);
UPDATE route_static_features SET elevation_m = CASE route_id WHEN 900000001 THEN 2700 ELSE 2300 END;
""")

    def cold_client():
        def handler(request):
            body = _body(dict(request.url.params))
            n = len(body["daily"]["time"])
            body["daily"]["temperature_2m_max"], body["daily"]["temperature_2m_min"] = [4.0] * n, [1.0] * n
            return httpx.Response(200, json=body)

        async def nosleep(_):
            return None

        return ForecastClient("k", transport=httpx.MockTransport(handler), sleep=nosleep, max_retries=0)

    with migrated_db(seed_sql=seed) as name:
        assert _run(name, cold_client())["ok"]
        assert fetch(name, "SELECT route_id, cm FROM model.route_daily_scores WHERE lead_day = 0 ORDER BY 1") == \
            [(900000001, 1.0), (900000002, pytest.approx(1.4))]


def test_data_cap_from_the_active_model_bounds_cm():
    # The same wet day, with the active model's rock cap lowered to 1.2: CM stops at the data cap.
    with migrated_db(seed_sql=_seed_fitted() + "UPDATE model.condition_models SET cm_cap_rock_family = 1.2;") as name:
        wet = D0 + timedelta(days=2)
        assert _run(name, _client(wet_day=wet))["ok"]
        assert fetch(name, f"SELECT DISTINCT cm FROM model.route_daily_scores WHERE score_date = '{wet}'") == \
            [(pytest.approx(1.2),)]
        with pytest.raises(asyncpg.CheckViolationError):
            run_sql(name, "UPDATE model.condition_models SET cm_cap_mountain = 3.5")


def test_no_active_conditions_model_keeps_cm_one():
    with migrated_db(seed_sql=_seed() + CLIMATOLOGY) as name:
        out = _run(name, _client(wet_day=D0))
        assert out["ok"] and out["cm_version"] is None
        assert fetch(name, "SELECT DISTINCT cm, cm_hi, cm_source FROM model.route_daily_scores") == \
            [(1.0, 1.0, "no_model")]


def test_rerun_supersedes_and_disabled_rules_store_cm_one():
    with migrated_db(seed_sql=_seed_fitted()) as name:
        assert _run(name, _client(wet_day=D0))["ok"]
        assert _run(name, _client(wet_day=D0), rules=False)["ok"]
        assert fetch(name, "SELECT run_id, status FROM model.daily_runs ORDER BY run_id") == \
            [(1, "superseded"), (2, "published")]
        assert fetch(name, "SELECT DISTINCT run_id, cm, cm_source FROM model.route_daily_scores") == \
            [(2, 1.0, "disabled")]


def test_failed_fetch_with_a_fitted_model_is_not_published():
    with migrated_db(seed_sql=_seed_fitted()) as name:
        out = _run(name, _client(fail=True))
        assert not out["ok"] and out["cells_ok"] == 0
        assert fetch(name, "SELECT status FROM model.daily_runs") == [("failed",)]
        assert fetch(name, "SELECT count(*) FROM model.route_daily_scores") == [(0,)]


def test_free_tier_full_falls_back_to_paid_then_refuses():
    with migrated_db(seed_sql=_seed_fitted()) as name:
        free_log, paid_log = [], []
        out = _run(name, _client(log=free_log), free_day=0, paid=_client(log=paid_log))
        assert out["ok"] and out["tier"] == "paid" and paid_log and not free_log
        out = _run(name, _client(), free_day=0, night_cap=30_000)
        assert not out["ok"] and out["reason"] == "budget" and "no paid key" in out["detail"]
        out = _run(name, _client(), night_cap=0)
        assert not out["ok"] and out["reason"] == "budget"
        assert fetch(name, "SELECT count(*) FROM model.daily_runs WHERE status = 'failed' AND units_spent = 0") == [(2,)]


def test_monthly_caps_hold_after_the_daily_prune():
    # Run rows are the spend ledger: pruning old daily rows must not forget what this month already spent.
    with migrated_db(seed_sql=_seed_fitted()) as name:
        for i in range(17):  # 1 unit a night; the free month cap is 16
            out = _run(name, _client(), d0=date(2026, 7, 1) + timedelta(days=i), free_month=16)
            assert out["ok"] is (i < 16), (i, out)
        assert "no paid key" in out["detail"]
        assert fetch(name, "SELECT count(*), sum(units_spent) FROM model.daily_runs WHERE status = 'published'") == \
            [(16, 16.0)]
        assert fetch(name, "SELECT min(r.run_date) FROM model.route_daily_scores d JOIN model.daily_runs r "
                           "USING (run_id)")[0][0] >= date(2026, 7, 2)  # daily rows pruned, runs kept
        # A new month starts a new free budget: July 31 is refused, August 1 gets the free tier again.
        assert _run(name, _client(), d0=date(2026, 7, 31), free_month=16)["reason"] == "budget"
        from tests.pgtest import run_sql
        cols = ("model_version, route_id, type_group, area_id, insufficient, insufficient_reason, rr_mean, rr_q05, "
                "rr_q95, percentile, pct_q05, pct_q95, conf_level, n_eff_geo, n_eff_feature, per10k_mean, per10k_q05, "
                "per10k_q95, per10k_reason")
        run_sql(name, f"INSERT INTO model.route_scores (month, {cols}) SELECT 8, {cols} FROM model.route_scores "
                      "WHERE month = 7")
        out = _run(name, _client(), d0=date(2026, 8, 1), free_month=16)
        assert out["ok"] and out["tier"] == "free" and out["units"] == 1


def test_weekly_compression_then_prune():
    with migrated_db(seed_sql=_seed_fitted()) as name:
        monday = date(2026, 7, 6)
        wet = monday + timedelta(days=2)
        for i in range(16):  # through Tuesday of the third week
            assert _run(name, _client(wet_day=wet), d0=monday + timedelta(days=i))["ok"]
        weeks = fetch(name, "SELECT week_start, route_id, n_days, cm_max, rule_mask FROM model.route_weekly_scores "
                            "WHERE route_id = 900000001 ORDER BY week_start")
        assert weeks == [(monday, 900000001, 7, pytest.approx(1.5), 1),
                         (monday + timedelta(days=7), 900000001, 7, 1.0, 0)]
        # Re-running a week adds nothing.
        assert _run(name, _client(), d0=monday + timedelta(days=15))["weekly_rows"] == 0
        # Daily rows older than the 14-day archive are gone; the weekly rows stay.
        assert fetch(name, "SELECT min(score_date) FROM model.route_daily_scores")[0][0] >= \
            monday + timedelta(days=15 - 14)
        assert fetch(name, "SELECT count(*) FROM model.route_weekly_scores") == [(4,)]


def test_prune_keeps_two_runs_whole_and_lead_zero_after():
    with migrated_db(seed_sql=_seed()) as name:
        for i in range(4):
            assert _run(name, _client(), d0=D0 + timedelta(days=i))["ok"]
        per_run = fetch(name, "SELECT run_id, count(*), max(lead_day) FROM model.route_daily_scores GROUP BY 1 "
                              "ORDER BY 1")
        assert per_run == [(1, 2, 0), (2, 2, 0), (3, 14, 6), (4, 14, 6)]


def test_no_active_version_runs_nothing():
    with migrated_db(seed_sql=SEED + scores_seed_sql("candidate") + FEATURES) as name:
        assert _run(name, _client()) == {"ok": False, "reason": "no_active_version"}
        assert fetch(name, "SELECT count(*) FROM model.daily_runs") == [(0,)]


def test_lock_held_elsewhere_skips():
    from sqlalchemy import text

    from app.tasks.daily_scores import LOCK_KEY, Caps, Clients, run_daily

    with migrated_db(seed_sql=_seed()) as name:
        async def go(engine):
            async with engine.connect() as other:
                await other.execute(text("SELECT pg_advisory_lock(:k)"), {"k": LOCK_KEY})
                await other.commit()
                c = _client()
                try:
                    return await run_daily(engine, Clients(c, None), d0=D0, rules_enabled=True,
                                           bucket=UnitBucket(400), caps=Caps(1, 1, 1, 1), archive_days=14)
                finally:
                    await c.aclose()

        assert run_on_engine(name, go)["skipped"]


@pytest.fixture
def seeded_daily(scores_redis):
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.db.session import get_db
    from app.main import app
    from tests.pgtest import sa_url

    with migrated_db(seed_sql=_seed_fitted()) as name:
        assert _run(name, _client(wet_day=D0 + timedelta(days=1)))["ok"]
        url = sa_url(name)

        async def override():
            engine = create_async_engine(url, poolclass=NullPool)
            try:
                async with AsyncSession(engine) as session:
                    yield session
            finally:
                await engine.dispose()

        app.dependency_overrides[get_db] = override
        try:
            yield name
        finally:
            app.dependency_overrides.pop(get_db, None)


def test_api_serves_the_day_row_and_falls_back_to_the_month(test_client, seeded_daily):
    url = "/api/v1/mp-routes/900000001/safety"
    wet = test_client.post(url, params={"target_date": (D0 + timedelta(days=1)).isoformat()}).json()
    calm = test_client.post(url, params={"target_date": D0.isoformat()}).json()
    assert wet["score_basis"] == calm["score_basis"] == "daily" and "Daily score" in wet["score_basis_note"]
    assert wet["lead_day"] == 1 and wet["forecast_confidence"] == "high" and wet["conditions"] == ["wet_rock"]
    assert wet["conditions_multiplier"] == 1.5
    assert calm["conditions"] == [] and calm["conditions_multiplier"] == 1.0
    lo, hi = wet["score_range"]
    assert lo <= wet["risk_score"] <= hi
    # Past the run's 7 days, the July month row is served as it is, labelled monthly.
    later = test_client.post(url, params={"target_date": (D0 + timedelta(days=10)).isoformat()}).json()
    assert later["score_basis"] == "monthly" and later["risk_score"] == 40.0 and later.get("lead_day") is None
    assert later["score_basis_note"].startswith("Monthly average")
    gray = test_client.post("/api/v1/mp-routes/900000003/safety", params={"target_date": D0.isoformat()}).json()
    assert gray["data_status"] == "insufficient_data" and gray["score_basis"] == "monthly"


def test_uncalibrated_weather_is_shown_but_left_out_of_the_word(test_client, seeded_daily):
    # The conditions model has no calibrated weather cut-points yet (NULL): the weather component is shown in
    # the breakdown, marked not calibrated, and does not lower the word (no borrowed numbers).
    url = "/api/v1/mp-routes/900000001/risk-breakdown"
    wet = test_client.get(url, params={"target_date": (D0 + timedelta(days=1)).isoformat()}).json()
    assert wet["confidence"] == "high"  # data high, day 1 high, weather not counted
    comp = wet["confidence_components"]
    assert comp["data"]["level"] == "high" and comp["data"]["evidence"] == {"geo": 3.5, "similar": 6.0}
    assert comp["days_ahead"] == {"lead_day": 1, "level": "high"}
    w = comp["weather"]
    assert w["level"] is None and w["calibrated"] is False and w["source"] == "rules"
    assert w["factors"] == ["wet_rock"] and w["range"] == [1.2, 1.9] and w["multiplier"] == 1.5
    monthly = test_client.get(url, params={"target_date": (D0 + timedelta(days=10)).isoformat()}).json()
    assert monthly["confidence_components"]["weather"] is None and monthly["confidence_components"]["days_ahead"] \
        is None


def test_calibrated_weather_word_joins_the_lowest(test_client, seeded_daily):
    from tests.pgtest import run_sql

    # Calibrated weather cut-points on the conditions model the run used (not the RR width cut-points).
    run_sql(seeded_daily, "UPDATE model.condition_models SET weather_conf_high = 1.5, weather_conf_medium = 3.0")
    url = "/api/v1/mp-routes/900000001/risk-breakdown"
    wet = test_client.get(url, params={"target_date": (D0 + timedelta(days=1)).isoformat()}).json()
    # Weather medium (range 1.2-1.9, ratio 1.58 > 1.5): the word drops to medium.
    assert wet["confidence"] == "medium"
    assert wet["confidence_components"]["weather"]["level"] == "medium"
    assert wet["confidence_components"]["weather"]["calibrated"] is True
    calm = test_client.get(url, params={"target_date": D0.isoformat()}).json()
    assert calm["confidence"] == "high" and calm["confidence_components"]["weather"]["level"] == "high"
    # The safety endpoint shows only the word.
    safety = test_client.post("/api/v1/mp-routes/900000001/safety",
                              params={"target_date": (D0 + timedelta(days=1)).isoformat()}).json()
    assert safety["confidence"] == "medium" and "confidence_components" not in safety
    with pytest.raises(asyncpg.CheckViolationError):  # cut-points ordered and >= 1
        run_sql(seeded_daily, "UPDATE model.condition_models SET weather_conf_high = 4, weather_conf_medium = 3")


def test_map_and_forecast_read_day_rows(test_client, seeded_daily, monkeypatch):
    body = test_client.get("/api/v1/mp-routes/map-with-safety",
                           params={"target_date": (D0 + timedelta(days=6)).isoformat(), "season": "rock"}).json()
    by_id = {r["mp_route_id"]: r["safety"] for r in body["routes"]}
    assert by_id[900000001]["score_basis"] == "daily" and by_id[900000001]["lead_day"] == 6
    assert by_id[900000001]["forecast_confidence"] == "low" and by_id[900000001]["confidence"] == "low"
    assert by_id[900000003]["data_status"] == "insufficient_data"

    from app.services import weather_service
    monkeypatch.setattr(weather_service, "fetch_current_weather_pattern", lambda **_: None)
    monkeypatch.setattr("app.services.elevation_service.fetch_elevation", lambda *_: None)
    fc = test_client.get("/api/v1/mp-routes/900000001/forecast", params={"start_date": D0.isoformat()}).json()
    days = fc["forecast_days"]
    assert [d["lead_day"] for d in days] == list(range(7)) and {d["score_basis"] for d in days} == {"daily"}
    assert days[1]["conditions"] == ["wet_rock"] and days[1]["risk_score"] >= days[0]["risk_score"]


def test_compact_map_cache_misses_when_a_new_run_publishes(test_client, seeded_daily):
    from app.services import map_payload

    map_payload.cache.clear()
    url = "/api/v1/mp-routes/map-with-safety/compact"
    params = {"target_date": (D0 + timedelta(days=1)).isoformat(), "season": "rock"}
    first = test_client.get(url, params=params).json()
    compact = next(x for x in first["routes"] if x["mp_route_id"] == 900000001)["safety"]
    full = next(x for x in test_client.get("/api/v1/mp-routes/map-with-safety", params=params).json()["routes"]
                if x["mp_route_id"] == 900000001)["safety"]
    assert compact["score_basis"] == "daily" and compact["risk_score"] == full["risk_score"]
    assert compact["confidence"] == full["confidence"]
    assert _run(seeded_daily, _client())["ok"]  # same date again: a new published run
    test_client.get(url, params=params)
    # Both routes share one cell, so their ranks (and the body) can match; the key must still differ.
    assert sorted(k.daily_run_id for k in map_payload.cache._entries) == [1, 2]
    map_payload.cache.clear()
