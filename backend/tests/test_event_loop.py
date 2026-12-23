"""Perf PR B (2026-12-21): no request handler blocks the event loop on an outbound call, and
/accidents reads stored conditions instead of calling Open-Meteo at request time."""

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.mp_routes import _accident_weather
from app.main import app
from tests.pgtest import requires_pg, run_sql
from tests.test_ascent_analytics import THIRD_ROUTE, _get, seeded_db  # noqa: F401  (fixture)

MP_ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "v1" / "mp_routes.py"

# Accident 21: clean, trusted point, known day, with a stored day-0 row (and a day -1 row that must
# not be shown). Accident 22: clean but no stored row, so its weather is null, never fetched.
CONDITIONS_SQL = f"""
INSERT INTO accidents (accident_id, date, route, mp_route_id, latitude, longitude, tz, is_canonical, activity_class,
  country, date_precision, geocode_precision) VALUES
  (21, '2015-07-14', 'Third Route', {THIRD_ROUTE}, 40.004, -105.0, 'America/Denver', true, 'climbing', 'US', 'day',
   'crag'),
  (22, '2016-07-14', 'Third Route', {THIRD_ROUTE}, 40.004, -105.0, 'America/Denver', true, 'climbing', 'US', 'day',
   'crag');
INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, tmin, precip_mm, wind_max_ms, record_kind, source)
VALUES
  (grid_bucket_key(40.004, -105.0), 'America/Denver', '2015-07-14', 0.0, -12.0, 3.5, 11.2, 'era5', 'open_meteo_archive'),
  (grid_bucket_key(40.004, -105.0), 'America/Denver', '2015-07-13', 30.0, 20.0, 0.0, 1.0, 'era5', 'open_meteo_archive');
"""


@pytest.fixture
def outbound_calls(monkeypatch) -> list[Any]:
    import requests

    calls: list[Any] = []

    def record(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise requests.ConnectionError("network disabled in tests")

    monkeypatch.setattr(requests, "get", record)
    monkeypatch.setattr(requests, "post", record)
    return calls


@requires_pg
def test_accident_weather_is_the_stored_local_day(seeded_db, outbound_calls):  # noqa: F811
    run_sql(seeded_db, CONDITIONS_SQL)
    data = asyncio.run(_get(seeded_db, f"/api/v1/mp-routes/{THIRD_ROUTE}/accidents"))
    by_id = {a["accident_id"]: a for a in data["accidents"]}
    # A 0 °C tmax is a real value, never '?'.
    assert by_id[21]["weather"] == {"temp": "-12-0°C", "temp_avg": -6.0, "wind_speed": 11.2,
                                    "precipitation": 3.5, "conditions": "Freezing, Rain/Snow, Windy"}
    assert by_id[22]["weather"] is None
    assert by_id[11]["weather"] is None  # no tz, so the view holds no row for it
    assert outbound_calls == []


def test_accident_weather_shapes():
    assert _accident_weather(None) is None
    assert _accident_weather((None, None, None, None)) is None
    assert _accident_weather((5.0, None, None, None)) == {
        "temp": "?-5°C", "temp_avg": None, "wind_speed": None, "precipitation": None, "conditions": "Moderate"}


def test_mp_routes_never_calls_the_archive_api():
    source = MP_ROUTES.read_text()
    assert "archive-api.open-meteo.com" not in source
    # Every remaining outbound call goes through the threadpool.
    assert "= requests.get(" not in source and "= fetch_elevation(" not in source
    assert "= fetch_current_weather_pattern(" not in source


def test_forecast_days_fetch_side_by_side(test_client, seeded_scores, monkeypatch):
    def slow(**_: Any) -> None:
        time.sleep(0.4)
        return None

    monkeypatch.setattr("app.services.elevation_service.fetch_elevation", lambda lat, lon: None)
    monkeypatch.setattr("app.services.weather_service.fetch_current_weather_pattern", slow)
    t0 = time.perf_counter()
    body = test_client.get("/api/v1/mp-routes/900000001/forecast", params={"start_date": "2026-07-29"}).json()
    # Seven 0.4 s fetches in sequence would take 2.8 s.
    assert time.perf_counter() - t0 < 2.0
    assert len(body["forecast_days"]) == 7
    assert body["forecast_days"][0]["weather_summary"] == "Weather data unavailable"


def test_a_failed_forecast_day_stays_that_days_error(test_client, seeded_scores, monkeypatch):
    def flaky(*, target_date, **_: Any) -> None:
        if target_date.day == 30:
            raise RuntimeError("boom")
        return None

    monkeypatch.setattr("app.services.elevation_service.fetch_elevation", lambda lat, lon: None)
    monkeypatch.setattr("app.services.weather_service.fetch_current_weather_pattern", flaky)
    days = test_client.get("/api/v1/mp-routes/900000001/forecast", params={"start_date": "2026-07-29"}).json()[
        "forecast_days"]
    by_date = {d["date"]: d for d in days}
    assert by_date["2026-07-30"] == {"date": "2026-07-30", "risk_score": None,
                                     "error": "Forecast unavailable for this date"}
    assert by_date["2026-07-31"]["risk_score"] == 40.0


def test_a_slow_weather_call_does_not_stall_other_requests(seeded_scores, monkeypatch):
    release = threading.Event()

    class _Weather:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"hourly": {"time": [], "temperature_2m": [], "precipitation": [], "wind_speed_10m": [],
                               "wind_gusts_10m": [], "cloud_cover": [], "visibility": []}}

    def blocking_get(*args: Any, **kwargs: Any) -> _Weather:
        release.wait(5)
        return _Weather()

    monkeypatch.setattr("requests.get", blocking_get)

    async def go() -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            slow = asyncio.create_task(
                client.get("/api/v1/mp-routes/900000001/time-of-day", params={"target_date": "2026-07-04"}))
            await asyncio.sleep(0.2)
            # On a blocked loop this would wait for the weather call; here it answers at once.
            health = await asyncio.wait_for(client.get("/health"), timeout=1.0)
            assert health.status_code == 200 and not slow.done()
            release.set()
            assert (await slow).status_code == 200

    try:
        asyncio.run(go())
    finally:
        release.set()


def test_outbound_calls_have_their_own_thread_budget():
    import anyio

    from app.services import outbound

    release = threading.Event()
    running = []

    def slow(i):
        running.append(i)
        release.wait(5)
        return i

    async def go():
        async with anyio.create_task_group() as tg:
            for i in range(outbound.OUTBOUND_THREADS + 4):
                tg.start_soon(outbound.run_outbound, slow, i)
            await anyio.sleep(0.3)
            # Only OUTBOUND_THREADS run at once, and the default pool still has threads for other work.
            assert len(running) == outbound.OUTBOUND_THREADS
            assert await anyio.to_thread.run_sync(lambda: "free") == "free"
            release.set()

    try:
        asyncio.run(go())
    finally:
        release.set()
    assert sorted(running) == list(range(outbound.OUTBOUND_THREADS + 4))
