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


def _body(params, thunder_day=None):
    start, end = date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    n = len(days)
    return {"latitude": 40.2, "longitude": -105.3, "timezone": params["timezone"], "daily": {
        "time": [d.isoformat() for d in days], "temperature_2m_max": [24.0] * n, "temperature_2m_min": [10.0] * n,
        "precipitation_sum": [0.0] * n, "snowfall_sum": [0.0] * n, "wind_speed_10m_max": [3.0] * n,
        "wind_gusts_10m_max": [6.0] * n, "rain_sum": [0.0] * n,
        "weather_code": [95 if d == thunder_day else 1 for d in days], "precipitation_probability_max": [None] * n}}


def _client(fail=False, thunder_day=None):
    def handler(request):
        if fail:
            return httpx.Response(500, json={})
        return httpx.Response(200, json=_body(dict(request.url.params), thunder_day))

    async def nosleep(_):
        return None

    return ForecastClient("k", transport=httpx.MockTransport(handler), sleep=nosleep, max_retries=0)


def _run(name, client, *, rules=True, d0=D0, month_cap=900_000, night_cap=30_000):
    from app.tasks.daily_scores import run_daily

    async def go(engine):
        async def nosleep(_):
            return None
        try:
            return await run_daily(engine, client, d0=d0, rules_enabled=rules, bucket=UnitBucket(400, sleep=nosleep),
                                   month_cap=month_cap, night_cap=night_cap, archive_days=14)
        finally:
            await client.aclose()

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


def test_nightly_run_publishes_rules_rows_and_stores_the_forecast():
    with migrated_db(seed_sql=_seed()) as name:
        thunder = D0 + timedelta(days=2)
        out = _run(name, _client(thunder_day=thunder))
        assert out["ok"] and out["cells"] == 1 and out["cells_ok"] == 1 and out["units"] == 1
        assert out["rows"] == 2 * 7  # two sufficient July routes; the insufficient one gets no day row
        runs = fetch(name, "SELECT status, cm_enabled, rules_version, units_spent FROM model.daily_runs")
        assert runs == [("published", True, "rules-v1-proposal", 1.0)]
        rows = fetch(name, "SELECT score_date, lead_day, cm, cm_source, rule_mask FROM model.route_daily_scores "
                           "WHERE route_id = 900000001 ORDER BY score_date")
        assert [r[1] for r in rows] == list(range(7)) and {r[3] for r in rows} == {"rules"}
        storm = next(r for r in rows if r[0] == thunder)
        assert storm[2] == pytest.approx(1.5 ** 0.9, rel=1e-5) and storm[4] == 1
        assert all(r[2] == 1.0 and r[4] == 0 for r in rows if r[0] != thunder)
        kinds = fetch(name, "SELECT record_kind, count(*) FROM cell_daily_conditions GROUP BY 1 ORDER BY 1")
        assert kinds == [("forecast", 7), ("stopgap", 1)]
        assert fetch(name, "SELECT count(*), count(*) FILTER (WHERE weather_code = 95) FROM forecast_cell_extras") == \
            [(8, 1)]


def test_rerun_supersedes_and_disabled_rules_store_cm_one():
    with migrated_db(seed_sql=_seed()) as name:
        assert _run(name, _client(thunder_day=D0))["ok"]
        assert _run(name, _client(thunder_day=D0), rules=False)["ok"]
        assert fetch(name, "SELECT run_id, status FROM model.daily_runs ORDER BY run_id") == \
            [(1, "superseded"), (2, "published")]
        assert fetch(name, "SELECT DISTINCT run_id, cm, cm_source FROM model.route_daily_scores") == \
            [(2, 1.0, "disabled")]


def test_failed_fetch_with_rules_is_not_published():
    with migrated_db(seed_sql=_seed()) as name:
        out = _run(name, _client(fail=True))
        assert not out["ok"] and out["cells_ok"] == 0
        assert fetch(name, "SELECT status FROM model.daily_runs") == [("failed",)]
        assert fetch(name, "SELECT count(*) FROM model.route_daily_scores") == [(0,)]


def test_budget_guard_fails_before_any_request():
    with migrated_db(seed_sql=_seed()) as name:
        out = _run(name, _client(), night_cap=0)
        assert not out["ok"] and out["reason"] == "budget"
        assert fetch(name, "SELECT status, units_spent FROM model.daily_runs") == [("failed", 0.0)]
        assert fetch(name, "SELECT count(*) FROM cell_daily_conditions") == [(0,)]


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
    from app.tasks.daily_scores import LOCK_KEY

    with migrated_db(seed_sql=_seed()) as name:
        async def go(engine):
            async with engine.connect() as other:
                from sqlalchemy import text
                await other.execute(text("SELECT pg_advisory_lock(:k)"), {"k": LOCK_KEY})
                await other.commit()
                from app.tasks.daily_scores import run_daily

                async def nosleep(_):
                    return None
                c = _client()
                try:
                    return await run_daily(engine, c, d0=D0, rules_enabled=True,
                                           bucket=UnitBucket(400, sleep=nosleep), month_cap=1, night_cap=1,
                                           archive_days=14)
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

    with migrated_db(seed_sql=_seed()) as name:
        assert _run(name, _client(thunder_day=D0 + timedelta(days=1)))["ok"]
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
    storm = test_client.post(url, params={"target_date": (D0 + timedelta(days=1)).isoformat()}).json()
    calm = test_client.post(url, params={"target_date": D0.isoformat()}).json()
    assert storm["score_basis"] == calm["score_basis"] == "daily"
    assert storm["lead_day"] == 1 and storm["forecast_confidence"] == "high" and storm["conditions"] == ["thunderstorm"]
    assert calm["conditions"] == [] and calm["conditions_multiplier"] == 1.0
    lo, hi = storm["score_range"]
    assert lo <= storm["risk_score"] <= hi
    # Past the run's 7 days, the July month row is served as it is, labelled monthly.
    later = test_client.post(url, params={"target_date": (D0 + timedelta(days=10)).isoformat()}).json()
    assert later["score_basis"] == "monthly" and later["risk_score"] == 40.0 and later.get("lead_day") is None
    gray = test_client.post("/api/v1/mp-routes/900000003/safety", params={"target_date": D0.isoformat()}).json()
    assert gray["data_status"] == "insufficient_data" and gray["score_basis"] == "monthly"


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
    assert days[1]["conditions"] == ["thunderstorm"] and days[1]["risk_score"] >= days[0]["risk_score"]


def test_compact_map_cache_misses_when_a_new_run_publishes(test_client, seeded_daily):
    from app.services import map_payload

    map_payload.cache.clear()
    url = "/api/v1/mp-routes/map-with-safety/compact"
    params = {"target_date": (D0 + timedelta(days=1)).isoformat(), "season": "rock"}
    first = test_client.get(url, params=params).json()
    assert next(x for x in first["routes"] if x["mp_route_id"] == 900000001)["safety"]["risk_score"] is not None
    assert _run(seeded_daily, _client())["ok"]  # same date again: a new published run
    test_client.get(url, params=params)
    # Both routes share one cell, so their ranks (and the body) can match; the key must still differ.
    assert sorted(k.daily_run_id for k in map_payload.cache._entries) == [1, 2]
    map_payload.cache.clear()
